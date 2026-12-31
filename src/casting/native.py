"""Private data needed by the Android screens. No rendering or browser redirects."""
import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

import catalog
import profiles
import rooms
from database import db, require_user

router = APIRouter(prefix="/api/native")


def response(**data):
    return JSONResponse(data, headers=catalog.private_headers())


@router.get("/profile")
def profile(request: Request):
    person, restricted, avatar, _ = profiles.profile_info(request, True)
    return response(username=person["username"], email=person["email"], setup=restricted,
                    avatar=avatar if person["avatar_custom"] else "")


@router.get("/decks/{ident}")
def detail(request: Request, ident: str):
    user = require_user(request)
    with db() as conn:
        conn.execute("BEGIN")
        deck = catalog.owner_deck(conn, user, ident)
        paired = conn.execute("SELECT pdf_bytes FROM deck_preferences WHERE deck_id=? AND pdf_bytes>0",(ident,)).fetchone()
        publication = conn.execute("""SELECT state,reason,
            EXISTS(SELECT 1 FROM publication_notes WHERE publication_id=p.id) AS notes
            FROM publications p WHERE deck_id=?""", (ident,)).fetchone()
        versions = conn.execute("""SELECT id,title,created_at,ext,size,status FROM decks
            WHERE owner_id=? AND coalesce(nullif(family,''),id)=?
            ORDER BY created_at DESC,rowid DESC""", (user["id"], deck["family"] or ident)).fetchall()
    data = {key: deck[key] for key in ("id","title","ext","size","status","error","created_at")}
    if paired:
        data.update(dual=True,pdf_bytes=paired[0])
    if deck["status"] == "ready":
        slides = catalog.read_manifest(ident)["slides"]
        data.update(pages=sum(not s.get("hidden") for s in slides),
                    notes=sum(bool((s.get("notes") or "").strip()) for s in slides if not s.get("hidden")),
                    hidden=sum(bool(s.get("hidden")) for s in slides))
    return response(**data, publication=dict(publication) if publication else None,
                    versions=[dict(v) for v in versions])


@router.get("/history/{deck}")
def history(request: Request, deck: str, page: int = 1):
    user = require_user(request)
    with db() as conn:
        conn.execute("BEGIN")
        doc = catalog.owner_deck(conn, user, deck)
        params = (deck, user["id"])
        count = conn.execute("SELECT count(*) FROM rooms WHERE deck_id=? AND owner_id=?", params).fetchone()[0]
        page, pages, offset = rooms.pagination(page, count, 24)
        rows = conn.execute("""SELECT id,created,ended FROM rooms WHERE deck_id=? AND owner_id=?
            ORDER BY created DESC,id DESC LIMIT 24 OFFSET ?""", (*params, offset)).fetchall()
    return response(title=doc["title"], page=page, more=page < pages,
                    items=[dict(r, practice=r["id"].startswith("practice_")) for r in rows])


@router.get("/archive/{room}")
def archive(request: Request, room: str):
    row = rooms.owner_snapshot(room, request)
    rooms.require_ended_archive(row)
    state = json.loads(row["state"])
    visible = rooms.visible_archive_pages(row)
    measured = rooms.archive_timing(state, visible)
    ink = state.get("ink", {})
    # The deck preview uses one-based original slide numbers. Never send the
    # hidden pages, undo log, credentials or the raw room state.
    pages = [dict(n=index + 1, notes=slide.get("notes") or "", thumb=bool(slide.get("thumb")),
                  ms=measured.get(index) if measured is not None else None,
                  lines=ink.get(str(index), [])) for index, slide in visible]
    if not pages:
        raise HTTPException(409, "没有可回看的页面")
    return response(title=row["title"], deck=row["deck_id"], pages=pages, created=row["created"],
                    timed=measured is not None, practice=room.startswith("practice_"))
