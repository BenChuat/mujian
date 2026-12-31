"""Blocking data access for mobile hosts. Temporary uploads are never library decks."""
import json
import re
import secrets
import time

from fastapi import HTTPException
import catalog
from database import DATA, db, get_user, session_user, parse_render_bytes, read_render
import rooms

TRUST_TTL = 30 * 86400
IDLE = 900
LIFETIME = 86400
TEMP_ID = re.compile(r"t_[0-9a-f]{32}\Z")


def identity(request):
    user = get_user(request)
    if not user:
        return None
    with db() as conn:
        size = conn.execute("SELECT coalesce(sum(size),0) FROM decks WHERE owner_id=?", (user["id"],)).fetchone()[0]
        avatar = conn.execute("SELECT revision FROM user_avatars WHERE user_id=?", (user["id"],)).fetchone()
    return dict(id=user["id"], name=user["username"], email=user["email"], quota=user["quota"],
                used=size, avatar=("/api/profile/avatar?size=small&v="+avatar[0] if avatar else ""))


def list_sources(user, source, q, p):
    if source == "public" and not catalog.siteinfo.gallery():
        return {"items":[], "more":False}
    size = 16
    args = (q.strip()[:180], size+1, (min(100000, max(1, p))-1)*size)
    with db() as conn:
        if source == "public":
            rows = conn.execute("""SELECT p.id,p.title,p.pages,p.created_at,'ready' AS status,
                EXISTS(SELECT 1 FROM publication_notes WHERE publication_id=p.id) AS notes
                FROM publications p JOIN decks d ON d.id=p.deck_id JOIN users u ON u.id=d.owner_id
                WHERE p.state='approved' AND p.pages>0 AND NOT u.disabled AND instr(lower(p.title),lower(?))>0
                ORDER BY p.created_at DESC,p.id LIMIT ? OFFSET ?""", args).fetchall()
        elif source == "library" and user:
            rows = conn.execute("""WITH versions AS (SELECT id,title,ext,size,status,error,created_at,
                row_number() OVER (PARTITION BY coalesce(nullif(family,''),id)
                ORDER BY created_at DESC,rowid DESC) AS rank FROM decks WHERE owner_id=?)
                SELECT v.*, (SELECT max(r.created) FROM rooms r WHERE r.deck_id=v.id) AS recent
                FROM versions v WHERE rank=1 AND instr(lower(v.title),lower(?))>0
                ORDER BY max(created_at,coalesce(recent,0)) DESC,v.id LIMIT ? OFFSET ?""",
                (user["id"],*args)).fetchall()
        elif source == "library":
            raise HTTPException(401,"请先登录")
        else:
            raise HTTPException(422,"请选择文稿来源")
    items = []
    for row in rows[:size]:
        item = dict(row)
        if source == "library" and row["status"] == "ready":
            try:
                doc = catalog.read_manifest(row["id"])
                if doc.get("paired"):
                    item["dual"] = True
                slides = doc["slides"]
                item["pages"] = sum(not slide.get("hidden") for slide in slides)
                item["notes"] = any(s.get("notes") for s in slides if not s.get("hidden"))
            except HTTPException as exc:
                item.update(status="failed", error=exc.detail)
        items.append(item)
    return {"items":items, "more":len(rows)>size}


def document(conn, source, ident, uid):
    if source == "public" and not catalog.siteinfo.gallery():
        raise HTTPException(404,"本站未开放公共作品")
    if source == "public":
        row = conn.execute("""SELECT p.id,p.title,p.pages FROM publications p JOIN decks d ON d.id=p.deck_id
            JOIN users u ON u.id=d.owner_id WHERE p.id=? AND p.state='approved' AND p.pages>0 AND NOT u.disabled""",
            (ident,)).fetchone()
        if not row:
            raise HTTPException(410,"作品已下架或不再公开")
    else:
        if not uid:
            raise HTTPException(401,"请先登录")
        if source == "temp":
            row = conn.execute("SELECT * FROM cast_uploads WHERE id=? AND owner_id=? AND expires>unixepoch()",
                               (ident,uid)).fetchone()
        elif source == "library":
            row = conn.execute("SELECT * FROM decks WHERE id=? AND owner_id=?", (ident,uid)).fetchone()
        else:
            raise HTTPException(422,"请选择文稿来源")
        if not row:
            raise HTTPException(410,"文稿已删除或临时放映已过期")
        if row["status"] != "ready":
            raise HTTPException(409,row["error"] or "请等待文稿转换完成")
    return row


