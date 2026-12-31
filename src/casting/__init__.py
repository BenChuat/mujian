"""Controller-first HTTPS entry points and a deliberately restricted screen role."""
import asyncio
import json
import re
import time

import anyio
from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool as thread

import catalog
import rooms
from database import COOKIE, UPLOAD_MAX, db, digest, get_user, require_user
from . import live, native, pace, practice, store

router = APIRouter()
router.include_router(native.router)
router.include_router(practice.router)
router.include_router(pace.router)


def shell(req, role):
    package = catalog.android_package() if role=="host" and "MujianApp/" in req.headers.get("user-agent","") else None
    response = catalog.templates.get_template("casting.html").render(role=role,package=package)
    html = HTMLResponse(response, headers={
        "Cache-Control":"no-store","X-Frame-Options":"DENY",
        "Permissions-Policy":"camera=(), microphone=(), geolocation=()",
        "Content-Security-Policy":"default-src 'self'; base-uri 'none'; form-action 'self'; object-src 'none'; "
          "frame-ancestors 'none'; frame-src 'none'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
          "connect-src 'self' "+rooms.BASE.replace("http","ws",1),
    })
    key = live.HOST if role=="host" else live.SCREEN
    if role=="host" or not live.secret(req,key):
        live.cookie(req,html,key)
    return html


@router.get("/mobile")
def controller(request: Request):
    return shell(request,"host")


@router.api_route("/tv",methods=["HEAD","GET"])
def screen(request: Request):
    return shell(request,"screen")


@router.get("/api/android/update")
def android_update():
    release = catalog.android_package()
    if not release:
        raise HTTPException(503,"暂无可用的安装包，请稍后重试")
    fields = {k:release[k] for k in ("version","code","min_sdk","size","notes")}
    return JSONResponse(dict(fields,sha256=release["checksum"]),headers={"Cache-Control":"no-store"})


@router.api_route("/android",methods=["HEAD","GET"])
def apk(code: int | None = None):
    release = catalog.android_package()
    if not release:
        raise HTTPException(404)
    if code is not None and code!=release["code"]:
        raise HTTPException(409,"版本已变化，请重新检查更新")
    filename = release["filename"]
    return FileResponse(catalog.ANDROID_DIR/filename.lower(), media_type="application/vnd.android.package-archive",
                        filename=filename,headers={"Cache-Control":"no-store"})


def host_of(req):
    # A pending archive still owns its slot until the write actually commits.
    return next((s for s in live.shows.values()
                 if s.owned_by(req) and (s.finishing or not s.expired())),None)


@router.get("/api/cast/me")
async def who(request: Request):
    user = await thread(store.identity,request)
    uploads = await thread(store.uploads,user["id"]) if user else []
    current = host_of(request)
    data = dict(user=user, temps=uploads, current=current.card() if current else None,
                max=UPLOAD_MAX, url=rooms.BASE+"/tv", instance=catalog.siteinfo.describe())
    return live.cookie(request,JSONResponse(data),live.HOST)


@router.get("/api/cast/list")
def listing(request: Request, source: str="library", q: str="", p: int=1):
    return store.list_sources(get_user(request),source,q,p)


@router.post("/api/cast/temp")
async def temporary(request: Request, filename: str, size: int):
    live.throttle("upload:"+catalog.client_ip(request),25,600)
    return await catalog.stream_upload(request,filename,size,temporary=True)


@router.post("/api/cast/temp/paired")
async def temporary_pair(request: Request, filename: str, size: int, pdf_size: int):
    live.throttle("upload:"+catalog.client_ip(request),25,600)
    return await catalog.stream_upload(request,filename,size,temporary=True,pdf_size=pdf_size)


@router.get("/api/cast/progress/{ident}")
def progress(request: Request, ident: str):
    user = require_user(request)
    if store.TEMP_ID.fullmatch(ident):
        return store.uploads(user["id"],ident)[0]
    with db() as conn:
        deck = catalog.owner_deck(conn,user,ident)
    data = {key:deck[key] for key in ("id","title","status","error")}
    if data["status"]=="ready":
        doc=catalog.read_manifest(ident)
        if doc.get("paired"):
            data["dual"]=True
        slides=doc["slides"]
        data["pages"]=sum(not s.get("hidden") for s in slides)
    return data


@router.delete("/api/cast/temp/{ident}")
async def cancel(request: Request, ident: str):
    user = await thread(require_user,request)
    if live.temp_in_use(ident):
        raise HTTPException(409,"请先结束当前放映")
    await thread(store.discard,ident,user["id"])
    return {"ok":True}


def require_show(ident, req, role="host"):
    show = live.shows.get(ident)
    if not show or not show.authorized(req,role):
        raise HTTPException(410,"本场已结束、过期或本屏已退出")
    return show


async def checked(ident, req, role="host"):
    show = require_show(ident,req,role)
    await thread(store.check, show)
    return require_show(ident,req,role)


