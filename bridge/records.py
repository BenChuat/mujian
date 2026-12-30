"""Personal imports and annotation-only records with fresh access checks on replay."""
import contextlib
import json
import os
import secrets
import shutil
import zipfile
from urllib.parse import urlencode

from fastapi.responses import JSONResponse
import catalog
import rooms
import database
from database import SITE_QUOTA, db, read_render
from renderer.usage import storage_totals, active_uploads
from . import documents, live
from .store import cache_root, application, check, encode, event, issue, link, now, ticket


def import_size(row):
    root=cache_root()/row["document_id"]
    if row["ext"]=="zip":
        return sum(p.stat().st_size for p in (root/"render").rglob("*") if p.is_file())
    source=root/("original."+row["ext"])
    check(source.is_file(),"缺少可另存的原文件，请从原网站重新开始",409)
    return source.stat().st_size


def stage_copy(row,destination):
    root=cache_root()/row["document_id"]
    destination.mkdir()
    shutil.copytree(root/"render",destination/"render",copy_function=os.link)
    target=destination/("original."+row["ext"])
    if row["ext"]=="zip":
        # A slide-only provider has no original. Preserve the exact PNGs and script.
        with zipfile.ZipFile(target,"x",compression=zipfile.ZIP_STORED) as package:
            for path in sorted((root/"render").rglob("*")):
                if path.is_file():
                    package.write(path,path.relative_to(root/"render").as_posix())
    else:
        os.link(root/target.name,target)
    return target.stat().st_size


def save(row,state):
    copied=row["copy"]
    own=row["subject"]==row["owner"] and row["allow_notes"]
    uid=row["save_to"]
    need_copy=own and not copied
    root=cache_root()/row["document_id"]/"render"
    if not own:
        fingerprint=documents.geometry(root,read_render(root/"manifest.json")[0])
    record="app_"+secrets.token_urlsafe(18)
    deck=copied or secrets.token_urlsafe(16)
    staged=database.DECKS/deck
    committed=False
    with catalog.storage_budget() if need_copy else contextlib.nullcontext():
        try:
            if need_copy:
                if row["ext"]=="zip":
                    with db() as c:
                        used,pending=storage_totals(database.DATA,active_uploads(c,now()))
                    extra=import_size(row)+131072
                    check(used+pending+extra<=SITE_QUOTA and pending+extra<=shutil.disk_usage(database.DATA).free,
                          "站点空间不足，仍可继续放映",507)
                size=stage_copy(row,staged)
            with db() as c:
                c.execute("BEGIN IMMEDIATE")
                app=application(c,row["app_id"])
                who=link(c,app["id"],row["subject"])
                check(who and who["user_id"]==uid and app["saving"],"绑定已失效，请重新确认",403)
                check(bool(row["allow_notes"])==bool(app["notes"] and row["show_notes"]),"应用权限已更改",409)
                documents.document(c,app["id"],row["document_id"])
                check(live.still_finishing(row),"本场放映授权已撤销",403)
                if own:
                    check(live.existing(c,row,uid)==copied,"文稿状态已改变，请重新确认",409)
                    if need_copy:
                        taken=c.execute("""SELECT COALESCE((SELECT sum(size) FROM decks WHERE owner_id=?),0)+
                              COALESCE((SELECT sum(size) FROM upload_reservations WHERE user_id=? AND expires>?),0)""",
                              (uid,uid,now())).fetchone()[0]
                        check(taken+size<=who["quota"],"个人空间不足，请清理后重试，或选择不保存",413)
                        c.execute("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at,family)
                             VALUES(?,?,?,?,?,'ready',?,?,?)""",
                             (deck,uid,row["title"],row["ext"],size,now(),now(),deck))
                        c.execute("INSERT INTO integration_copies VALUES (?,?,?,?,?)",
                                  (app["id"],row["external_id"],row["identity"],uid,deck))
                    c.execute("INSERT INTO rooms(id,deck_id,owner_id,created,ended,state) VALUES(?,?,?,?,?,?)",
                              (record,deck,uid,row["created"],now(),encode(state)))
                    target="/archive/"+record+"?view=timing"
                else:
                    personal={k:state[k] for k in ("ink","timing") if k in state}
                    c.execute("""INSERT INTO integration_records(id,user_id,app_id,subject,external_id,version,
                              geometry,title,pages,created,ended,state) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                              (record,uid,app["id"],row["subject"],row["external_id"],row["version"],
                               fingerprint,row["title"],row["pages"],row["created"],now(),encode(personal)))
                    target="/connections/records/"+record
                event(c,app["id"],"save_copy" if need_copy else "save_record")
            committed=True
            return target
        finally:
            if need_copy and not committed:
                shutil.rmtree(staged,ignore_errors=True)