def rendered(request, source, ident):
    """Read an authorised immutable rendition, without creating a show."""
    user = get_user(request)
    uid = user["id"] if user else None
    with db() as conn:
        row = document(conn, source, ident, uid)
    if source == "public":
        root = DATA/"public"/ident
        doc = rooms.public_document(root, ident, row["pages"])
    else:
        root = DATA/(".cast" if source=="temp" else "decks")/ident/"render"
        try:
            manifest = root/"manifest.json"
            # Never retain temporary titles or notes in the shared LRU.
            doc, _ = parse_render_bytes(manifest.read_bytes()) if source=="temp" else read_render(manifest)
        except (KeyError, ValueError, OSError):
            raise HTTPException(409,"文稿预览尚未就绪")
    return uid, row["title"], root, doc


def prepare(request, source, ident):
    uid, title, root, doc = rendered(request, source, ident)
    visible, pages, files = [], [], []
    for index, slide in enumerate(doc["slides"]):
        if slide.get("hidden"):
            continue
        visible.append(index)
        width, height = rooms.slide_geometry(root, slide)
        pages.append(dict(width=width, height=height, notes=slide.get("notes") or ""))
        files.append((slide["image"],slide.get("thumb") or slide["image"]))
    if not pages:
        raise HTTPException(409,"这份文稿没有可见页面")
    if source=="temp":
        extend_temp(ident,uid)
    degraded = bool(doc.get("dynamic") and (not doc.get("poster_only") or
                    any(s.get("steps") or s.get("media") or s.get("staticOnly") for s in doc["slides"])))
    return uid, title, visible, pages, root, files, degraded


def validate(conn, show):
    if show.uid:
        user = session_user(conn,show.session)
        if not user or user["id"] != show.uid:
            raise HTTPException(401,"登录已失效，请重新登录")
    document(conn, show.source, show.doc, show.uid)


def check(show):
    with db() as conn:
        validate(conn, show)


def invalid(shows):
    # Share a read connection during the sweep. Validation stays off the
    # event loop and a large meeting need not reopen SQLite for every pair.
    revoked=[]
    with db() as conn:
        for show in shows:
            try:
                validate(conn,show)
            except HTTPException:
                revoked.append(show)
    return revoked


def image(show, index, thumb):
    check(show)
    if not 0 <= index < len(show.files):
        raise HTTPException(404)
    return image_file(show.root, show.files[index][int(thumb)])


def image_file(root, relative):
    root = root.resolve()
    path = (root/relative).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() not in (".webp",".png") or not path.is_file():
        raise HTTPException(404,"页面资源不可用")
    return path


def persist(show, state):
    # Live state uses compact visible-page indices. Web history indexes the source
    # deck, including gaps left by hidden slides.
    def source_pages(values):
        return {str(show.visible[int(page)]):value for page,value in values.items()}
    state["page"] = show.visible[state["page"]]
    state["ink"] = source_pages(state["ink"])
    if state.get("timing"):
        state["timing"]["pages"] = source_pages(state["timing"]["pages"])
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        validate(conn,show)
        conn.execute("""INSERT INTO rooms(id,deck_id,owner_id,created,ended,state)
            VALUES(?,?,?,?,unixepoch(),?)""",(show.id,show.doc,show.uid,show.created,
            json.dumps(state,separators=(",",":"))))


def uploads(uid, ident=None):
    with db() as conn:
        rows = conn.execute("""SELECT id,title,status,error,size,ext,expires FROM cast_uploads
            WHERE owner_id=? AND expires>unixepoch() ORDER BY created_at DESC""",(uid,)).fetchall()
    items = [dict(row) for row in rows if not ident or row["id"]==ident]
    if ident and not items:
        raise HTTPException(410,"临时文件已清理，请重新选稿")
    if ident and items[0]["status"] in ("processing","queued") and items[0]["expires"]<time.time()+IDLE-120:
        extend_temp(ident,uid)
    for item in items:
        item.pop("expires")
        if item["ext"] == "pptx" and (DATA/".cast"/item["id"]/"original.pdf").is_file():
            item["dual"] = True
    return items