@router.post("/api/cast/start")
async def start(request: Request):
    values = await rooms.room_fields(request)
    ident,source = values.get("id"),values.get("source")
    if not live.secret(request,live.HOST):
        raise HTTPException(401,"请重新打开控制器")
    if (not isinstance(ident,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}",ident)
            or source not in ("library","public","temp")):
        raise HTTPException(422,"请选择要播放的文稿")
    live.throttle("start:"+catalog.client_ip(request),60)
    replacing = "replace" in values
    if replacing:
        if (not isinstance(values["replace"],str) or type(values.get("save")) is not bool
                or type(values.get("paired")) is not bool):
            raise HTTPException(422,"请确认要切换的场次和是否保存记录")
        await checked(values["replace"],request)
    # Prepare and authorize the selection BEFORE touching the previous show.
    prepared = await thread(store.prepare,request,source,ident)
    show = live.Cast(request,source,ident,prepared,values.get("confirm") is True)
    previous = host_of(request)
    if source=="temp" and live.temp_in_use(ident):
        raise HTTPException(409,"此临时稿正在其他设备放映")
    if replacing:
        # A second tap, another tab or a late screen claim cannot displace a
        # different session, even if its title happens to be the same.
        if (not previous or previous.id!=values["replace"] or previous.paired!=values["paired"]
                or (previous.source,previous.doc)==(source,ident)):
            raise HTTPException(409,"当前场次已变化，请重新选择文稿")
        with anyio.CancelScope(shield=True):
            await previous.finish(values["save"],successor=show)
    else:
        if previous:
            raise HTTPException(409,"已有进行中的放映，请确认是否切换")
        if len(live.shows)>=64:
            raise HTTPException(503,"当前场次较多，请稍后再试")
        live.shows[show.id]=show
    return show.card()


@router.get("/api/cast/devices")
async def devices(request: Request):
    user = await thread(require_user,request)
    browser = live.secret(request,live.HOST)
    data = await thread(store.devices,user["id"])
    return [{"id":r["id"],"label":r["label"],"last":r["last_used"],
             "current":any(s.host==browser and s.uid==user["id"] and s.receiver==r["browser"] for s in live.shows.values()),
             "status":"busy" if live.occupied(r["browser"]) else "online" if r["browser"] in live.waiting else "offline"}
            for r in data]


@router.post("/api/cast/devices")
async def update_devices(request: Request):
    values = await rooms.room_fields(request)
    user = await thread(require_user,request)
    action = values.get("action")
    if action not in ("remove","rename") or not isinstance(values.get("id"),str):
        raise HTTPException(422)
    await thread(store.edit_device,user["id"],action,values.get("label"),values["id"])
    return {"ok":True}


@router.get("/api/cast/receiver")
async def receiver(request: Request):
    browser = live.secret(request,live.SCREEN)
    trusted = bool(browser and await thread(store.known,browser))
    return live.cookie(request,JSONResponse({"trusted":trusted}),live.SCREEN,persist=trusted)


@router.post("/api/cast/redeem")
async def redeem(request: Request):
    values = await rooms.room_fields(request)
    browser = live.secret(request,live.SCREEN)
    live.throttle("ip:"+catalog.client_ip(request),80)
    live.throttle("screen:"+browser,10)
    code = values.get("code")
    token = values.get("token")
    if isinstance(code,str) and re.fullmatch("[0-9]{8}",code):
        match = lambda s:s.code==code
    elif isinstance(token,str) and live.TOKEN.fullmatch(token):
        match = lambda s:s.token==token
    else:
        raise HTTPException(422,"请检查放映码")
    show = next((s for s in live.shows.values() if s.available() and match(s)),None)
    if not show or not browser:
        raise HTTPException(410,"放映码或链接已失效，请检查或在手机上换码")
    await thread(store.check,show)
    # A concurrent reissue may have replaced the invite during the database check.
    if not match(show) or show.expired():
        raise HTTPException(410,"入口已使用或过期")
    show.attach(browser,live.device_name(request))
    await show.host_status()
    return {"id":show.id}


@router.get("/api/cast/{ident}/{role}/page/{index}")
async def slide(request: Request, ident: str, role: str, index: int, thumb: bool=False):
    show = require_show(ident,request,role)
    def visible():
        if role=="screen" and (show.pending or show.black or abs(index-show.state["page"])>1):
            raise HTTPException(403,"当前页面不可见")
    visible()
    path = await thread(store.image,show,index,thumb)
    require_show(ident,request,role)
    visible()
    return FileResponse(path,headers={"Cache-Control":"private, no-store"})


@router.post("/api/cast/{ident}/leave")
async def leave(request: Request, ident: str):
    show = require_show(ident,request,"screen")
    await show.detach(renew=True)
    return {"ok":True}


