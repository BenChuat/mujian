"""Opt-in timing for a disposable single-worker ASGI server. See room_latency_client.py.

Start with PPT_TIMING_FIXTURE=1 and a new DATA_DIR. Never mount live data.
The separate launcher seeds a synthetic deck and session, then instruments their requests.
A SIGUSR1 writes numeric monotonic timestamps and scheduling gaps to the output directory.
"""
import asyncio
import atexit
import base64
import json
import os
import re
import secrets
import signal
import sqlite3
import sys
import threading
import time
from collections import deque
from pathlib import Path

if os.getenv("PPT_TIMING_FIXTURE") != "1":
    raise RuntimeError("Set PPT_TIMING_FIXTURE=1 only for a disposable database.")
from app import app
import database
import rooms

stamp = time.monotonic_ns
output = Path(os.environ["PPT_TIMING_OUTPUT"])
directory = database.DATA
sentinel = directory / ".room-timing-fixture"
if directory.exists() and any(directory.iterdir()) and not sentinel.exists():
    raise RuntimeError("The fixture requires an empty data directory.")
directory.mkdir(exist_ok=True)
sentinel.touch()
if os.environ.get("PPT_TIMING_REUSE_STALL_MS"):
    from room_latency_stall import install
    install(rooms, int(os.environ["PPT_TIMING_REUSE_STALL_MS"]))
database.init_db()
rooms.init_rooms()
# The separate queue process in the standard deployment already holds one SQLite connection.
keeper = sqlite3.connect(directory / "platform.db")
atexit.register(keeper.close)
keeper.execute("SELECT count(*) FROM rooms").fetchone()
png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/u1kAAAAASUVORK5CYII=")
owners = int(os.environ.get("PPT_TIMING_OWNERS","1"))
if not 1 <= owners <= 10:
    raise ValueError("Use 1..10 fixture owners.")