def extend_temp(ident, uid):
    now = int(time.time())
    with db() as conn:
        conn.execute("""UPDATE cast_uploads SET expires=min(created_at+?,?)
                     WHERE id=? AND owner_id=? AND expires>? AND expires<?""",
                     (LIFETIME,now+IDLE,ident,uid,now,now+IDLE))


def discard(ident, uid):
    if not TEMP_ID.fullmatch(ident):
        raise HTTPException(404)
    with db() as conn:
        result = conn.execute("DELETE FROM cast_uploads WHERE id=? AND owner_id=?",(ident,uid))
    if result.rowcount:
        remove_folder(ident)


def remove_folder(ident):
    # An active converter holds the nonblocking lock. Its output cannot be read
    # after deletion of the row and the next sweep will remove the orphan.
    try:
        with catalog.deck_lock(ident):
            catalog.cleanup_dirs([DATA/".cast"/ident])
    except HTTPException as exc:
        if exc.status_code != 409:
            raise


def cleanup(active=(), waiting=()):
    now = int(time.time())
    with db() as conn:
        for ident in (*active,*waiting):
            conn.execute("""UPDATE cast_uploads SET expires=min(created_at+?,?)
                WHERE id=? AND expires>? AND expires<?""",(LIFETIME,now+IDLE,ident,now,now+IDLE-120))
        if conn.execute("SELECT 1 FROM cast_uploads WHERE expires<=? LIMIT 1",(now,)).fetchone():
            conn.execute("DELETE FROM cast_uploads WHERE expires<=?",(now,))
        if conn.execute("SELECT 1 FROM cast_devices WHERE last_used<=? LIMIT 1",(now-TRUST_TTL,)).fetchone():
            conn.execute("DELETE FROM cast_devices WHERE last_used<=?",(now-TRUST_TTL,))
        keep = {r[0] for r in conn.execute("SELECT id FROM cast_uploads")}
    base = DATA/".cast"
    if base.is_dir():
        for folder in base.iterdir():
            if TEMP_ID.fullmatch(folder.name) and folder.name not in keep:
                with db() as conn:
                    # Don't race promotion of a completed upload.
                    if conn.execute("SELECT 1 FROM cast_uploads WHERE id=? UNION SELECT 1 FROM upload_reservations WHERE id=?",
                                    (folder.name,folder.name)).fetchone():
                        continue
                remove_folder(folder.name)


def known(browser):
    with db() as conn:
        return bool(conn.execute("""SELECT 1 FROM cast_devices t JOIN users u ON t.owner_id=u.id
            WHERE t.browser=? AND t.last_used>unixepoch()-? AND NOT u.disabled""",(browser,TRUST_TTL)).fetchone())


def devices(uid):
    with db() as conn:
        return conn.execute("""SELECT * FROM cast_devices WHERE owner_id=? AND last_used>unixepoch()-?
                            ORDER BY last_used DESC""",(uid,TRUST_TTL)).fetchall()


def edit_device(uid, action, label="", ident="", browser=None):
    name = " ".join(label.split()) if isinstance(label,str) else ""
    if action in ("trust","rename") and not 1 <= len(name) <= 32:
        raise HTTPException(422,"设备名称限 1 至 32 个字")
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if action == "trust" and browser:
            if conn.execute("SELECT count(*) FROM cast_devices WHERE owner_id=? AND browser<>?",(uid,browser)).fetchone()[0]>=12:
                raise HTTPException(409,"已信任 12 台设备，请先移除不再使用的设备")
            conn.execute("""INSERT INTO cast_devices(id,owner_id,browser,label,last_used) VALUES(?,?,?,?,unixepoch())
                ON CONFLICT(owner_id,browser) DO UPDATE SET label=excluded.label,last_used=excluded.last_used""",
                (secrets.token_urlsafe(16),uid,browser,name))
        elif action == "remove":
            conn.execute("DELETE FROM cast_devices WHERE id=? AND owner_id=?",(ident,uid))
        elif action == "rename":
            conn.execute("UPDATE cast_devices SET label=? WHERE id=? AND owner_id=?",(name,ident,uid))
        elif action == "use":
            result = conn.execute("""UPDATE cast_devices SET last_used=unixepoch()
                WHERE id=? AND owner_id=? AND last_used>unixepoch()-? RETURNING browser,label""",(ident,uid,TRUST_TTL)).fetchone()
            if result:
                return result["browser"],result["label"]
            raise HTTPException(410,"请在此电脑重新确认信任")
        else:
            raise HTTPException(422)