@router.post("/api/cast/{ident}/control")
async def control(request: Request, ident: str):
    values = await rooms.room_fields(request)
    action = values.get("action")
    if action in ("end","cancel_wait") and ident in live.recent:
        _,owner,session,result=live.recent[ident]
        if owner==live.secret(request,live.HOST) and (not session or session==digest(request.cookies.get(COOKIE,""))):
            return result
    show = await checked(ident,request)
    if action=="cancel_wait":
        with anyio.CancelScope(shield=True):
            return await show.finish(False,cancel_wait=True)
    if action=="end":
        if type(values.get("save")) is not bool:
            raise HTTPException(422,"请选择是否保存")
        if "paired" in values and values["paired"] is not show.paired:
            raise HTTPException(409,"屏幕状态已变化，请重新确认")
        with anyio.CancelScope(shield=True):
            return await show.finish(values["save"])
    if action=="refresh":
        live.throttle("refresh:"+show.host,25)
        await show.detach(renew=True)
    elif action=="allow" and show.pending:
        show.pending=False
        await show.broadcast(start=True)
    elif action=="confirm" and not show.receiver:
        show.confirm=values.get("value") is True
        await show.host_status()
    elif action=="trust" and show.uid and "screen" in show.peers and not show.pending and show.painted is not None:
        await thread(store.edit_device,show.uid,"trust",values.get("label"),browser=show.receiver)
        await live.send(show.peers.get("screen"),{"type":"trusted"})
    elif action=="target" and show.uid and isinstance(values.get("device"),str):
        if not show.available():
            raise HTTPException(409,"请重新生成入口")
        browser, label = await thread(store.edit_device,show.uid,"use",ident=values["device"])
        ws = live.waiting.get(browser)
        if not ws or live.occupied(browser):
            raise HTTPException(409,"此设备正忙或尚未打开接收页")
        show.attach(browser,label,trusted=True)
        if not await live.send(ws,{"type":"start","id":ident}):
            if show.receiver==browser:
                await show.detach(renew=True)
            raise HTTPException(409,"未能联系到接收页，请重试")
        await show.host_status()
    else:
        raise HTTPException(403,"暂时不能执行此操作")
    return show.card()


@router.websocket("/ws/cast-idle")
async def idle(ws: WebSocket):
    browser = live.secret(ws,live.SCREEN)
    if (not rooms.request_origin_allowed(ws.headers.get("origin")) or not browser or
            not await thread(store.known,browser)):
        await ws.close()
        return
    await ws.accept()
    previous = live.waiting.get(browser)
    live.waiting[browser]=ws
    try:
        await live.close(previous)
        while live.waiting.get(browser) is ws:
            ping = await asyncio.wait_for(ws.receive_text(),40)
            if ping!="ping" or not await thread(store.known,browser):
                break
            await live.send(ws,{"type":"pong"})
    except (TimeoutError,WebSocketDisconnect,RuntimeError):
        pass
    finally:
        if live.waiting.get(browser) is ws:
            live.waiting.pop(browser,None)
        await live.close(ws)


@router.websocket("/ws/cast/{ident}/{role}")
async def channel(ws: WebSocket, ident: str, role: str):
    if not rooms.request_origin_allowed(ws.headers.get("origin")):
        await ws.close()
        return
    await ws.accept()
    try:
        show = await checked(ident,ws,role)
    except HTTPException:
        await live.close(ws,4003)
        return
    previous = show.peers.get(role)
    show.peers[role]=ws
    if role=="screen":
        show.painted=None
        show.away=False
    show.seen=int(time.time())
    try:
        await live.close(previous,4002)
        if show.peers.get(role) is not ws or not show.authorized(ws,role):
            return
        await live.send(ws,show.frame(role,start=True))
        if role=="screen":
            await show.host_status()
        window,count = time.monotonic(),0
        while show.peers.get(role) is ws:
            raw = await asyncio.wait_for(ws.receive_text(),35)
            if show.peers.get(role) is not ws or show.ended:
                break
            if show.finishing:
                continue
            if show.expired() or len(raw)>384000:
                break
            if time.monotonic()-window>=1:
                window,count=time.monotonic(),0
            count+=1
            if count>180:
                break
            show.seen=int(time.time())
            try:
                msg=json.loads(raw)
                if not isinstance(msg,dict):
                    raise ValueError("消息无效")
                await show.command(role,ws,msg)
            except (ValueError,OverflowError,RecursionError,TypeError) as error:
                await live.send(ws,{"type":"error","detail":str(error)[:90] if type(error)==ValueError else "操作无效"})
    except (TimeoutError, WebSocketDisconnect, RuntimeError, KeyError):
        pass
    finally:
        if show.peers.get(role) is ws:
            show.peers.pop(role,None)
            if role=="screen":
                show.painted=None
                show.away=False
                await show.host_status()
            if show.source=="temp" and not show.peers and not show.ended:
                await thread(store.extend_temp,show.doc,show.uid)
        await live.close(ws,1013)
