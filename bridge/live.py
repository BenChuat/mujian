"""External screenings use the normal room protocol with volatile room state."""
from contextlib import contextmanager
from dataclasses import dataclass
import hmac
import json
import secrets
import sqlite3
import threading

from fastapi import HTTPException
from fastapi.responses import JSONResponse

import database
from database import db
import rooms
from . import documents
from .store import application, check, digest, encode, now, return_path, ticket, TOKEN, TTL

_lock = threading.Lock()
_store = None
_source = None


@contextmanager
def connection():
    global _store, _source
    path=(database.DATA/"platform.db").resolve()
    with _lock:
        if _source!=path or _store is None:
            if _store is not None:
                _store.close()
            c=sqlite3.connect(":memory:", uri=True,check_same_thread=False,timeout=1.5)
            c.row_factory=sqlite3.Row
            c.execute("ATTACH DATABASE ? AS site",(path.as_uri()+"?mode=ro",))
            c.executescript(f"""
                PRAGMA foreign_keys=ON;
                PRAGMA temp_store=MEMORY;
                PRAGMA main.max_page_count=32768;
                CREATE TABLE launches(hash TEXT PRIMARY KEY, app_id TEXT NOT NULL, subject TEXT NOT NULL,
                     document_id TEXT NOT NULL, issued_by TEXT NOT NULL, payload TEXT NOT NULL, expires INTEGER NOT NULL);
                CREATE INDEX by_app ON launches(app_id);
                CREATE TABLE rooms(id TEXT PRIMARY KEY, document_id TEXT NOT NULL, app_id TEXT NOT NULL,
                     subject TEXT NOT NULL, display TEXT NOT NULL, created INTEGER NOT NULL, seen INTEGER NOT NULL,
                     pages INTEGER NOT NULL, ended INTEGER, state TEXT NOT NULL, remote TEXT,
                     return_path TEXT NOT NULL, show_notes INTEGER NOT NULL, can_save INTEGER NOT NULL,
                     confirmation TEXT, until INTEGER, save_to INTEGER, copy TEXT,
                     finishing INTEGER NOT NULL DEFAULT 0);
                CREATE TEMP VIEW live AS
                    SELECT r.*,d.title,d.external_id,d.version,d.owner,d.identity,d.ext,
                      a.name app_name,a.origin,a.notes AND r.show_notes allow_notes,
                      a.saving AND r.can_save allow_save
                    FROM main.rooms r JOIN site.integration_documents d ON r.document_id=d.id AND d.app_id=r.app_id
                    JOIN site.integration_apps a ON r.app_id=a.id
                    WHERE d.status='ready' AND d.revoked=0 AND a.enabled=1 AND r.ended IS NULL
                    AND r.seen>unixepoch()-{rooms.PUBLIC_IDLE} AND r.created>unixepoch()-{rooms.PUBLIC_LIFETIME};
            """+rooms.ROOM_CHILDREN)
            _source,_store=path,c
        with _store as c:
            yield c


def count(app_id):
    if _store is None:
        return 0
    with connection() as c:
        return c.execute("SELECT count(*) FROM live WHERE app_id=?",(app_id,)).fetchone()[0]


def sweep():
    if _store is None:
        return set()
    with connection() as c:
        c.execute("DELETE FROM rooms WHERE id NOT IN (SELECT id FROM live)")
        c.execute("DELETE FROM invites WHERE expires<=unixepoch()")
        c.execute("DELETE FROM launches WHERE expires<=unixepoch()")
        return {r[0] for r in c.execute("SELECT DISTINCT document_id FROM rooms")}


def revoke(app_id,subject=None,document_id=None):
    if _store is None:
        return
    with connection() as c:
        for table in ("rooms","launches"):
            c.execute(f"""DELETE FROM {table} WHERE app_id=? AND (? IS NULL OR subject=?)
                AND (? IS NULL OR document_id=?)""",(app_id,subject,subject,document_id,document_id))


