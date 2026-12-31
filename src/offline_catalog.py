"""Owner-only portable Windows packages and offline rehearsal imports."""
import hashlib
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re
from urllib.parse import quote
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

import catalog
import database
import rehearsal
import siteinfo
import rooms
from renderer.public_pptx import presentation_bytes

router = APIRouter(dependencies=[Depends(catalog.guard)])
ROOT = Path(__file__).resolve().parent
CHUNK = 512 * 1024
MAX_RECORD = 32 * 1024 * 1024
WINDOWS_RESERVED = getattr(ntpath, "isreserved", lambda name: PureWindowsPath(name).is_reserved())
# Only files used by the portable player belong in a private deck download.
PLAYER_FILES = (
    "static/show.html", "static/player.js", "static/player.css", "static/player-ink.js",
    "static/pace.js", "static/pace.css", "static/player-storage.js", "static/player-laser.js", "static/player-latency.js", "static/rehearsal.js", "static/player-portable.js",
    "static/engine-assets.json", "static/vendor/qrcode.js", "static/vendor/qrcode.LICENSE",
    "static/sw.js", "rooms.py", "database.py", "rehearsal.py",
    "offline_host/__init__.py", "offline_host/__main__.py", "offline_host/server.py", "offline_host/network.py",
)
DYNAMIC_FILES = ("static/engine.js", "static/vendor/ppt-viewer.js", "static/vendor/ppt-viewer-LICENSE.txt")


def deck_manifest(deck):
    if deck["status"] != "ready":
        raise HTTPException(409, "请在课件转换完成后再试")
    folder = database.DECKS / deck["id"] / "render"
    try:
        if Path(deck["id"]).name != deck["id"] or folder.resolve() != database.DECKS.resolve() / deck["id"] / "render":
            raise ValueError
        manifest = folder / "manifest.json"
        if manifest.is_symlink() or not manifest.is_file():
            raise ValueError
        raw = manifest.read_bytes()
        doc = json.loads(raw)
        if not isinstance(doc["slides"], list) or not doc["slides"]:
            raise ValueError
    except (OSError, TypeError, KeyError, ValueError) as exc:
        raise HTTPException(409, "无法读取该版本的课件清单") from exc
    return folder, raw, doc


def package_sources(deck, folder, raw, doc):
    files = doc.get("files", [])
    if not isinstance(files, list):
        raise HTTPException(409, "课件素材清单无效")
    try:
        # Older manifests may list just the page images.
        names = set(files)
        for slide in doc["slides"]:
            names.add(slide["image"])
            if slide.get("thumb"):
                names.add(slide["thumb"])
        if doc.get("dynamic"):
            names.add(doc["dynamic"])
        sources = {}
        root = folder.resolve()
        windows_names = {"manifest.json"}
        for name in sorted(names):
            if (not isinstance(name, str) or re.search(r'[<>:"\\|?*\x00-\x1f]', name)
                    or any(not p or p.endswith((" ", ".")) or WINDOWS_RESERVED(p)
                           for p in name.split("/"))
                    or name.casefold() in windows_names):
                raise ValueError
            windows_names.add(name.casefold())
            source = (folder / name).resolve()
            if not source.is_relative_to(root) or not source.is_file():
                raise ValueError
            sources["render/" + name] = source
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise HTTPException(409, "课件素材不完整，无法生成放映包") from exc
    program = PLAYER_FILES + (DYNAMIC_FILES if doc.get("dynamic") else ())
    for name in program:
        source = ROOT / name
        if not source.is_file():
            raise HTTPException(503, "便携播放器尚未就绪")
        sources[name] = source
    meta = {
        "format":"mujian-deck", "version":1, "deck_id":deck["id"], "title":deck["title"],
        "manifest_sha256":hashlib.sha256(raw).hexdigest(),
    }
    sources["deck.json"] = json.dumps(meta, ensure_ascii=False).encode("utf-8")
    sources["render/manifest.json"] = raw
    return sources


class ZipStream:
    """Non-seekable output for zipfile data descriptors with absolute file offsets."""
    def __init__(self, position):
        self.position = position
        self.chunks = []

    def write(self, block):
        if block:
            self.chunks.append(block)
            self.position += len(block)
        return len(block)

    def tell(self):
        return self.position

    def flush(self):
        pass

    def drain(self):
        blocks, self.chunks = self.chunks, []
        return blocks


