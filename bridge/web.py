"""Same-origin launch redemption, account consent, reviews and administration."""
import re
import secrets
import sqlite3
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from database import db, require_user
import catalog
import rooms

from . import api, live, records
from .store import (cache_root, application, check, digest, event, issue, now, payload, register,
                    settings, ticket, usage)

router=APIRouter()


@router.get("/connect/open")
def open_page(request:Request):
    return catalog.page(request,"connect",mode="launch")


@router.post("/connect/redeem")
def redeem(request:Request,data=Depends(payload)):
    return live.redeem(data.get("ticket"),getattr(request.app.state,"integration_calls",None))


@router.get("/api/rooms/{room}/save-options")
def options(room:str,request:Request):
    check(rooms.EXTERNAL_KEY.fullmatch(room),"非外部放映",404)
    return live.options(room,request)


@router.get("/connect/authorize")
def authorize(request:Request,request_id:str):
    user=require_user(request)
    with db() as c:
        app,sub,details=ticket(c,"consent",request_id)
        # Avoid granting consent to another user if this browser changes accounts.
        nonce=issue(c,"approve",app["id"],sub,{"request":request_id,"uid":user["id"]},600)
    return catalog.page(request,"connect",mode="consent",client=app,nonce=nonce)


@router.post("/connect/authorize")
def approve(request:Request,data=Depends(payload)):
    user=require_user(request)
    with db() as c:
        app,sub,approval=ticket(c,"approve",data.get("nonce"),True)
        check(approval["uid"]==user["id"],"登录账号已变化，请重新发起绑定",403)
        client,subject,details=ticket(c,"consent",approval["request"],True)
        check(sub==subject and app["id"]==client["id"],"授权请求不匹配",403)
        result={"state":details["state"]}
        if data.get("allow") is True:
            result["code"]=issue(c,"code",app["id"],sub,{**details,"uid":user["id"]})
        else:
            result["error"]="access_denied"
        # The callback page removes the fragment before sending a same-origin POST.
        # Authorization codes should not appear in proxy access logs.
        return {"url":details["redirect_uri"]+"#"+urlencode(result)}


@router.get("/connections")
def connections(request:Request,page:int=1):
    uid=require_user(request)["id"]
    with db() as c:
        links=c.execute("""SELECT a.id,a.name,a.origin,a.enabled,l.created FROM integration_links l JOIN
           integration_apps a ON a.id=l.app_id WHERE l.user_id=? ORDER BY l.created DESC""",(uid,)).fetchall()
        total=c.execute("SELECT count(*) FROM integration_records WHERE user_id=?",(uid,)).fetchone()[0]
        page,pages,start=rooms.pagination(page,total,15)
        items=c.execute("""SELECT r.*,a.name app_name FROM integration_records r JOIN integration_apps a
             ON r.app_id=a.id WHERE r.user_id=? ORDER BY r.ended DESC,r.id LIMIT 15 OFFSET ?""",
             (uid,start)).fetchall()
    return catalog.page(request,"connect",mode="accounts",links=links,items=[records.stats(r) for r in items],
                        current=page,pages=pages)


@router.post("/connections/{app_id}/unlink")
def remove_link(request:Request,app_id:str):
    uid=require_user(request)["id"]
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("SELECT subject FROM integration_links WHERE app_id=? AND user_id=?",(app_id,uid)).fetchone()
        if row:
            api.unlink(c,app_id,row["subject"])
    return {"ok":True}


@router.get("/connections/records/{record}")
def report(request:Request,record:str,view:str=""):
    uid=require_user(request)["id"]
    changed=False
    render=None
    error=None
    with db() as c:
        row=records.report(c,record,uid)
        if view=="slides":
            try:
                doc,render=records.review_render(c,row,request)
                changed=doc["version"]!=row["version"]
            except HTTPException:
                error="原稿授权已过期，请重新验证。"
    return catalog.page(request,"connect",mode="report",report=records.stats(row),slides=records.pages(row,render),
                        reviewing=bool(render),changed=changed,notice=error)


@router.get("/connections/records/{record}/slides/{page}")
def review_slide(request:Request,record:str,page:int):
    uid=require_user(request)["id"]
    with db() as c:
        doc,render=records.review_render(c,records.report(c,record,uid),request)
        check(0<page<=len(render["slides"]),"页面不存在",404)
        path=cache_root()/doc["id"]/"render"/render["slides"][page-1]["image"]
    return FileResponse(path,media_type="image/png",headers=catalog.private_headers())


