"""Single-deck LAN server. The NAS catalog, accounts and admin APIs are never mounted."""
import asyncio
from contextlib import asynccontextmanager, suppress
from functools import partial
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import tempfile
import time
from urllib.parse import urlsplit
import uuid

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers

import database
import rooms
from .network import LocalNetwork

LOCAL_DECK = "portable-deck"
STATIC_FILES = set("""
    player.css player.js player-ink.js player-laser.js player-storage.js player-portable.js player-latency.js rehearsal.js pace.js pace.css
    engine.js engine-assets.json vendor/ppt-viewer.js vendor/qrcode.js
""".split())


class PortableDeck:
    def __init__(self, root):
        self.root = root.resolve()
        self.render = (self.root / "render").resolve()
        self.metadata = json.loads((root / "deck.json").read_bytes())
        raw = (self.render / "manifest.json").read_bytes()
        if (self.metadata.get("format") != "mujian-deck" or self.metadata.get("version") != 1 or
                not isinstance(self.metadata.get("deck_id"), str) or not self.metadata["deck_id"] or
                not isinstance(self.metadata.get("title"), str) or
                self.metadata.get("manifest_sha256") != hashlib.sha256(raw).hexdigest()):
            raise ValueError("课件信息校验失败，请从幕间重新下载并完整解压。")
        self.manifest, declared = database.parse_render_bytes(raw)
        self.assets = set(declared)
        self.assets.update(slide["thumb"] for slide in self.manifest["slides"] if slide.get("thumb"))
        if self.manifest.get("dynamic"):
            self.assets.add(self.manifest["dynamic"])
        if not any(not slide.get("hidden") for slide in self.manifest["slides"]):
            raise ValueError("课件中没有可放映的页面。")
        # The shared WebSocket protocol reads the manifest from its private DB directory.
        # Link or copy only this small file. Slide and media bytes stay in the package.
        target = database.DECKS / LOCAL_DECK / "render"
        target.mkdir(parents=True)
        (target / "manifest.json").write_bytes(raw)

    def asset(self, name):
        if name not in self.assets or "\\" in name or ".." in PurePosixPath(name).parts:
            raise HTTPException(404)
        target = (self.render / name).resolve()
        if self.render not in target.parents or not target.is_file():
            raise HTTPException(404)
        return FileResponse(target)

    def record_file(self, room):
        return self.root / ("幕间记录-" + room + ".mujian-record.json")

    def save_record(self, room, created, ended, state):
        record = {"format":"mujian-record", "version":1, "session_id":room,
                  "deck_id":self.metadata["deck_id"], "manifest_sha256":self.metadata["manifest_sha256"],
                  "created_at":created, "ended_at":ended,
                  "state":{key:state[key] for key in ("ended", "page", "ink", "timing") if key in state}}
        staged = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.root,
                                             prefix=".record-", suffix=".tmp", delete=False) as out:
                staged = Path(out.name)
                json.dump(record, out, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                out.flush()
                os.fsync(out.fileno())
            os.replace(staged, self.record_file(room))
        except OSError as exc:
            raise ValueError("记录未保存，请确认放映包文件夹可写且有可用空间，然后再次选择「保存并结束」。") from exc
        finally:
            if staged:
                with suppress(OSError):
                    staged.unlink(missing_ok=True)


class LocalOrigin:
    """Accept only this machine's LAN IP or loopback; Chrome uses loopback only for the owner."""
    def __init__(self, app, *, network, owner_cookie):
        self.app, self.network, self.owner_cookie = app, network, owner_cookie

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        local_ip, _ = scope["server"]
        host = headers.get("host", "")
        allowed_name = local_ip if local_ip == self.network.address or local_ip == "127.0.0.1" else ""
        valid_host = bool(allowed_name) and host == f"{allowed_name}:{self.network.port}"
        if self.network.port == 80 and host == allowed_name:
            valid_host = True
        is_owner_interface = local_ip == "127.0.0.1" and ipaddress.ip_address(scope["client"][0]).is_loopback
        scope["portable_loopback"] = is_owner_interface
        unsafe = scope["type"] == "websocket" or scope.get("method") not in ("GET", "HEAD")
        matches_origin = headers.get("origin") == "http://" + host
        # Cookies are host-scoped, not port-scoped. Only this launcher's ticket maps
        # to the shared room API, and never when received on a LAN interface.
        cookies = []
        wrong_interface = False
        for header in headers.getlist("cookie"):
            for field in header.split(";"):
                name, _, value = field.strip().partition("=")
                if name == self.owner_cookie:
                    wrong_interface = not is_owner_interface
                    if is_owner_interface:
                        cookies.append(database.COOKIE + "=" + value)
                elif name.startswith("ppt_remote_"):
                    cookies.append(name + "=" + value)
        if not valid_host or (unsafe and not matches_origin) or wrong_interface:
            if scope["type"] == "websocket":
                return await send({"type":"websocket.close", "code":1008})
            return await JSONResponse({"detail":"请从这台电脑显示的场次地址打开。"}, status_code=403)(scope,receive,send)
        scope = dict(scope, headers=[(key,val) for key,val in scope["headers"] if key.lower() != b"cookie"])
        if cookies:
            scope["headers"].append((b"cookie","; ".join(cookies).encode("latin-1")))

        async def private_send(message):
            if message["type"] == "http.response.start":
                message["headers"] = list(message["headers"]) + [
                    (b"cache-control", b"private, no-store"), (b"referrer-policy", b"no-referrer"),
                    (b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"SAMEORIGIN")]
            await send(message)
        await self.app(scope, receive, private_send)


def create_service(root, port, scratch):
    # No existing database, including a running platform database, may be used by this launcher.
    if database.DATA.resolve() != Path(scratch).resolve() or (database.DATA/"platform.db").exists():
        raise RuntimeError("离线助手需要独立的临时数据目录。")
    database.init_db()
    rooms.init_rooms()
    deck = PortableDeck(Path(root))
    network = LocalNetwork(root,port)
    owner = secrets.token_urlsafe(32)
    bootstrap = secrets.token_urlsafe(32)
    owner_cookie = "mujian_owner_" + secrets.token_hex(8)
    with database.db() as conn:
        now = int(time.time())
        uid = conn.execute("""INSERT INTO users(email,password,verified,profile_completed,quota,created_at)
                              VALUES('local@offline.invalid','',1,1,0,?)""",(now,)).lastrowid
        conn.execute("INSERT INTO web_sessions(token,user_id,expires) VALUES(?,?,?)",
                     (database.digest(owner),uid,now+7*86400))
        conn.execute("""INSERT INTO decks(id,title,owner_id,ext,size,status,created_at,updated_at)
                     VALUES(?,?,?,'pptx',0,'ready',?,?)""",(LOCAL_DECK,deck.metadata["title"],uid,now,now))

    def new_room():
        ident = uuid.uuid4().hex
        return rooms.create_room_record(ident, LOCAL_DECK, rooms.digest(owner),
                  rooms.prepare_room(LOCAL_DECK, rooms.digest(owner)), 1500)["room_id"]

    room_id = new_room()
    invite_key = ""
    current_lock = asyncio.Lock()

    @asynccontextmanager
    async def lifespan(_):
        await network.info()
        try:
            yield
        finally:
            await network.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(LocalOrigin, network=network, owner_cookie=owner_cookie)

    def require_current(room):
        if room != room_id:
            raise HTTPException(404, "找不到这场放映。")

    def require_owner(req):
        token = req.cookies.get(database.COOKIE, "")
        if not req.scope.get("portable_loopback") or not hmac.compare_digest(token.encode(), owner.encode()):
            raise HTTPException(403, "请在放映电脑上操作。")

    @app.get("/start/{key}")
    async def start(key: str, req: Request):
        nonlocal bootstrap
        if not req.scope["portable_loopback"] or not bootstrap or not hmac.compare_digest(key.encode(), bootstrap.encode()):
            raise HTTPException(403, "请通过放映电脑上的幕间助手启动。")
        bootstrap = ""
        response = RedirectResponse("/show/"+room_id,status_code=303)
        response.set_cookie(owner_cookie,owner,httponly=True,samesite="strict",path="/")
        return response

    @app.get("/")
    @app.get("/library")
    def home(req: Request):
        if req.scope["portable_loopback"] and req.cookies.get(database.COOKIE) == owner:
            return RedirectResponse("/show/"+room_id,status_code=303)
        with database.db() as conn:
            row = conn.execute("SELECT remote,ended FROM rooms WHERE id=?",(room_id,)).fetchone()
            token = req.cookies.get("ppt_remote_"+room_id)
            if row and not row["ended"] and token and row["remote"] == rooms.digest(token):
                return RedirectResponse("/remote/"+room_id,status_code=303)
            if invite_key:
                try:
                    rooms.pending(conn,invite_key)
                    return RedirectResponse("/join/"+invite_key,status_code=303)
                except HTTPException:
                    pass
        return HTMLResponse('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
          '<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="4">'
          '<title>等待配对 · 幕间</title><main style="max-width:30em;margin:15vh auto;padding:1rem;'
          'font:1rem/1.65 system-ui;color:#23334c"><h1>等待电脑开启配对</h1>'
          '<p>请在放映电脑上点击「连接设备」。本页会自动打开配对页。</p></main></html>')

    @app.get("/show/{room}")
    @app.get("/present/{room}")
    @app.get("/remote/{room}")
    def player(room: str):
        require_current(room)
        return FileResponse(deck.root/"static"/"show.html",media_type="text/html")

    @app.get("/join/{key}")
    def join(key: str):
        return FileResponse(deck.root/"static"/"show.html",media_type="text/html")

    @app.get("/static/{name:path}")
    def static(name: str):
        if name not in STATIC_FILES:
            raise HTTPException(404)
        path = deck.root / "static" / name
        if not path.is_file():
            raise HTTPException(404)
        types = {".js":"text/javascript", ".css":"text/css", ".json":"application/json"}
        return FileResponse(path,media_type=types.get(path.suffix))

    @app.get("/api/rooms/{room}")
    def config(room: str, req: Request):
        require_current(room)
        result = rooms.get_room(room,req)
        result.update(portable=True, deck_id=deck.metadata["deck_id"])
        return result

    @app.get("/assets/{room}/{name:path}")
    def asset(room: str,name: str,req: Request):
        require_current(room)
        rooms.authority(req,rooms.room_row(room))
        return deck.asset(name)

    @app.post("/api/rooms/{room}/invite")
    async def invite(room: str,req: Request):
        nonlocal invite_key
        require_owner(req)
        async with current_lock:
            require_current(room)
            addr = (await network.info())["address"]
            if not addr:
                raise HTTPException(409, "未找到局域网地址，请连接 Wi-Fi 或创建放映热点。")
            data = await run_in_threadpool(rooms.invite,room,req)
            path = urlsplit(data["url"]).path
            invite_key = path.rsplit("/",1)[1]
            return {**data,"url":f"http://{addr}:{port}{path}"}

    app.add_api_route("/api/join/{key}/begin",rooms.begin,methods=["POST"])
    app.add_api_route("/api/join/{key}/verify",rooms.verify,methods=["POST"])
    app.add_api_route("/api/rooms/{room}/disconnect",rooms.disconnect,methods=["POST"])

    @app.websocket("/ws/{room}")
    async def websocket(ws: WebSocket, room: str):
        if room != room_id:
            await ws.close(1008)
            return
        await rooms.serve_room_socket(ws,room,partial(rooms.mutation,save_record=deck.save_record))

    @app.get("/api/portable/network")
    async def get_network(req: Request):
        require_owner(req)
        return await network.info()

    @app.post("/api/portable/network")
    async def change_network(req: Request):
        require_owner(req)
        payload = await req.json()
        if not isinstance(payload,dict) or not isinstance(payload.get("address"),str):
            raise HTTPException(422,"请选择有效的局域网地址。")
        return await network.info(select=payload["address"])

    @app.post("/api/portable/hotspot")
    async def hotspot(req: Request):
        require_owner(req)
        return await network.start_hotspot()

    @app.get("/api/portable/record")
    def download_record(req: Request):
        require_owner(req)
        path = deck.record_file(room_id)
        if not path.is_file():
            raise HTTPException(404,"本场尚未保存记录。")
        return FileResponse(path,filename=path.name,media_type="application/json")

    @app.post("/api/portable/rooms")
    async def next_room(req: Request):
        nonlocal room_id, invite_key
        require_owner(req)
        async with current_lock:
            with database.db() as conn:
                if conn.execute("SELECT 1 FROM rooms WHERE id=? AND ended IS NULL",(room_id,)).fetchone():
                    raise HTTPException(409,"请先结束当前放映。")
            room_id = await run_in_threadpool(new_room)
            invite_key = ""
            return {"room_id": room_id,"display_url":"/show/"+room_id}

    return app, f"http://127.0.0.1:{port}/start/{bootstrap}"
