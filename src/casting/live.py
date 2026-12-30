"""Ephemeral mobile-led sessions, owned exclusively by the ASGI event loop.

Only an explicit archive writes room state to the main DB. No active bearer,
guest timing, pointer or screen history in SQLite. Requires one web worker.
"""
import asyncio
import logging
import re
import secrets
import time
from collections import OrderedDict, deque
from contextlib import suppress

from fastapi import HTTPException, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool as thread

import rehearsal
import rooms
from database import COOKIE, digest
from . import store

HOST = "mj_cast_host"
SCREEN = "mj_cast_screen"
TTL = 180
TOKEN = re.compile(r"[a-zA-Z0-9_-]{43}\Z")
shows = {}
waiting = {}
recent = {}
attempts = OrderedDict()
logger = logging.getLogger(__name__)


def secret(req, key):
    value = req.cookies.get(key,"")
    return digest(value) if TOKEN.fullmatch(value) else ""


def cookie(req, response, key, *, persist=False):
    value = req.cookies.get(key,"")
    if not TOKEN.fullmatch(value):
        value = secrets.token_urlsafe(32)
    response.set_cookie(key, value, secure=rooms.BASE.startswith("https:"), httponly=True,
                        samesite="strict", max_age=(store.LIFETIME if key==HOST else store.TRUST_TTL if persist else None))
    return response


def throttle(key, count, period=60):
    # No SQLite commit on the critical path of a simultaneous join.
    now = time.monotonic()
    events = attempts.setdefault(key,deque())
    attempts.move_to_end(key)
    while events and events[0] < now-period:
        events.popleft()
    if len(events) >= count:
        raise HTTPException(429, "尝试次数较多，请稍后再试")
    events.append(now)
    if len(attempts)>4096:
        attempts.popitem(last=False)


def device_name(req):
    ua = req.headers.get("user-agent","")[:500]
    browser = next((n for k,n in (("Edg/","Edge"),("Firefox/","Firefox"),("Chrome/","Chrome"),
                                    ("Safari/","Safari")) if k in ua), "浏览器")
    os = next((n for k,n in (("Android","Android"),("iPhone","iPhone"),("iPad","iPad"),
                    ("Windows","Windows"),("Macintosh","Mac"),("Linux","Linux")) if k in ua), "")
    return (os + " · " + browser) if os else browser


async def send(ws, data):
    if not ws:
        return False
    try:
        async with asyncio.timeout(3):
            await ws.send_json(data)
        return True
    except (TimeoutError, ConnectionError, WebSocketDisconnect, RuntimeError, OSError):
        return False


async def close(ws, code=4001):
    if ws:
        with suppress(Exception):
            async with asyncio.timeout(1):
                await ws.close(code)


def occupied(browser):
    return any(s.receiver==browser and not s.ended for s in shows.values())


def temp_in_use(ident):
    # A switch can be waiting on a durable history write. Protect the new
    # temporary document from another start or deletion in that interval.
    return any(s.doc==ident or s.reserved_temp==ident for s in shows.values())