def offer(c,app,subject,row,body):
    check(row["status"]=="ready","文稿尚未就绪",409)
    check(type(body.get("notes",True)) is bool and type(body.get("save",True)) is bool)
    data={"document":row["id"],"return_path":return_path(body.get("return_path","/")),
          "notes":body.get("notes",True),"save":body.get("save",True)}
    if body.get("review"):
        target,person,review=ticket(c,"review",body["review"],True)
        check(target["id"]==app["id"] and person==subject and review["external_id"]==row["external_id"],
              "请使用绑定的账号回看原文稿",403)
        data["review"]=review["id"]
    else:
        config,_=documents.render({"document_id":row["id"]},False)
        data["pages"]=len(config["slides"])
    # Renew at most once per five minutes, even on a burst of parallel client starts.
    if row["expires"]<now()+TTL-300:
        if "review" not in data:
            documents.temporary_writes(c)
        c.execute("UPDATE integration_documents SET expires=? WHERE id=? AND expires<? AND revoked=0",
                  (now()+TTL,row["id"],now()+TTL-300))
    raw=secrets.token_urlsafe(32)
    with connection() as state:
        state.execute("DELETE FROM launches WHERE expires<=unixepoch()")
        check(state.execute("SELECT count(*) FROM launches WHERE app_id=?",(app["id"],)).fetchone()[0]<128
              and state.execute("SELECT count(*) FROM launches").fetchone()[0]<2048,
              "等待打开的入口过多，请稍后重试",429)
        state.execute("INSERT INTO launches VALUES(?,?,?,?,?,?,unixepoch()+60)",
                      (digest(raw),app["id"],subject,row["id"],app["secret"],encode(data)))
    return {"url":rooms.BASE+"/connect/open#"+raw,"expires_in":60}


def redeem(raw,calls=None):
    check(isinstance(raw,str) and TOKEN.fullmatch(raw),"凭证无效或已失效",410)
    with connection() as c:
        launch=c.execute("DELETE FROM launches WHERE hash=? AND expires>unixepoch() RETURNING *",
                         (digest(raw),)).fetchone()
        check(launch,"凭证已过期或已经使用，请从原网站重试",410)
        # Consume even if the room budget has since filled. This commits only in RAM.
        c.commit()
        key,subject=launch["app_id"],launch["subject"]
        data=json.loads(launch["payload"])
        app=application(c,key)
        check(hmac.compare_digest(app["secret"],launch["issued_by"]),"入口已失效，请重新开始",410)
        row=documents.document(c,key,launch["document_id"])
        check(row["status"]=="ready","文稿尚未就绪",409)
        if "review" not in data:
            room,secret=create_room(c,app,subject,row,data)
    if "review" in data:
        # Persistent review permits use the main transaction, never the live lock.
        from .records import allow_review
        with db() as site:
            app=application(site,key)
            check(hmac.compare_digest(app["secret"],launch["issued_by"]),"入口已失效，请重新开始",410)
            return allow_review(site,app,subject,documents.document(site,key,row["id"]),data)
    if calls is not None:
        calls.present(key)
    result=JSONResponse({"path":"/show/"+room})
    result.set_cookie(rooms.display_cookie(room),secret,httponly=True,secure=rooms.BASE.startswith("https://"),
                      samesite="strict",max_age=rooms.PUBLIC_LIFETIME)
    return result


def create_room(c,app,subject,row,data):
    key=app["id"]
    room="ext_"+secrets.token_urlsafe(24)
    secret=secrets.token_urlsafe(32)
    c.execute("DELETE FROM rooms WHERE id NOT IN (SELECT id FROM live)")
    check(c.execute("SELECT count(*) FROM rooms WHERE app_id=?",(key,)).fetchone()[0]<app["max_rooms"]
          and c.execute("SELECT count(*) FROM rooms").fetchone()[0]<128,"应用同时放映场次已满",429)
    c.execute("""INSERT INTO rooms(id,document_id,app_id,subject,display,created,seen,pages,state,return_path,
           show_notes,can_save) VALUES(?,?,?,?,?,unixepoch(),unixepoch(),?,?,?,?,?)""",
           (room,row["id"],key,subject,digest(secret),data["pages"],encode(rooms.initial()),
            data["return_path"],data["notes"],data["save"]))
    check(c.execute("SELECT 1 FROM live WHERE id=?",(room,)).fetchone(),"放映授权已撤销",410)
    return room,secret


