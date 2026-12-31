import asyncio
import logging
import secrets
import time
import traceback
from contextlib import asynccontextmanager, suppress
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from urllib.parse import urlencode, urlsplit
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.exception_handlers import http_exception_handler

import admin_overview
from bridge import api as integration_api, web as integration_web, store as integration_store, maintenance
import catalog
import casting
import profiles
import offline_catalog
from database import SETUP_COOKIE, get_setup_user, init_db
import rooms
from starlette.concurrency import run_in_threadpool


@asynccontextmanager
async def lifespan(app):
    init_db()
    rooms.init_rooms()
    integration_store.init()
    await run_in_threadpool(maintenance.recover)
    app.state.integration_calls=maintenance.Calls()
    admin_overview.init_schema()
    rooms.responses = admin_overview.responses
    rooms.cast_status = casting.live.status
    tasks = (
        asyncio.create_task(catalog.maintenance_loop()),
        asyncio.create_task(admin_overview.activity_loop()),
        asyncio.create_task(rooms.room_checkpoint_loop()),
        asyncio.create_task(rooms.public_cleanup_loop()),
        asyncio.create_task(casting.live.sweep()),
        asyncio.create_task(app.state.integration_calls.loop()),
    )
    try:
        yield
    finally:
        rooms.responses = None
        rooms.cast_status = None
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        await run_in_threadpool(app.state.integration_calls.flush)
        await run_in_threadpool(admin_overview.flush_activity)


app = FastAPI(title="幕间", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware,allowed_hosts=[urlsplit(rooms.BASE).hostname,"localhost","127.0.0.1"])


async def handle_upload(req, call_next):
    started = time.monotonic()
    error = "http"
    try:
        response = await call_next(req)
    except Exception as exc:
        frame = traceback.extract_tb(exc.__traceback__, limit=-1)[0]
        error = f"{type(exc).__name__} in {frame.name}:{frame.lineno}"
        response = JSONResponse({"detail":"服务器处理上传时出错。"},
                                status_code=500)
    if response.status_code >= 400:
        reference = secrets.token_hex(6)
        response.headers["X-Request-ID"] = reference
        logging.getLogger("ppt.upload").warning("upload_failed ref=%s status=%d error=%s elapsed_ms=%d",
            reference, response.status_code, error, round((time.monotonic()-started)*1000))
    return response


_SETUP_STAGES = {rooms.create_room:"create", rooms.room_details:"config", rooms.invite:"invite",
                 rooms.begin:"begin", rooms.verify:"verify"}


@app.middleware("http")
async def origin_guard(req: Request, call_next):
    if catalog.forbidden_origin(req):
        return JSONResponse({"detail":"请求来源无效"},status_code=403)
    path = req.url.path
    # The gallery landing page still hosts the receiver and help. All direct
    # public media, room, download and practice requests also honor the switch.
    if (not catalog.siteinfo.gallery()
            and path.startswith(("/gallery/", "/api/gallery/", "/api/practice/public/"))):
        return JSONResponse({"detail":"本站未开放公共作品"},status_code=404)
    started = time.monotonic() if path.startswith(("/api/rooms", "/api/join/")) else None
    if req.method == "POST" and path in ("/api/decks","/api/decks/paired","/api/cast/temp","/api/cast/temp/paired"):
        response = await handle_upload(req, call_next)
    else:
        response = await call_next(req)
    if started is not None:
        stage = _SETUP_STAGES.get(req.scope.get("endpoint"))
        if stage:
            rooms.observe_setup(stage, started)
    if getattr(req.state, "integration_app", None) and hasattr(req.app.state,"integration_calls"):
        endpoint=req.scope.get("endpoint")
        req.app.state.integration_calls.record(req.state.integration_app,getattr(endpoint,"__name__","unknown"),
                                               response.status_code)
    admin_overview.collect_activity(req, response)
    response.headers.setdefault("Referrer-Policy","no-referrer")
    response.headers.setdefault("X-Content-Type-Options","nosniff")
    if not path.startswith("/static/"):
        response.headers.setdefault("Cache-Control","no-store")
    elif response.status_code in (200, 206, 304):
        if path + "?" + req.url.query in catalog.versioned_assets:
            policy = "public, max-age=604800, immutable"
        elif path.startswith("/static/maps/") or path == "/static/studio-stage.webp":
            policy = "public, max-age=86400"
        else:
            # Keep service-worker / portable player entry points revalidatable.
            policy = "no-cache"
        response.headers.setdefault("Cache-Control",policy)
    return response


@app.exception_handler(StarletteHTTPException)
async def http_error(req: Request, exc):
    if req.method == "GET" and "text/html" in req.headers.get("accept",""):
        if exc.status_code == 401:
            target = req.url.path + (("?" + req.url.query) if req.url.query else "")
            if req.cookies.get(SETUP_COOKIE):
                pending = await run_in_threadpool(get_setup_user, req)
                if pending:
                    destination = catalog.login_destination(target, pending["role"])
                    return RedirectResponse(catalog.setup_destination(destination), status_code=303)
            if req.url.path == "/profile/setup":
                target = catalog.safe_next(req.query_params.get("next"))
            return RedirectResponse("/login?" + urlencode({"next":target}), status_code=303)
        messages = {403: "当前账号无法访问此页", 404: "页面或文件已不存在",
                    410: "此链接已过期", 503: "服务暂时繁忙，请稍后重试"}
        if exc.status_code in messages:
            result = rooms.archive_response("notice", messages[exc.status_code], parent_label="我的文件",
                                            parent_url="/library", pages=1)
            result.status_code = exc.status_code
            return result
    return await http_exception_handler(req, exc)


@app.get("/healthz")
async def health():
    return {"status":"ok"}


@app.get("/sw.js")
def service_worker():
    return FileResponse(rooms.STATIC/"sw.js", media_type="text/javascript",
                        headers={"Service-Worker-Allowed":"/","Cache-Control":"no-cache"})

app.include_router(integration_api.router)
app.include_router(integration_web.router)
app.include_router(casting.router)
app.include_router(rooms.router)
app.include_router(profiles.router)
app.include_router(catalog.router)
app.include_router(offline_catalog.router)
app.mount("/static",StaticFiles(directory=rooms.STATIC),name="static")