class Cast:
    def __init__(self, req, source, ident, prepared, confirm):
        self.uid,self.title,self.visible,self.pages,self.root,self.files,self.degraded = prepared
        self.source, self.doc = source, ident
        self.created = self.seen = int(time.time())
        self.id = secrets.token_urlsafe(16)
        self.host = secret(req,HOST)
        self.session = digest(req.cookies.get(COOKIE,"")) if self.uid else None
        self.confirm = confirm
        self.receiver = None
        self.paired = False
        self.reserved_temp = None
        self.label = ""
        self.pending = False
        self.peers = {}
        self.seen_ops = OrderedDict()
        self.state = rooms.initial()
        self.sequence = 0
        self.card_order = 0
        self.painted = None
        self.away = self.black = self.ended = self.finishing = False
        self.renew()

    def renew(self):
        used = {s.code for s in shows.values()}
        self.code = None
        while self.code is None or self.code in used:
            self.code = f"{secrets.randbelow(100000000):08d}"
        self.token = secrets.token_urlsafe(32)
        self.deadline = int(time.time()) + TTL

    def available(self):
        return not self.ended and not self.finishing and self.receiver is None and self.deadline>time.time()

    def expired(self):
        now = time.time()
        return self.ended or now>=self.created+store.LIFETIME or now>=self.seen+store.IDLE

    def owned_by(self, req):
        return (self.host and secret(req,HOST)==self.host and
                (not self.session or digest(req.cookies.get(COOKIE,""))==self.session))

    def authorized(self, req, role):
        if self.expired() or self.finishing:
            return False
        if role == "host":
            return self.owned_by(req)
        return role=="screen" and self.receiver and secret(req,SCREEN)==self.receiver

    def attach(self, browser, label, trusted=False):
        # No await between checking and burning BOTH capabilities.
        if not self.available():
            raise HTTPException(410,"入口已使用或过期，请在手机上重新生成")
        if not browser or occupied(browser):
            raise HTTPException(409,"此屏幕正在放映，请先退出本屏")
        self.receiver, self.label = browser,label
        # Never reset on disconnect, blackout or a deliberate screen change.
        # Back may revoke an unused invite, never a previously connected show.
        self.paired = True
        self.pending = self.confirm and not trusted
        self.deadline = 0
        self.code = self.token = None
        self.seen = int(time.time())

    def card(self):
        # HTTP replies and live events can arrive in the opposite order on
        # mobile. Slide sequence alone does not distinguish a paint receipt.
        self.card_order += 1
        info = dict(id=self.id, order=self.card_order, title=self.title, count=len(self.pages), source=self.source,
                    doc=self.doc, paired=self.paired,
                    degraded=self.degraded, confirm=self.confirm, screen=self.label,
                    connected="screen" in self.peers, pending=self.pending, away=self.away,
                    painted=self.painted, page=self.state["page"], black=self.black,
                    left=max(0, self.deadline-int(time.time())))
        if self.available():
            info.update(link=rooms.BASE+"/tv#"+self.token, code=self.code)
        return info

    def frame(self, role, *, lines=True, start=False, ack=None):
        if role=="screen" and (self.pending or self.black):
            return dict(type="waiting" if self.pending else "black",seq=self.sequence)
        s = self.state
        fields = {k:s[k] for k in ("page","zoom","cx","cy","rev")}
        if lines:
            fields["lines"] = s["ink"].get(str(s["page"]),[])
        result = dict(type="frame",seq=self.sequence, ack=ack, **fields)
        if start:
            result["pages"] = self.pages if role=="host" else [
                {"width":page["width"],"height":page["height"]} for page in self.pages]
        if role=="host":
            result.update(server_ms=rehearsal.now_ms(), timing=s.get("timing"), card=self.card())
        return result

    async def host_status(self):
        await send(self.peers.get("host"),{"type":"status","card":self.card()})

    async def broadcast(self, **options):
        # A phone in the background must not hold up the projector's frame.
        async def deliver(role, ws):
            if self.peers.get(role) is ws and not self.ended:
                if not await send(ws,self.frame(role,**options)):
                    await close(ws,1013)
        await asyncio.gather(*(deliver(role,ws) for role,ws in self.peers.items()))

    async def detach(self, renew=False):
        previous = self.peers.pop("screen",None)
        self.receiver = self.painted = None
        self.away = self.pending = False
        self.label = ""
        self.sequence += 1
        if renew and not self.ended:
            self.renew()
        await send(previous, {"type":"exit"})
        await close(previous)
        await self.host_status()

    async def finish(self, save, *, successor=None, cancel_wait=False):
        if self.finishing or self.ended:
            raise HTTPException(409,"本场正在结束")
        if save and self.source!="library":
            raise HTTPException(403,"此类放映不保存记录")
        if cancel_wait and (self.paired or self.state.get("timing") or self.state["ink"]):
            raise HTTPException(409,"屏幕已接入或有放映内容，已保留本场")
        self.finishing = True
        if successor and successor.source=="temp":
            self.reserved_temp = successor.doc
        try:
            result = {"saved":save, "id":self.id}
            if save:
                # Treat a failed archive write as retryable. No changes to live
                # state until the single durable insert has succeeded.
                state = dict(self.state)
                if "timing" in state:
                    timing = state["timing"]
                    state["timing"] = dict(timing,pages=dict(timing["pages"]))
                cmd = {"type":"end", "save":True}
                rooms.apply_message(state,cmd,len(self.pages),"display")
                rehearsal.update(state,cmd,state["page"],len(self.pages),self.created*1000,rehearsal.now_ms())
                await thread(store.persist, self, state)
                result["archive"] = "/archive/"+self.id+("?view=timing" if "timing" in state else "")
            elif cancel_wait:
                # Going back from an unused invitation keeps the prepared file
                # selectable until normal temporary storage expiry.
                result["cancelled"] = True
            elif self.source=="temp":
                await thread(store.discard,self.doc,self.uid)
            if successor:
                successor.renew()
            self.ended = True
            shows.pop(self.id,None)
            if successor:
                shows[successor.id] = successor
            recent[self.id] = (time.time()+120,self.host,self.session,result)
        finally:
            self.reserved_temp = None
            self.finishing = False
        peers = tuple(self.peers.items())
        self.peers.clear()
        for role,ws in peers:
            await send(ws,{"type":"exit",**(result if role=="host" else {})})
            await close(ws)
        return result

    async def command(self, role, ws, msg):
        state = self.state
        kind = msg.get("type")
        other = "host" if role=="screen" else "screen"
        peer = self.peers.get(other)
        if kind in ("ping","echo"):
            nonce = msg.get("id")
            if not isinstance(nonce,str) or not rooms.SID.fullmatch(nonce):
                return
            if kind=="ping":
                await send(ws,dict(type="pong",id=nonce))
            await send(peer,dict(type=kind,id=nonce))
            return
        # Resuming a hidden tab during consent or blackout must send a
        # restricted snapshot. A generic error here creates a sync loop.
        if kind=="sync":
            await send(ws,self.frame(role,start=True))
            return
        if kind=="away" and role=="screen":
            self.away=True
            self.painted=None
            await self.host_status()
            return
        if kind=="paint" and role=="screen" and msg.get("seq")==self.sequence and not self.pending:
            if not self.black and msg.get("page")==state["page"]:
                self.away=False
                self.painted=state["page"]
                await self.host_status()
            return
        if kind=="failed" and role=="screen":
            await send(peer,{"type":"error","detail":"屏幕加载失败，请检查网络或在电脑重试"})
            return
        if self.pending or (self.black and role=="screen"):
            raise ValueError("请等待手机允许放映")
        if role=="host" and kind=="timer":
            rehearsal.update(state,msg,state["page"],len(self.pages),self.created*1000,rehearsal.now_ms())
            await send(ws,self.frame(role,lines=False))
            return
        if role=="host" and kind=="black" and type(msg.get("value")) is bool:
            if self.black != msg["value"]:
                self.black = msg["value"]
                self.sequence += 1
                self.painted = None
                if self.black and msg.get("pause") is True:
                    rehearsal.update(state,{"type":"timer","action":"pause"},state["page"],len(self.pages),
                                     self.created*1000,rehearsal.now_ms())
            await self.broadcast(start=True)
            return
        if msg.get("seq") != self.sequence:
            await send(ws,self.frame(role))
            return
        if role=="host" and not self.black and (not peer or self.painted!=state["page"]):
            raise ValueError("请等待屏幕显示当前页")
        if kind in ("laser","draft","cancel"):
            if msg.get("page")!=state["page"]:
                return
            if kind=="laser":
                packet=rooms.laser_event(msg,len(self.pages))
            else:
                ident=msg.get("stroke_id")
                if not isinstance(ident,str) or not rooms.SID.fullmatch(ident):
                    return
                packet=dict(type=kind,page=state["page"],stroke_id=ident)
                if kind=="draft":
                    packet["stroke"]=rooms.stroke(dict(id=ident,points=msg.get("points"),
                        color=msg.get("color"),width=msg.get("width")))
                    if len(packet["stroke"]["points"])>64:
                        return
            if not self.black:
                await send(peer, packet)
            return
        ident = msg.get("id")
        if not isinstance(ident,str) or not rooms.SID.fullmatch(ident):
            raise ValueError("操作标识无效")
        if ident in self.seen_ops:
            await send(ws,self.frame(role,ack=ident))
            return
        current = state["page"]
        if kind=="navigate":
            page = rooms.integer(msg.get("to"),0,len(self.pages)-1)
            action = dict(type="set",patch=dict(page=page,step=0,cx=.5,cy=.5,zoom=1))
        elif kind=="view":
            zoom = rooms.number(msg.get("zoom"),1,8)
            edge = .5/zoom
            def center(k):
                return min(1-edge,max(edge,rooms.number(msg.get(k),0,1)))
            action = dict(type="set",patch=dict(zoom=zoom,cx=center("cx"),cy=center("cy")))
        elif kind in ("ink","undo","erase","clear") and msg.get("page")==current:
            if kind=="ink" and len(state["ink"].get(str(current),()))>=2000:
                raise ValueError("本页批注较多，请先擦除部分笔迹")
            action=msg
        else:
            raise ValueError("本屏无权执行此操作")
        rooms.apply_message(state,action,len(self.pages),"remote")
        rehearsal.update(state,action,current,len(self.pages),self.created*1000,rehearsal.now_ms())
        self.seen_ops[ident]=True
        if len(self.seen_ops)>512:
            self.seen_ops.popitem(last=False)
        if current!=state["page"]:
            self.sequence+=1
            self.painted=None
        await self.broadcast(ack=ident, lines=kind!="view")


async def sweep():
    turns = 0
    while True:
        await asyncio.sleep(5)
        turns += 1
        try:
            for ident,(expiry,*_) in list(recent.items()):
                if expiry<time.time():
                    recent.pop(ident,None)
            active=[s for s in shows.values() if not s.finishing]
            revoked=await thread(store.invalid,active) if active else []
            for show in active:
                if (show.expired() or show in revoked) and not show.ended and not show.finishing:
                    await show.finish(False)
            if turns%12==0:
                await thread(store.cleanup,[s.doc for s in shows.values() if s.source=="temp" and s.peers])
        except Exception:
            logger.exception("Cast cleanup will retry")

def status():
    return [dict(label=s.title if s.source!="temp" else "临时文稿",
                 detail=rooms.moment(s.created)+" · 手机发起",status=f"{len(s.peers)} 个连接",live=True)
            for s in list(shows.values()) if s.peers and not s.ended]