def report(c,record,uid):
    row=c.execute("""SELECT r.*,a.name app_name,a.origin,a.enabled FROM integration_records r
                  JOIN integration_apps a ON a.id=r.app_id WHERE r.id=? AND r.user_id=?""",(record,uid)).fetchone()
    check(row,"该放映记录不存在",404)
    return row


def start_review(c,record,uid):
    row=report(c,record,uid)
    current=link(c,row["app_id"],row["subject"])
    check(row["enabled"] and current and current["user_id"]==uid,"请先在原网站恢复绑定",403)
    code=issue(c,"review",row["app_id"],row["subject"],
               {"id":record,"external_id":row["external_id"],"version":row["version"]},180)
    return {"url":row["origin"]+"/mujian/review#"+code}


def allow_review(c,app,subject,doc,data):
    user=link(c,app["id"],subject)
    check(user,"绑定已失效",403)
    row=report(c,data["review"],user["user_id"])
    check(row["app_id"]==app["id"] and row["subject"]==subject and row["external_id"]==doc["external_id"],
          "原文稿或绑定不匹配",403)
    root=cache_root()/doc["id"]/"render"
    check(documents.geometry(root,read_render(root/"manifest.json")[0])==row["geometry"],
          "原稿页面或顺序已改变，已停止叠加旧批注",409)
    token=issue(c,"view",app["id"],subject,
                {"id":row["id"],"document":doc["id"],"notes":data["notes"]},600)
    path="/connections/records/"+row["id"]
    response=JSONResponse({"path":path+"?view=slides"})
    response.set_cookie("mj_review",token,path=path,secure=rooms.BASE.startswith("https://"),
                        samesite="strict",httponly=True,max_age=600)
    return response


def review_render(c,row,req):
    app,subject,data=ticket(c,"view",req.cookies.get("mj_review"))
    user=link(c,app["id"],subject)
    check(user and user["user_id"]==row["user_id"] and data["id"]==row["id"]
          and subject==row["subject"] and app["id"]==row["app_id"],"请重新验证原稿权限",403)
    doc=documents.document(c,app["id"],data["document"])
    render,_=documents.render({"document_id":doc["id"]},data["notes"] and app["notes"])
    return doc,render


def stats(row):
    data=json.loads(row["state"])
    totals=(data.get("timing") or {}).get("pages",{})
    return {**row,"time":rooms.duration_label(sum(totals.values())) if totals else "未计时",
            "marked":len(data.get("ink",{})),"date":rooms.moment(row["ended"])}


def pages(row,render=None):
    data=json.loads(row["state"])
    items=[]
    measured=rooms.archive_timing(data,((i,None) for i in range(row["pages"])))
    for index in range(row["pages"]):
        slide=render["slides"][index] if render else {}
        marks=data.get("ink",{}).get(str(index),[])
        w,h=slide.get("width",1600),slide.get("height",900)
        items.append(dict(number=index+1,title=slide.get("title"),notes=slide.get("notes"),
                          width=w,height=h,ink=rooms.archive_marks(marks,w,h),
                          duration=rooms.page_time_label(measured,index)))
    return items