def package_bytes(template, sources):
    # Copy precompressed Windows runtime entries unchanged. Only the central
    # directory is rewritten; no per-download copy of a large PPTX is staged.
    with template, ZipFile(template) as base:
        remaining = base.start_dir
        output = ZipStream(remaining)
        template.seek(0)
        while remaining:
            block = template.read(min(remaining, CHUNK))
            if not block:
                raise OSError("truncated Windows template")
            remaining -= len(block)
            yield block
        with ZipFile(output, "w") as archive:
            for entry in base.infolist():
                archive.filelist.append(entry)
                archive.NameToInfo[entry.filename] = entry
            for name, source in sources.items():
                if isinstance(source, bytes):
                    archive.writestr(name, source, compress_type=ZIP_DEFLATED, compresslevel=1)
                else:
                    with source.open("rb") as contents:
                        entry = ZipInfo(name)
                        entry.file_size = os.fstat(contents.fileno()).st_size
                        # Rendered images, media and PPTX are already compressed.
                        entry.compress_type = ZIP_STORED if name.startswith("render/") else ZIP_DEFLATED
                        with archive.open(entry, "w") as dest:
                            while block := contents.read(CHUNK):
                                dest.write(block)
                                yield from output.drain()
                yield from output.drain()
        yield from output.drain()


@router.api_route("/api/gallery/{ident}/public.pptx", methods=["HEAD", "GET"])
def public_download(ident: str, request: Request):
    database.require_user(request)
    if not catalog.PUBLIC_ID.fullmatch(ident):
        raise HTTPException(404)
    work = catalog.publication(request, ident)
    # Review privileges never grant downloads of unpublished material.
    if work["state"] != "approved" or work["owner_disabled"] or work["pages"] < 1:
        raise HTTPException(404, "作品不存在或已下架")
    if request.method == "HEAD":
        return Response(status_code=204, headers=catalog.private_headers())
    directory = catalog.PUBLIC / ident
    for n in range(1, work["pages"]+1):
        image = directory/f"{n}.png"
        if image.is_symlink() or not image.is_file():
            raise HTTPException(409, "公开版页面不完整，请稍后重试")
    manifest = rooms.public_document(directory, ident, work["pages"])
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", work["title"]).strip(" .")[:64] or "作品"
    name = quote(safe + "-公开版.pptx", safe="")
    return StreamingResponse(presentation_bytes(ZipStream(0), directory, manifest["slides"]),
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={**catalog.private_headers(), "Content-Disposition":"attachment; filename=public.pptx; filename*=UTF-8''" + name})


@router.get("/api/decks/{ident}/offline-package")
def download_package(ident: str, request: Request):
    user = database.require_user(request)
    if not siteinfo.windows_packages():
        raise HTTPException(404, "本站未开启 Windows 离线放映包")
    with database.db() as conn:
        deck = catalog.owner_deck(conn, user, ident)
    folder, raw, doc = deck_manifest(deck)
    sources = package_sources(deck, folder, raw, doc)
    path = Path(os.getenv("PPT_WINDOWS_BASE_ZIP", "/offline-distribution/windows-x64.zip"))
    try:
        template = path.open("rb")
    except OSError as exc:
        raise HTTPException(503, "Windows 放映助手尚未就绪，请稍后重试") from exc
    try:
        with ZipFile(template) as base:
            members = set(base.namelist())
            if not {"幕间放映.exe", "runtime/python.exe"}.issubset(members) or members.intersection(sources):
                raise BadZipFile("incompatible Windows template")
    except (OSError, ValueError, BadZipFile) as exc:
        template.close()
        raise HTTPException(503, "Windows 放映助手尚未就绪，请稍后重试") from exc
    # This is also the base name suggested to Windows Explorer when extracting.
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", deck["title"]).strip(" .")[:64] or "课件"
    name = quote("幕间-" + safe + "-Windows.zip", safe="")
    return StreamingResponse(package_bytes(template, sources), media_type="application/zip",
                             headers={**catalog.private_headers(),
                                      "Content-Disposition":"attachment; filename*=UTF-8''" + name})


