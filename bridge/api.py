"""Versioned server-to-server endpoints. There is no CORS or browser API-key mode."""
import base64
import hashlib
import hmac
import re
import sqlite3
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request

import rooms
from database import db
from . import documents, live
from .store import (API, TOKEN, authenticate, check, event, ident, issue, link, now,
                    payload, read_body, ticket, usage)

router=APIRouter(prefix=API)
auth=Depends(authenticate)


async def manifest(request: Request):
    return await read_body(request,4_000_000)


@router.post("/documents")
def prepare_document(app=auth,data=Depends(manifest)):
    return documents.prepare(app["id"],data)


@router.get("/documents/{key}")
def document_state(key:str,app=auth):
    return documents.fetch(app["id"],ident(key))


@router.post("/documents/{key}/assets")
async def assets(key:str,request:Request,pages:str,app=auth):
    check(len(pages)<800 and re.fullmatch(r"[0-9]{1,3}(,[0-9]{1,3})*",pages),"请按顺序指定页面编号")
    return await documents.upload(request,app["id"],key,[int(i) for i in pages.split(",")])


@router.post("/launches")
def launch(app=auth,data=Depends(payload)):
    subject=ident(data.get("subject"))
    with db() as c:
        row=documents.document(c,app["id"],ident(data.get("document")))
        return live.offer(c,app,subject,row,data)


@router.post("/reviews")
def check_review(app=auth,data=Depends(payload)):
    with db() as c:
        client,sub,info=ticket(c,"review",data.get("ticket"))
        check(client["id"]==app["id"] and sub==ident(data.get("subject")),"请使用原先绑定的账号回看",403)
        return {"external_id":info["external_id"],"version":info["version"]}


@router.post("/revocations")
def revoke(app=auth,data=Depends(payload)):
    subject=ident(data["subject"]) if "subject" in data else None
    external=ident(data["external_id"]) if "external_id" in data else None
    version=ident(data["version"]) if "version" in data else None
    check(bool(subject)!=bool(external) and (not version or external),"请指定用户或文稿")
    key=app["id"]
    with db() as c:
        if subject:
            c.execute("DELETE FROM integration_tokens WHERE app_id=? AND subject=?",(key,subject))
        else:
            ids=[r[0] for r in c.execute("""UPDATE integration_documents SET revoked=1,expires=0
                 WHERE app_id=? AND external_id=? AND (? IS NULL OR version=?) RETURNING id""",
                 (key,external,version,version))]
            for doc in ids:
                c.execute("DELETE FROM integration_tokens WHERE app_id=? AND json_extract(payload,'$.document')=?",
                          (key,doc))
    if subject:
        live.revoke(key,subject=subject)
    else:
        for doc in ids:
            live.revoke(key,document_id=doc)
    return {"revoked":True}


@router.get("/usage")
def totals(app=auth):
    with db() as c:
        current=usage(c,app["id"])
    return {**current,"active":live.count(app["id"]),"name":app["name"],
            **{k:app[k] for k in ("quota","max_jobs","max_rooms","notes","saving")}}


@router.post("/bindings/authorize")
def start_binding(app=auth,data=Depends(payload)):
    subject=ident(data.get("subject"))
    challenge=data.get("code_challenge")
    state=data.get("state")
    callback=app["origin"]+"/mujian/callback"
    check(data.get("redirect_uri")==callback,"回调地址与注册信息不一致",403)
    check(data.get("code_challenge_method")=="S256" and isinstance(challenge,str)
          and re.fullmatch(r"[A-Za-z0-9_-]{43}",challenge) and isinstance(state,str) and TOKEN.fullmatch(state),
          "请使用 S256 授权码流程")
    with db() as c:
        token=issue(c,"consent",app["id"],subject,{"challenge":challenge,"state":state,
                    "redirect_uri":callback},600)
    return {"url":rooms.BASE+"/connect/authorize?"+urlencode({"request_id":token}),"expires_in":600}


@router.post("/bindings/exchange")
def exchange(app=auth,data=Depends(payload)):
    verifier=data.get("code_verifier")
    check(isinstance(verifier,str) and re.fullmatch(r"[A-Za-z0-9._~-]{43,128}",verifier))
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    with db() as c:
        client,sub,details=ticket(c,"code",data.get("code"),True)
        check(client["id"]==app["id"] and sub==ident(data.get("subject"))
              and data.get("redirect_uri")==details["redirect_uri"]
              and hmac.compare_digest(details["challenge"],challenge),"账号或授权校验不匹配",403)
        uid=details["uid"]
        check(c.execute("SELECT 1 FROM users WHERE id=? AND verified=1 AND disabled=0",(uid,)).fetchone(),
              "该幕间账号不可用",403)
        previous=link(c,app["id"],sub)
        if not previous or previous["user_id"]!=uid:
            try:
                c.execute("INSERT INTO integration_links VALUES(?,?,?,?)",(app["id"],sub,uid,now()))
            except sqlite3.IntegrityError:
                raise HTTPException(409,"账号已有其他绑定，请先解除原绑定")
        event(c,app["id"],"bound")
        return {"linked":True}


@router.get("/bindings/{subject}")
def binding(subject:str,app=auth):
    with db() as c:
        result=link(c,app["id"],ident(subject))
    return {"linked":bool(result),"username":result["username"] if result else None}


def unlink(c,app_id,sub):
    c.execute("DELETE FROM integration_links WHERE app_id=? AND subject=?",(app_id,sub))
    c.execute("DELETE FROM integration_tokens WHERE app_id=? AND subject=? AND kind<>'launch'",(app_id,sub))
    event(c,app_id,"unbound")


@router.delete("/bindings/{subject}")
def disconnect(subject:str,app=auth):
    with db() as c:
        unlink(c,app["id"],ident(subject))
    return {"linked":False}