def configuration(row,role):
    info={"name":row["app_name"]}
    if role=="display":
        info.update(back=row["origin"]+row["return_path"],bind=row["origin"]+"/mujian",
                    saving=bool(row["allow_save"]))
    return {"integration":info}


def existing(c,row,uid):
    found=c.execute("""SELECT deck_id FROM integration_copies WHERE app_id=? AND user_id=?
        AND external_id=? AND identity=?""",(row["app_id"],uid,row["external_id"],row["identity"])).fetchone()
    return found[0] if found else None


def options(room,req):
    with connection() as c:
        row=c.execute("SELECT * FROM live WHERE id=?",(room,)).fetchone()
        check(row and rooms.authority(req,row)=="display","无本场放映权限",403)
        check(not row["finishing"],"此场放映正在保存",409)
        user=link_for_screen(c,row)
        if not user or not row["allow_save"]:
            return {"allowed":bool(row["allow_save"]),"linked":bool(user)}
    # Large image archives can require many stats. Leave other rooms free to turn.
    from .records import import_size
    with db() as site:
        copy=existing(site,row,user["user_id"])
    own=bool(row["allow_notes"] and row["owner"]==row["subject"])
    amount=import_size(row) if own and not copy else 0
    proof=secrets.token_urlsafe(24)
    with connection() as c:
        # A different linked account or a deleted copy requires fresh consent.
        check(c.execute("UPDATE rooms SET confirmation=?,save_to=?,until=?,copy=? WHERE id=? AND NOT finishing",
              (digest(proof),user["user_id"],now()+300,copy,room)).rowcount,"本场放映已结束或正在保存",409)
    return {"allowed":True,"linked":True,"name":user["username"],"own":own,"copy":bool(copy),
            "size":amount,"proof":proof}


def link_for_screen(c,row):
    return c.execute("""SELECT u.username,l.user_id FROM site.integration_links l JOIN site.users u ON u.id=l.user_id
        WHERE u.disabled=0 AND u.verified=1 AND l.app_id=? AND l.subject=?""",(row["app_id"],row["subject"])).fetchone()


@dataclass(frozen=True)
class SaveRequest:
    row: sqlite3.Row
    state: dict


def prepare_finish(c,room,msg,state):
    row=c.execute("SELECT * FROM live WHERE id=?",(room,)).fetchone()
    if (not row or row["finishing"] or not row["allow_save"] or msg.get("save") is not True or not row["confirmation"]
        or row["until"]<=now() or not isinstance(msg.get("proof"),str)
        or not hmac.compare_digest(row["confirmation"],digest(msg["proof"]))):
        raise ValueError("请重新打开结束对话框，确认保存到绑定的账号")
    c.execute("UPDATE rooms SET finishing=1 WHERE id=?",(room,))
    return SaveRequest(row,state)


def still_finishing(row):
    with connection() as c:
        return c.execute("SELECT 1 FROM live WHERE id=? AND finishing=1 AND confirmation=?",
                         (row["id"],row["confirmation"])).fetchone()


def finish(request):
    """The per-room socket lock remains held. Never block the other rooms on disk I/O."""
    from .records import save
    room=request.row["id"]
    target=None
    try:
        target=save(request.row,request.state)
        return {**request.state,"archive_path":target}
    except HTTPException as exc:
        raise ValueError(exc.detail) from exc
    except (sqlite3.Error,OSError) as exc:
        raise ValueError("保存暂时失败，请稍后重试") from exc
    finally:
        with connection() as c:
            if target:
                c.execute("DELETE FROM rooms WHERE id=?",(room,))
            else:
                c.execute("UPDATE rooms SET finishing=0 WHERE id=?",(room,))