def archive_state(saved, pages, created, ended):
    if not isinstance(saved, dict) or saved.get("ended") is not True or saved.get("discarded"):
        raise ValueError("只能导入已选择保存的场次")
    ink = saved.get("ink")
    if not isinstance(ink, dict):
        raise ValueError("批注格式无效")
    for key, strokes in ink.items():
        if not isinstance(key, str) or not re.fullmatch(r"0|[1-9][0-9]{0,5}", key):
            raise ValueError("批注页码无效")
        if not isinstance(strokes, list):
            raise ValueError("批注格式无效")
        seen = set()
        for line in strokes:
            ident = line.get("id") if isinstance(line, dict) else None
            if not isinstance(ident, str) or ident in seen:
                raise ValueError("笔画编号无效")
            seen.add(ident)
    state = rooms.initial()
    state.update(page=rooms.integer(saved.get("page"), 0, pages - 1),
                 ink=rooms.clean_ink(ink, pages), ended=True, rev=1)
    if saved.get("timing") is not None:
        timing = rehearsal.offline_clock(saved["timing"], pages, created * 1000, ended * 1000, 0)
        if timing is None or timing["since"] is not None:
            raise ValueError("逐页计时无效")
        state["timing"] = timing
    return state


def unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("记录文件含有重复字段")
        obj[key] = value
    return obj


def store_record(request, raw):
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "无法读取记录文件，请选择助手导出的 .mujian-record.json 文件") from exc
    if (not isinstance(doc, dict) or doc.get("format") != "mujian-record" or
            type(doc.get("version")) is not int or doc["version"] != 1):
        raise HTTPException(422, "不支持的放映记录格式")
    ident, version, session = (doc.get(k) for k in ("deck_id", "manifest_sha256", "session_id"))
    if (not isinstance(ident, str) or not 1 <= len(ident) <= 128 or
            re.search(r"[\x00-\x1f\ud800-\udfff]", ident) or
            not isinstance(version, str) or not re.fullmatch(r"[0-9a-f]{64}", version) or
            not isinstance(session, str) or not re.fullmatch(r"[0-9a-f]{32}", session)):
        raise HTTPException(422, "记录中的课件版本或场次编号无效")
    created, ended = doc.get("created_at"), doc.get("ended_at")
    if (type(created) is not int or type(ended) is not int or
            not 1 <= created <= ended <= 253402214399):
        raise HTTPException(422, "场次时间无效")
    user = database.require_user(request)
    with database.db() as conn:
        deck = catalog.owner_deck(conn, user, ident)
    _, manifest, metadata = deck_manifest(deck)
    if hashlib.sha256(manifest).hexdigest() != version:
        raise HTTPException(409, "本场使用的课件版本与 NAS 不符")
    try:
        state = archive_state(doc.get("state"), len(metadata["slides"]), created, ended)
        canonical = json.dumps(state, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
        raise HTTPException(422, "放映记录无效：" + str(exc)[:120]) from exc

    # Namespacing prevents one account's session identifier blocking another.
    room = "offline_" + hashlib.sha256(f"{user['id']}/{session}".encode()).hexdigest()
    with rooms.room_write(normal=False) as conn:
        # Large imports can span a logout or an administrator revoking a session.
        raw_token = request.cookies.get(database.COOKIE, "")
        current = database.session_user(conn, database.digest(raw_token))
        if not current or current["id"] != user["id"]:
            raise HTTPException(401, "请先登录")
        if not conn.execute("SELECT 1 FROM decks WHERE id=? AND owner_id=? AND status='ready'",
                            (ident, user["id"])).fetchone():
            raise HTTPException(404, "文件不存在")
        existing = conn.execute("SELECT deck_id,created,ended,state FROM rooms WHERE id=?",
                                (room,)).fetchone()
        if existing:
            if tuple(existing) != (ident, created, ended, canonical):
                raise HTTPException(409, "同一场次已导入，但内容与此次文件不同")
        else:
            conn.execute("INSERT INTO rooms(id,deck_id,owner_id,created,ended,state) VALUES(?,?,?,?,?,?)",
                         (room, ident, user["id"], created, ended, canonical))
    return {"redirect":"/archive/" + room + "?view=timing", "already_imported":bool(existing)}


@router.post("/api/offline-records/import")
async def import_record(request: Request):
    await run_in_threadpool(database.require_user, request)
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "请选择 JSON 格式的离线放映记录")
    length = request.headers.get("content-length")
    if length and (not length.isascii() or not length.isdecimal() or len(length) > 10 or int(length) > MAX_RECORD):
        raise HTTPException(413, "放映记录超过 32 MB")
    body = bytearray()
    async for block in request.stream():
        if len(body) + len(block) > MAX_RECORD:
            raise HTTPException(413, "放映记录超过 32 MB")
        body.extend(block)
    return await run_in_threadpool(store_record, request, body)