with database.db() as db:
    db.execute("DELETE FROM web_sessions")
    for index in range(owners):
        suffix = f"-{index}" if index else ""
        deck = "fixture-timing" + suffix
        render = directory / "decks" / deck / "render"
        render.mkdir(parents=True, exist_ok=True)
        slides = [{"image": f"{i}.png", "notes": "Fixture notes"+suffix,
                   "hidden": False, "width": 1, "height": 1} for i in (1, 2)]
        for slide in slides:
            (render / slide["image"]).write_bytes(png)
        if os.environ.get("PPT_TIMING_LARGE") == "1":
            # A metadata-heavy presentation with two small reusable test images.
            for n in range(2,102):
                slides.append({"title":f"Fixture {n}", "image":f"{n%2+1}.png", "notes":"测试讲稿用例。"*16,
                               "hidden":False, "width":1600, "height":900, "thumb":f"{n%2+1}.png",
                               "media":[], "steps":n%9,
                               "parts":[{"id":i,"kind":"fixture","x":i+2,"y":n+1,"text":f"demo {n} {i}"} for i in range(5)]})
        (render / "manifest.json").write_text(json.dumps({"slides":slides, "files":["1.png","2.png"]},
                                                         ensure_ascii=False))
        email = "timing" + suffix + "@example.invalid"
        db.execute("INSERT OR IGNORE INTO users(email,password,role,verified,quota,created_at) VALUES(?,'','user',1,10000,0)",(email,))
        owner = db.execute("SELECT id FROM users WHERE email=?",(email,)).fetchone()[0]
        db.execute("INSERT OR IGNORE INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at) VALUES(?,?,'Fixture','pdf',1,'ready',0,0)", (deck,owner))
        token = secrets.token_urlsafe(32)
        db.execute("INSERT INTO web_sessions VALUES(?,?,?)", (database.digest(token),owner,int(time.time())+3600))
        cookie_file = output / ("fixture-cookie"+suffix)
        with os.fdopen(os.open(cookie_file, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "w") as f:
            f.write(token)
active = {}
records = deque(maxlen=10000)
gaps = deque(maxlen=1800)
stalls = deque(maxlen=3600)
heartbeat = 0
pattern = re.compile(r"timing-(\d{1,8})\Z")


def mark(room, name):
    row = active.get(room)
    if row is not None:
        row[name] = stamp()


class TimedLock(asyncio.Lock):
    def __init__(self, room):
        super().__init__()
        self.room = room

    async def acquire(self):
        mark(self.room, "lock_wait")
        result = await super().acquire()
        mark(self.room, "lock")
        return result


class TimedLocks(dict):
    def setdefault(self, key, default=None):
        if key not in self:
            self[key] = TimedLock(key[1] if isinstance(key,tuple) else key)
        return self[key]


rooms.locks = TimedLocks()
original_query = rooms.room_row
original_authority = rooms.authority
original_thread = rooms.run_in_threadpool
original_mutation = rooms.mutation
original_update = rooms.send_update


def query(room, **kwargs):
    mark(room, "auth_start")
    return original_query(room, **kwargs)


def authority(request, row, *args):
    result = original_authority(request, row, *args)
    mark(row["id"], "auth_done")
    return result


def mutation(room, *args):
    mark(room, "thread")
    # Measure the transaction boundaries rather than replacing sqlite3.connect.
    # Private progress now reuses a connection across different worker threads.
    trace = args[4] if len(args) == 5 and args[4] is not None else {}
    try:
        return original_mutation(room, *args[:4], trace)
    finally:
        row = active.get(room)
        if row is not None:
            for field, source in (("begin","begin"), ("write_lock","locked"),
                                  ("commit","commit"), ("committed","committed")):
                if source in trace:
                    row[field] = round(trace[source]*1e9)
            row["closed"] = stamp()
        mark(room, "mutated")


async def thread(fn, *args, **kwargs):
    if fn is not mutation:
        return await original_thread(fn, *args, **kwargs)
    mark(args[0], "submitted")
    result = await original_thread(fn, *args, **kwargs)
    mark(args[0], "resumed")
    return result


async def send_update(room, *args):
    mark(room, "broadcast")
    await original_update(room, *args)
    mark(room, "broadcast_done")


rooms.room_row = query
rooms.authority = authority
rooms.mutation = mutation
rooms.run_in_threadpool = thread
rooms.send_update = send_update
if hasattr(rooms, "dispatch_mutation"):
    original_dispatch = rooms.dispatch_mutation

    async def dispatch(fn, room, msg, pages, role, credential, trace=None):
        # On a shared worker there is no separate threadpool call per socket.
        # The application attributes BEGIN/commit and worker pickup to each job.
        if trace is None:
            trace = {"submitted":time.monotonic()}
        mark(room,"submitted")
        result = await original_dispatch(fn, room, msg, pages, role, credential, trace)
        row = active.get(room)
        if row is not None:
            for name, field in (("thread","worker"),("begin","begin"),("write_lock","locked"),
                                ("commit","commit"),("committed","committed")):
                if field in trace:
                    row[name] = round(trace[field]*1e9)
            row["resumed"] = stamp()
        return result

    rooms.dispatch_mutation = dispatch

if hasattr(rooms, "authorized_room"):
    original_authorized_room = rooms.authorized_room

    def authorized_room(conn, room, *args, **kwargs):
        mark(room, "auth_start")
        result = original_authorized_room(conn, room, *args, **kwargs)
        mark(room, "auth_done")
        return result

    rooms.authorized_room = authorized_room


def gap_probe(loop, expected):
    global heartbeat
    now = stamp()
    heartbeat = now
    if now - expected > 10_000_000:
        gaps.append((expected, now))
    loop.call_later(.05, gap_probe, loop, now + 50_000_000)


def sample_stalls():
    main = threading.main_thread()
    wchan = Path(f"/proc/self/task/{main.native_id}/wchan")
    while True:
        time.sleep(.15)
        now = stamp()
        if not heartbeat or now - heartbeat < 200_000_000:
            continue
        frame = sys._current_frames().get(main.ident)
        stack = []
        while frame and len(stack) < 18:
            stack.append(f"{Path(frame.f_code.co_filename).name}:{frame.f_lineno}:{frame.f_code.co_name}")
            frame = frame.f_back
        try:
            wait = wchan.read_text().strip()
        except OSError:
            wait = ""
        stalls.append((now, wait, stack))


def save():
    # No invitation URLs, credentials, application payloads or room identifiers.
    temp = output / "stages.tmp"
    temp.write_text(json.dumps({"rows": list(records), "gaps": list(gaps), "stalls": list(stalls)}))
    temp.replace(output / "stages.json")


async def instrumented(scope, receive, send):
    if scope["type"] == "lifespan":
        loop = asyncio.get_running_loop()
        loop.call_soon(gap_probe, loop, stamp())
        loop.add_signal_handler(signal.SIGUSR1, save)
        threading.Thread(target=sample_stalls, daemon=True).start()
    if scope["type"] != "websocket":
        return await app(scope, receive, send)
    room = scope["path"].rsplit("/", 1)[-1]

    async def observed_receive():
        event = await receive()
        at = stamp()
        if event.get("text"):
            msg = json.loads(event["text"])
            op = pattern.fullmatch(str(msg.get("id", "")))
            if msg.get("type") == "set" and op:
                active[room] = {"id": int(op[1]), "received": at}
        return event

    async def observed_send(event):
        row = active.get(room)
        if row is None or event.get("type") != "websocket.send":
            return await send(event)
        msg = json.loads(event.get("text", "{}"))
        if msg.get("type") == "ack" and msg.get("id") == f"timing-{row['id']}":
            row["ack"] = stamp()
            await send(event)
            row["ack_done"] = stamp()
            records.append(row)
            del active[room]
        else:
            await send(event)

    await app(scope, observed_receive, observed_send)