@router.post("/connections/records/{record}/review")
def review(request:Request,record:str):
    uid=require_user(request)["id"]
    with db() as c:
        return records.start_review(c,record,uid)


@router.post("/connections/records/{record}/delete")
def remove_record(request:Request,record:str):
    uid=require_user(request)["id"]
    with db() as c:
        c.execute("DELETE FROM integration_records WHERE id=? AND user_id=?",(record,uid))
    return {"url":"/connections"}


@router.get("/api/admin/integrations/sdk.zip")
def download_sdk(request:Request):
    catalog.admin(request)
    from .distribution import sdk_zip
    return Response(sdk_zip(),media_type="application/zip",
                    headers={"Content-Disposition":'attachment; filename="mujian-sdk-v1.zip"'})


def dashboard(page,bindings=1):
    with db() as c:
        apps=[dict(row,**usage(c,row["id"])) for row in c.execute(
            "SELECT id,name,origin,enabled,notes,saving,quota,max_jobs,max_rooms FROM integration_apps ORDER BY created DESC")]
        total=c.execute("SELECT count(*) FROM integration_events").fetchone()[0]
        page,pages,offset=rooms.pagination(page,total,20)
        logs=c.execute("""SELECT a.name,e.created,e.action,e.status FROM integration_events e JOIN integration_apps a
                          ON a.id=e.app_id ORDER BY e.id DESC LIMIT 20 OFFSET ?""",(offset,)).fetchall()
        count=c.execute("SELECT count(*) FROM integration_links").fetchone()[0]
        bindings,link_pages,link_offset=rooms.pagination(bindings,count,20)
        links=c.execute("""SELECT a.id,a.name,l.user_id,u.username,l.created FROM integration_links l
               JOIN integration_apps a ON a.id=l.app_id JOIN users u ON u.id=l.user_id
               ORDER BY l.created DESC,l.user_id,l.app_id LIMIT 20 OFFSET ?""",(link_offset,)).fetchall()
    for app in apps:
        app["active"]=live.count(app["id"])
    return dict(apps=apps,logs=logs,links=links,current=page,pages=pages,bindings=bindings,link_pages=link_pages,link_count=count)


@router.post("/api/admin/integrations")
def create(request:Request,data=Depends(payload)):
    catalog.admin(request)
    try:
        with db() as c:
            key,secret=register(c,data)
    except sqlite3.IntegrityError:
        raise HTTPException(409,"这个来源已经注册")
    return {"id":key,"secret":secret}


@router.post("/api/admin/integrations/{key}/{action}")
def change(request:Request,key:str,action:str,data=Depends(payload)):
    catalog.admin(request)
    reset=False
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        app=application(c,key,False)
        if action=="rotate":
            raw=secrets.token_urlsafe(32)
            c.execute("UPDATE integration_apps SET secret=? WHERE id=?",(digest(raw),key))
        elif action=="settings":
            values=settings(data)
            check(values[1]>=usage(c,key)["allocated"],"新配额小于应用已占用的空间",409)
            c.execute("""UPDATE integration_apps SET name=?,quota=?,max_rooms=?,max_jobs=?,notes=?,saving=?
                         WHERE id=?""",(*values,key))
            reset=(app["notes"] and not values[4]) or (app["saving"] and not values[5])
        elif action=="unlink":
            uid=data.get("uid")
            check(type(uid) is int)
            row=c.execute("SELECT subject FROM integration_links WHERE app_id=? AND user_id=?",(key,uid)).fetchone()
            check(row,"关系不存在",404)
            api.unlink(c,key,row[0])
        elif action in ("enable","disable"):
            reset=action=="disable"
            c.execute("UPDATE integration_apps SET enabled=? WHERE id=?",(not reset,key))
        else:
            raise HTTPException(404)
        if reset or action=="rotate":
            c.execute("DELETE FROM integration_tokens WHERE app_id=?",(key,))
        if action!="unlink":
            event(c,key,action)
    if reset:
        live.revoke(key)
    return {"id":key,"secret":raw} if action=="rotate" else {"ok":True}
