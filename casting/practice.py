"""Single-device practice. Reading and turning pages never opens a room."""
import json
import re
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool as thread

import catalog
import rehearsal
import rooms
from database import COOKIE, db, digest, require_user, session_user
from . import live, store

router = APIRouter(prefix="/api/practice")


def selection(source, ident):
    if source not in ("library", "public", "temp") or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", ident):
        raise HTTPException(404, "找不到这份文稿")


@router.get("/{source}/{ident}")
def outline(request: Request, source: str, ident: str):
    selection(source, ident)
    uid, title, _, doc = store.rendered(request, source, ident)
    # Public renditions have their own compact numbering, titles and opt-in
    # notes. Never consult the backing private deck for a missing field.
    pages = [
        dict(n=n, notes=slide.get("notes") or "", thumb=bool(slide.get("thumb")))
        for n, slide in enumerate(doc["slides"], 1) if not slide.get("hidden")
    ]
    if not pages:
        raise HTTPException(409, "这份文稿没有可练习的页面")
    if source == "temp":
        store.extend_temp(ident, uid)
    return JSONResponse(dict(title=title, pages=pages, opened=int(time.time())),
                        headers=catalog.private_headers())


@router.get("/temp/{ident}/page/{number}")
def temp_page(request: Request, ident: str, number: int, thumbnail: bool = False):
    selection("temp", ident)
    _, _, root, doc = store.rendered(request, "temp", ident)
    if not 1 <= number <= len(doc["slides"]):
        raise HTTPException(404)
    slide = doc["slides"][number - 1]
    if slide.get("hidden"):
        raise HTTPException(404)
    path = store.image_file(root, (slide.get("thumb") if thumbnail else None) or slide["image"])
    return FileResponse(path, headers=catalog.private_headers())


@router.post("/temp/{ident}/keep")
def keep_temporary(request: Request, ident: str):
    selection("temp", ident)
    uid = require_user(request)["id"]
    with db() as conn:
        row = store.document(conn, "temp", ident, uid)
    # A foreground reader can stay on a single page for longer than IDLE.
    # Keep the original maximum lifetime, including after repeated visits.
    if row["expires"] < time.time() + store.IDLE - 120:
        store.extend_temp(ident, uid)
    return {"ok": True}


def save_record(request, ident, values):
    user = require_user(request)
    uid = user["id"]
    with db() as conn:
        store.document(conn, "library", ident, uid)
    visible = [i for i, s in enumerate(catalog.read_manifest(ident)["slides"]) if not s.get("hidden")]
    key, opened, page = (values.get(k) for k in ("key", "opened", "page"))
    ended = int(time.time())
    if (not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key)
            or type(opened) is not int or not ended - store.LIFETIME <= opened <= ended
            or type(page) is not int or not 0 <= page < len(visible)):
        raise HTTPException(422, "本次练习信息无效或已过期")
    timing = rehearsal.offline_clock({"pages": values.get("pages"), "since": None},
                                     len(visible), opened * 1000, ended * 1000, 0)
    if not timing or not any(timing["pages"].values()):
        raise HTTPException(422, "请先开始计时，再保存练习")
    # Browser indices skip hidden slides. History and archive links refer to
    # original slide indices. Accept timing only, never notes, ink or a deck path.
    timing["pages"] = {str(visible[int(i)]): ms for i, ms in timing["pages"].items()}
    state = dict(rooms.initial(), ended=True, page=visible[page], timing=timing)
    raw = json.dumps(state, separators=(",", ":"), sort_keys=True)
    record = "practice_" + digest(f"{uid}/{ident}/{key}")
    with rooms.room_write(normal=False, kind="finish") as conn:
        current = session_user(conn, digest(request.cookies.get(COOKIE, "")))
        if not current or current["id"] != uid:
            raise HTTPException(401, "请先登录")
        store.document(conn, "library", ident, uid)
        existing = conn.execute("SELECT created,state FROM rooms WHERE id=?", (record,)).fetchone()
        if existing:
            if tuple(existing) != (opened, raw):
                raise HTTPException(409, "本次练习已保存，记录发生了变化")
        else:
            conn.execute("INSERT INTO rooms(id,deck_id,owner_id,created,ended,state) VALUES(?,?,?,?,?,?)",
                         (record, ident, uid, opened, ended, raw))
    return {"archive": "/archive/" + record + "?view=timing"}


@router.post("/library/{ident}/record")
async def record(request: Request, ident: str):
    selection("library", ident)
    live.throttle("practice:" + catalog.client_ip(request), 60)
    # Up to 600 slide indices and their elapsed milliseconds.
    values = await rooms.room_fields(request, limit=16384)
    return await thread(save_record, request, ident, values)
