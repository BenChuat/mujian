"""Durable private rooms and ephemeral public screenings, served by one web worker."""
import asyncio
from anyio import CancelScope
from starlette.concurrency import run_in_threadpool
from collections import defaultdict, deque
from concurrent.futures import Future
from functools import lru_cache
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime
import hashlib
import hmac
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from weakref import WeakValueDictionary
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.background import BackgroundTask
from jinja2 import Environment, FileSystemLoader, select_autoescape

from database import (COOKIE, DATA, db, get_user, png_size, publication_notes,
                      public_sizes, public_thumbnail, read_render, require_user)
import rehearsal

router = APIRouter()
BASE = os.environ.get("BASE_URL", "https://localhost").rstrip("/")
STATIC = Path(__file__).parent / "static"
clients = defaultdict(dict)
# Keep the per-room lock alive while a connecting socket awaits its first authorized snapshot.
locks = WeakValueDictionary()
creation_gates = WeakValueDictionary()
CREATE_WAIT_SECONDS = 8
CREATE_BUSY_MS = 200
PAIR_BUSY_MS = 1500
# Pending connections are never members of a room. One Web worker serves this
# deployment. A different worker, an old client or a full set falls back to the
# normal cookie-authenticated /ws/{room} upgrade.
PAIR_WAIT_COOKIE = "ppt_join_wait"
PAIR_WAIT_SECONDS = 60
PAIR_WAIT_LIMIT = 64
pair_waits = {}
NAVIGATION_LINK_LIMIT = 32
navigation_links = set()
capabilities = {}
SID = re.compile(r"[A-Za-z0-9_-]{8,100}\Z")
COLOR = re.compile(r"#[a-fA-F0-9]{6}\Z")
ROOM_COLUMNS = """SELECT r.id,r.deck_id,r.owner_id,r.created,r.ended,r.remote,
 d.title,d.status,u.disabled {state_column} FROM rooms r
 JOIN decks d ON d.id=r.deck_id JOIN users u ON u.id=r.owner_id WHERE r.id=?"""
MAX_POINTS = 100_000
ERASE_UNDO_LIMIT = 12
FIRST_NAVIGATION_SLOW_SECONDS = .500
ROOM_CHECKPOINT_PAGES = 256
# Coalesce bursts of page turns on spinning disks. A PASSIVE checkpoint
# remains mandatory under sustained traffic or a growing journal.
ROOM_CHECKPOINT_IDLE = 1.25
ROOM_PAIRING_GRACE = 8
ROOM_CHECKPOINT_POLL = 1
ROOM_CHECKPOINT_LEAD = 5
ROOM_CHECKPOINT_DELAY = 15
ROOM_CHECKPOINT_BURST = 4096
ROOM_AUTOCHECKPOINT = 16384
ROOM_COMMIT_LIMIT = 10
ROOM_COMMIT_WINDOW = .0015
logger = logging.getLogger(__name__)
room_wal_dirty = None
progress_writer = None
# The web app installs a bounded in-memory collector. Portable hosts omit it.
responses = None
cast_status = None
# Public rooms and invitations occupy a separate namespace (private IDs are
# 22 or 32 characters). Only the browser that started a screening can host it.
PUBLIC_KEY = re.compile(r"pub_[A-Za-z0-9_-]{32}\Z")
EXTERNAL_KEY = re.compile(r"ext_[A-Za-z0-9_-]{32}\Z")
TEMP_KEY = re.compile(r"(?:ext|pub)_[A-Za-z0-9_-]{32}\Z")
DISPLAY_COOKIE = "ppt_guest_display"


def display_cookie(room):
    return "mj_screen_"+room if EXTERNAL_KEY.fullmatch(room) else DISPLAY_COOKIE


PUBLIC_IDLE = 15 * 60
PUBLIC_LIFETIME = 24 * 3600
public_lock = threading.Lock()
public_store = None
public_source = None
ROOM_CHILDREN = """
    CREATE TABLE IF NOT EXISTS invites(hash TEXT PRIMARY KEY,
      room TEXT UNIQUE NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
      expires INTEGER NOT NULL, pin TEXT, attempts INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS room_ops(room TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
      op TEXT NOT NULL, PRIMARY KEY(room,op));
"""


def initial():
    return dict(page=0, step=0, zoom=1, cx=.5, cy=.5, media={}, ink={}, rev=0, ended=False)


def init_rooms():
    with db() as con:
        con.executescript("""
          CREATE TABLE IF NOT EXISTS rooms(id TEXT PRIMARY KEY,
            deck_id TEXT NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
            owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created INTEGER NOT NULL, ended INTEGER, state TEXT NOT NULL, remote TEXT);
          CREATE INDEX IF NOT EXISTS room_decks ON rooms(deck_id,created);
          CREATE INDEX IF NOT EXISTS room_owner_recent ON rooms(owner_id,created DESC);
        """ + ROOM_CHILDREN)


def open_public_store(path):
    # Keep state, PINs, timing, ink and idempotency keys out of the platform
    # database (including its WAL, daily snapshots and the author's history).
    c = sqlite3.connect(":memory:", uri=True, check_same_thread=False, timeout=1.5)
    c.row_factory = sqlite3.Row
    c.execute("ATTACH DATABASE ? AS site", (path.as_uri() + "?mode=ro",))
    c.executescript(f"""
        PRAGMA foreign_keys=ON;
        PRAGMA temp_store=MEMORY;
        PRAGMA main.max_page_count=32768;
        CREATE TABLE rooms(id TEXT PRIMARY KEY, publication_id TEXT NOT NULL,
          display TEXT NOT NULL, created INTEGER NOT NULL, seen INTEGER NOT NULL,
          ended INTEGER, state TEXT NOT NULL, remote TEXT);
        CREATE TEMP VIEW published AS
          SELECT p.id,p.title,p.pages FROM site.publications p
          JOIN site.decks d ON d.id=p.deck_id JOIN site.users u ON u.id=d.owner_id
          WHERE p.state='approved' AND u.disabled=0 AND p.pages>0;
        CREATE TEMP VIEW live AS
          SELECT r.*,p.title,p.pages FROM main.rooms r JOIN published p ON p.id=r.publication_id
          WHERE r.ended IS NULL AND r.seen>unixepoch()-{PUBLIC_IDLE}
            AND r.created>unixepoch()-{PUBLIC_LIFETIME};
    """ + ROOM_CHILDREN)
    return c


@contextmanager
def room_connection(key):
    global public_store, public_source
    if EXTERNAL_KEY.fullmatch(key):
        from bridge import live
        with live.connection() as c:
            yield c
        return
    if not TEMP_KEY.fullmatch(key):
        with db() as c:
            yield c
        return
    with public_lock:
        path = (DATA / "platform.db").resolve()
        if public_store is None or path != public_source:
            if public_store is not None:
                public_store.close()
                public_store = None
            public_store = open_public_store(path)
            public_source = path
        with public_store as c:
            yield c


def sweep_public_rooms():
    with public_lock:
        if public_store is not None:
            with public_store as c:
                c.execute("DELETE FROM rooms WHERE id NOT IN (SELECT id FROM live)")
                c.execute("DELETE FROM invites WHERE expires<=unixepoch()")


async def public_cleanup_loop():
    while True:
        await asyncio.sleep(60)
        if public_store is not None:
            try:
                await run_in_threadpool(sweep_public_rooms)
            except sqlite3.Error:
                logger.exception("Temporary room cleanup failed")


@lru_cache(maxsize=32)
def public_manifest(directory, pages):
    # Only the reviewed images and their thumbnails. Never open the source
    # manifest, which can contain hidden slides, notes and the original PPTX.
    # Reading every full-size PNG header on a cold HDD can take seconds.
    # Dimensions never supply paths, slide counts, permissions or notes.
    with room_read() as conn:
        sizes = public_sizes(conn, directory.name, pages)
    try:
        with os.scandir(directory) as entries:
            thumbs = {e.name for e in entries if e.name.endswith(".webp") and e.is_file(follow_symlinks=False)}
    except OSError:
        thumbs = set()
    slides, allowed = [], set()
    for n in range(1, pages+1):
        slide = {"image":f"{n}.png"}
        slide["width"], slide["height"] = sizes[n-1] if sizes else slide_geometry(directory, slide)
        allowed.add(slide["image"])
        thumb = public_thumbnail(n)
        if thumb in thumbs:
            slide["thumb"] = thumb
            allowed.add(thumb)
        slides.append(slide)
    return {"slides":slides}, frozenset(allowed)


def public_document(directory, ident, pages):
    # The cached image metadata is also used by the asset allowlist. Never
    # mutate it or cache a manuscript beyond the lifetime of a publication.
    document, _ = public_manifest(directory, pages)
    notes = publication_notes(ident,reader=room_read)
    if not notes:
        return document
    return {"slides":[{**slide, "notes":notes.get(n, "")}
                      for n,slide in enumerate(document["slides"],1)]}


@router.post("/api/gallery/{ident}/rooms")
async def create_public_room(ident: str, req: Request):
    from catalog import apply_limit, client_ip, limit, PUBLIC_ID
    if not PUBLIC_ID.fullmatch(ident):
        raise HTTPException(404)
    # The per-IP counter is the only persistent write for a public show.
    # Serialize it with short room writes, never the authentication counters.
    key = "public-show:" + client_ip(req)
    with before_write():
        if progress_writer is not None:
            await progress_writer.submit_async(lambda c: apply_limit(c, key, 60, 60), busy_ms=CREATE_BUSY_MS)
        else:
            await run_in_threadpool(limit, key, 60, 60)
    return await run_in_threadpool(open_public_room, ident, req.cookies.get(DISPLAY_COOKIE, ""))


def open_public_room(ident, token):
    room = "pub_" + secrets.token_urlsafe(24)
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        token = secrets.token_urlsafe(32)
    with room_connection(room) as c:
        if not c.execute("SELECT 1 FROM published WHERE id=?", (ident,)).fetchone():
            raise HTTPException(404, "作品不存在或已下架")
        if c.execute("SELECT count(*) FROM rooms").fetchone()[0] >= 128:
            raise HTTPException(503, "当前放映场次较多，请稍后再试")
        c.execute("""INSERT INTO rooms(id,publication_id,display,created,seen,state)
                     VALUES(?,?,?,unixepoch(),unixepoch(),?)""",
                  (room, ident, digest(token), json.dumps(initial())))
    response = JSONResponse({"room_id":room, "display_url":"/show/"+room})
    response.set_cookie(DISPLAY_COOKIE, token, httponly=True, secure=BASE.startswith("https://"),
                        samesite="strict", max_age=PUBLIC_LIFETIME)
    return response


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def room_row(room, *, with_state=False, with_plan=False):
    with room_read(room) as c:
        if EXTERNAL_KEY.fullmatch(room):
            row=c.execute("SELECT * FROM live WHERE id=?", (room,)).fetchone()
            if not row:
                raise HTTPException(404, "本场放映已结束或应用权限已失效")
            return row
        if PUBLIC_KEY.fullmatch(room):
            columns = "id,publication_id,display,created,ended,remote,title,pages"
            if with_state:
                columns += ",state"
            row = c.execute(f"SELECT {columns} FROM live WHERE id=?", (room,)).fetchone()
            if not row:
                raise HTTPException(404, "本场放映已结束、过期或作品已下架")
            return row
        extras = ",r.state" if with_state else ""
        if with_plan:
            extras += ",(SELECT targets FROM deck_preferences WHERE deck_id=r.deck_id) AS pace"
        query = ROOM_COLUMNS.format(state_column=extras)
        row = c.execute(query, (room,)).fetchone()
    if not row or row["disabled"] or row["status"] != "ready":
        raise HTTPException(404, "找不到这场放映")
    return row


def authority(request, row, remote_only=False):
    if not remote_only:
        if "publication_id" in row.keys() or "document_id" in row.keys():
            token = request.cookies.get(display_cookie(row["id"]), "")
            if token and hmac.compare_digest(digest(token), row["display"]):
                return "display"
        else:
            user = get_user(request, reader=room_read)
            if user and row["owner_id"] == user["id"]:
                return "display"
    token = request.cookies.get("ppt_remote_" + row["id"], "")
    if token and row["remote"] and not row["ended"] and hmac.compare_digest(digest(token), row["remote"]):
        return "remote"
    raise HTTPException(403, "请在播放端重新配对")


def render_dir(row):
    if "document_id" in row.keys():
        return DATA/"integrations"/row["document_id"]/"render"
    if "publication_id" in row.keys():
        return DATA / "public" / row["publication_id"]
    return DATA / "decks" / row["deck_id"] / "render"


def manifest_data(row):
    if "document_id" in row.keys():
        from bridge import documents
        return documents.render(row,row["allow_notes"])
    if "publication_id" in row.keys():
        return public_manifest(render_dir(row), row["pages"])
    path = render_dir(row) / "manifest.json"
    try:
        return read_render(path)
    except (OSError, ValueError, KeyError):
        raise HTTPException(409, "文件尚未处理完成")


def manifest(row):
    if "publication_id" in row.keys():
        return public_document(render_dir(row), row["publication_id"], row["pages"])
    return manifest_data(row)[0]


def playback_manifest(row):
    """Trim the browser's online/offline payload only for proven still presentations."""
    doc = manifest(row)
    if doc.get("poster_only") is not True or doc.get("dynamic") != "deck.pptx":
        return doc
    if any(s.get("steps") or s.get("media") or s.get("staticOnly") for s in doc["slides"]):
        return doc
    name = doc["dynamic"]
    files = [f for f in doc.get("files",()) if f != name]
    sizes = dict(doc.get("file_sizes") or {})
    sizes.pop(name,None)
    return {**doc,"dynamic":None,"files":files,"file_sizes":sizes,"total_bytes":sum(sizes.values())}


def presence(room):
    roles = clients.get(room, {}).values()
    return {"remote_connected": "remote" in roles, "display_connected": "display" in roles}


async def broadcast(room, msg, roles=None, *, compact=None, peers=None, exclude=None, edits=None):
    group = [(ws, role) for ws, role in clients.get(room, {}).items()
             if ws is not exclude and (roles is None or role in roles)
             and (peers is None or ws in peers)
             and (edits is None or (ws.query_params.get("ink") == "edit") == edits)
             and (compact is None or (ws.query_params.get("sync") == "compact") == compact)]
    if not group:
        return
    encoded = json.dumps(msg, separators=(",",":"), ensure_ascii=False)
    async def deliver(peer):
        # A disconnect may cancel the broadcast before a task starts.
        # Only allocate the nested coroutine inside its running task.
        await asyncio.wait_for(peer.send_text(encoded), 3)
    results = await asyncio.gather(*(deliver(w) for w,_ in group), return_exceptions=True)
    for (ws,_), result in zip(group, results):
        if isinstance(result, BaseException):
            clients.get(room, {}).pop(ws, None)
            with suppress(Exception):
                await ws.close(1013)


async def drop_remote(room, credential=None, *, ended=False):
    for peer, role in list(clients.get(room, {}).items()):
        if role == "remote" and (ended or peer.state.remote_credential == credential):
            clients[room].pop(peer,None)
            with suppress(Exception):
                if not ended:
                    await peer.send_json({"type":"superseded"})
                await peer.close(1000 if ended else 4403)


def room_lock(room):
    # Contention binds asyncio.Lock to its event loop. A new ASGI lifespan
    # may start before the final reference to a previous host has gone away.
    return locks.setdefault((asyncio.get_running_loop(),room), asyncio.Lock())


async def drop_replaced_remote(room, credential):
    if credential is not None:
        async with room_lock(room):
            await drop_remote(room, credential)


def request_origin_allowed(origin):
    return origin == BASE


def is_sqlite_busy(error):
    return (getattr(error, "sqlite_errorcode", 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


class RoomStorageBusy(HTTPException):
    def __init__(self):
        super().__init__(503, "存储暂时繁忙，请稍后重试",
                         headers={"Retry-After": "2", "X-PPT-Retry-Safe": "1"})


@contextmanager
def before_write():
    try:
        yield
    except sqlite3.OperationalError as exc:
        if is_sqlite_busy(exc):
            raise RoomStorageBusy() from exc
        raise


class RoomReaders:
    """Bound both the file opens and page caches for a burst of player requests.

    Each checkout runs fresh SQL, without caching a session, a remote token or
    a snapshot. No connection is shared by two worker threads at once.
    """
    def __init__(self, path):
        self.path = path
        self.condition = threading.Condition()
        self.idle = [None, None]
        self.closed = False

    def close(self):
        with self.condition:
            self.closed = True
            idle, self.idle = self.idle, []
            self.condition.notify_all()
        for conn in idle:
            if conn is not None:
                conn.close()

    @contextmanager
    def lease(self):
        with self.condition:
            if not self.condition.wait_for(lambda: self.closed or self.idle, timeout=15) or self.closed:
                raise RoomStorageBusy()
            conn = self.idle.pop()
        try:
            if conn is None:
                conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=15)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA query_only=ON")
                conn.execute("PRAGMA cache_size=-512")
            try:
                yield conn
            finally:
                if conn.in_transaction:
                    conn.rollback()
        except sqlite3.Error:
            broken, conn = conn, None
            if broken is not None:
                broken.close()
            raise
        finally:
            with self.condition:
                if not self.closed:
                    self.idle.append(conn)
                    self.condition.notify()
                    conn = None
            if conn is not None:
                conn.close()


def room_read(key=""):
    writer = progress_writer
    if writer is None or TEMP_KEY.fullmatch(key):
        # The public store updates its in-memory "seen" time during authorization.
        return room_connection(key)
    return writer.readers.lease()


def apply_room_actions(conn, actions):
    """Isolate domain errors inside a batch. Commit failures still fail all jobs."""
    if len(actions) == 1:
        return [actions[0](conn)]
    outcomes = []
    for action in actions:
        conn.execute("SAVEPOINT room_action")
        try:
            outcomes.append(action(conn))
        except (HTTPException, ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
            conn.execute("ROLLBACK TO room_action")
            outcomes.append(exc)
        conn.execute("RELEASE room_action")
    return outcomes


class ProgressWriter:
    """Lease a single, warm WAL connection to private progress and pairing jobs.

    SQLite serializes writers even across rooms. On a busy NAS re-opening
    the database and setting up a journal for every arrow press can stall on
    unrelated filesystem work. The short public-show rate counter shares
    this writer. Public room state stays in memory. Never use this connection
    for ink, accounts, completed reports or background checkpoints.
    """
    def __init__(self, path):
        self.path = path
        self.readers = RoomReaders(path)
        self.lock = threading.Lock()
        self.group_lock = threading.Condition()
        self.waiting = {}
        self.burst_until = 0
        self.conn = None
        self.closed = False
        self.last_commit = 0
        self.last_pairing = None
        self.verified_until = 0
        self.deferred_at = None
        self.last_checkpoint = None
        self.slow_commits = deque(maxlen=16)
        self.slow_setup = {}
        self.slow_navigation = None

    def _reset(self):
        conn, self.conn = self.conn, None
        if conn is not None:
            conn.close()

    def close(self):
        self.readers.close()
        with self.lock:
            self.closed = True
            self._reset()

    def _join(self, action, group, trace):
        """Join a writer already waiting for SQLite, or coalesce an active burst.

        The first worker takes the existing lease. While it waits for BEGIN,
        requests with the same lock budget and execution mode can share the
        commit. A synchronous worker must never wait on a leader that still
        needs a free thread in its own pool. Seal the list before running SQL.
        """
        result = Future()
        # The operation becomes owned by this writer when admitted. Even a
        # second cancellation of asyncio.wrap_future must not invalidate the
        # promise while outcomes are being delivered to the other sockets.
        result.set_running_or_notify_cancel()
        with self.group_lock:
            jobs = self.waiting.setdefault(group, [])
            leader = not jobs
            jobs.append((action, result, trace))
            if len(jobs) == ROOM_COMMIT_LIMIT:
                del self.waiting[group]
                self.group_lock.notify_all()
            elif len(jobs) == 2:
                self.burst_until = time.monotonic() + .25
        return result, jobs if leader else None

    def submit(self, action, busy_ms, trace):
        group = (busy_ms, "worker")
        result, jobs = self._join(action, group, trace)
        if jobs is not None:
            self._flush(jobs, group)
        return result.result()

    async def submit_async(self, action, *, busy_ms=None, trace=None, finish=False):
        """Let a burst of requests share one worker as well as one transaction."""
        # A cluster of shows finishing must never borrow the NORMAL connection
        # or share a transaction with a navigation or authentication job.
        group = (busy_ms, "finish" if finish else "async")
        result, jobs = self._join(action, group, trace)
        with CancelScope(shield=True):
            if jobs is not None:
                pending = asyncio.create_task(run_in_threadpool(self._flush, jobs, group))
            else:
                pending = asyncio.wrap_future(result)
            try:
                await asyncio.shield(pending)
            except asyncio.CancelledError:
                # A disconnected socket cannot cancel another room's write
                # or release its own room lock mid-transaction.
                with suppress(Exception):
                    await pending
                raise
        return result.result()

    def _flush(self, jobs, group):
        busy_ms, mode = group
        def seal():
            with self.group_lock:
                if self.waiting.get(group) is jobs:
                    del self.waiting[group]

        worker = time.monotonic()
        timing = {}
        try:
            with self.group_lock:
                if len(jobs) < ROOM_COMMIT_LIMIT and worker < self.burst_until and not self.lock.locked():
                    # Never wait for the rest of the burst on the event loop
                    # or while holding a SQLite lock.
                    self.group_lock.wait(ROOM_COMMIT_WINDOW)
            # Coalesce simultaneous saves/discards behind one FULL commit.
            # The first write takes its usual connection immediately. Followers
            # can join until BEGIN succeeds, including while storage is busy.
            with room_write(normal=mode != "finish", busy_ms=busy_ms, trace=timing,
                            kind="finish" if mode=="finish" else None) as conn:
                seal()
                outcomes = apply_room_actions(conn, [job[0] for job in jobs])
        except BaseException as exc:
            # BEGIN may fail before seal(). A storage/commit failure rolls
            # back every savepoint. No caller may broadcast a tentative state.
            seal()
            for _, future, _trace in jobs:
                future.set_exception(exc)
            return
        for (_, future, trace), outcome in zip(jobs, outcomes):
            if trace is not None:
                if "worker" not in trace:
                    trace["worker"] = max(worker, trace.get("submitted", 0))
                trace.update(timing)
                # A follower can arrive during the leader's BEGIN. Count
                # only the part of that wait experienced by this request.
                for stage in ("begin", "locked"):
                    trace[stage] = max(trace[stage], trace.get("worker", 0))
            if isinstance(outcome, Exception):
                future.set_exception(outcome)
            else:
                future.set_result(outcome)

    @contextmanager
    def lease(self, busy_ms):
        deadline = time.monotonic() + (15000 if busy_ms is None else busy_ms)/1000
        if not self.lock.acquire(timeout=max(0,deadline-time.monotonic())):
            raise RoomStorageBusy()
        try:
            if self.closed:
                raise RoomStorageBusy()
            if self.conn is None:
                conn = self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=0)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("PRAGMA synchronous=NORMAL")
                # Keep an emergency ceiling even if the background task dies.
                # This threshold counts all WAL frames, including copied frames
                # not yet recycled while other clients are reading.
                conn.execute(f"PRAGMA wal_autocheckpoint={ROOM_AUTOCHECKPOINT}")
            remaining = max(0,int((deadline-time.monotonic())*1000))
            self.conn.execute(f"PRAGMA busy_timeout={remaining}")
            try:
                yield self.conn
            finally:
                # A rejected command or a cancellation must never leak its
                # uncommitted writes to the next room borrowing this connection.
                if self.conn.in_transaction:
                    self.conn.rollback()
        except sqlite3.Error:
            self._reset()
            raise
        finally:
            self.lock.release()


def pairing_activity(key, *, verified=False):
    writer = progress_writer
    if writer and not TEMP_KEY.fullmatch(key):
        now = time.monotonic()
        writer.last_pairing = now
        if verified:
            # Picking up the phone and reading the opening notes may take
            # longer than the QR grace period. Use the existing checkpoint
            # budget without resetting its start or extending the size cap.
            writer.verified_until = now + ROOM_CHECKPOINT_DELAY


def observe_setup(stage, started):
    """Event-loop only. Keep counts and maxima by fixed stage, never a URL or token."""
    writer = progress_writer
    duration = time.monotonic() - started
    if writer and duration >= FIRST_NAVIGATION_SLOW_SECONDS:
        count, longest = writer.slow_setup.get(stage, (0, 0))
        writer.slow_setup[stage] = (count + 1, max(longest, round(duration * 1000, 1)))


def checkpoint_room_wal():
    writer = progress_writer
    dirty = room_wal_dirty
    # Reading counters must not open the database once a second, or hold
    # one of the two readers during the potentially slow PASSIVE writeback.
    with room_read() as conn:
        busy, frames, copied = conn.execute("PRAGMA wal_checkpoint(NOOP)").fetchone()
    if busy:
        if dirty is not None:
            dirty.set()
        return
    gap = frames - copied
    # Also count previously copied frames for the size cap. A small
    # uncopied tail must not keep the WAL growing across partial checkpoints.
    if gap <= 0 or (gap < ROOM_CHECKPOINT_PAGES and frames < ROOM_CHECKPOINT_BURST):
        if writer:
            writer.deferred_at = None
        return
    overlap = 0
    if writer and dirty is not None:
        now = time.monotonic()
        if writer.deferred_at is None:
            writer.deferred_at = now
        # With NORMAL, the first writer recycling a checkpointed WAL can
        # block on a header sync. A pause to scan or pick up the remote is
        # not an idle room. Respect both the size and time caps regardless.
        pairing = now < writer.verified_until or (
            writer.last_pairing is not None and now - writer.last_pairing < ROOM_PAIRING_GRACE)
        remaining = writer.deferred_at + ROOM_CHECKPOINT_DELAY - now
        if ((pairing or now - writer.last_commit < ROOM_CHECKPOINT_IDLE)
                and remaining > 0 and frames < ROOM_CHECKPOINT_BURST):
            if not pairing or not ROOM_CHECKPOINT_POLL < remaining <= ROOM_CHECKPOINT_LEAD:
                dirty.set()
                return
            overlap = min(ROOM_CHECKPOINT_IDLE, remaining - ROOM_CHECKPOINT_POLL)
    with ExitStack() as cleanup:
        if overlap:
            # While pairing continues, checkpoint up to a short-lived read
            # snapshot. The next real commit stays in the WAL, so the next
            # turn won't have to restart it. Only this maintenance worker
            # waits. Never borrow a player reader or fabricate a write.
            snapshot = cleanup.enter_context(db())
            snapshot.execute("PRAGMA busy_timeout=80")
            snapshot.execute("BEGIN")
            snapshot.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
            # Disregard notifications that predate the snapshot. Always
            # re-arm the maintenance loop if no later commit arrives.
            dirty.clear()
            seen = writer.last_commit
            until = writer.deferred_at + ROOM_CHECKPOINT_DELAY - ROOM_CHECKPOINT_POLL
            if not dirty.wait(max(0,min(overlap,until-time.monotonic()))) or writer.last_commit == seen:
                dirty.set()
                return
        if writer:
            writer.deferred_at = None
        conn = cleanup.enter_context(db())
        busy, total, done = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        if writer and not busy and total == done:
            writer.last_checkpoint = time.monotonic()
        if dirty is not None and (busy or total - done >= ROOM_CHECKPOINT_PAGES):
            dirty.set()


def take_slow_events(writer):
    """Drain bounded numeric summaries on the event loop, before any await."""
    events = []
    if writer.slow_setup:
        stages = {stage:{"count":count,"max_ms":longest}
                  for stage,(count,longest) in writer.slow_setup.items()}
        writer.slow_setup.clear()
        events.append({"event":"room_setup_slow","stages":stages})
    if writer.slow_commits:
        samples = [writer.slow_commits.popleft() for _ in range(len(writer.slow_commits))]
        longest = max(samples, key=lambda sample: sample["commit_ms"])
        events.append({"event":"room_commit_slow","count":len(samples),**longest})
    if writer.slow_navigation:
        count, longest = writer.slow_navigation
        writer.slow_navigation = None
        events.append({"count":count,**longest})
    return events


def write_slow_events(events):
    # Docker's log pipe may itself stall when disks are saturated.
    for event in events:
        logger.warning("%s", json.dumps(event, separators=(",",":")))


async def room_checkpoint_loop():
    global room_wal_dirty, progress_writer
    # Older SQLite builds retain their default checkpoint policy. The NAS image
    # supports NOOP counters and includes the concurrent WAL-reset fix.
    if sqlite3.sqlite_version_info < (3, 51, 3):
        return
    dirty = room_wal_dirty = threading.Event()
    writer = progress_writer = ProgressWriter(DATA / "platform.db")
    try:
        while True:
            await asyncio.sleep(ROOM_CHECKPOINT_POLL)
            if events := take_slow_events(writer):
                await run_in_threadpool(write_slow_events, events)
            if dirty.is_set():
                dirty.clear()
                try:
                    await run_in_threadpool(checkpoint_room_wal)
                except (sqlite3.Error, RoomStorageBusy) as exc:
                    dirty.set()
                    if not isinstance(exc, RoomStorageBusy) and not is_sqlite_busy(exc):
                        logger.exception("Background room WAL checkpoint failed")
    finally:
        room_wal_dirty = None
        progress_writer = None
        await run_in_threadpool(writer.close)
        if events := take_slow_events(writer):
            await run_in_threadpool(write_slow_events, events)


@contextmanager
def room_write(*, normal, busy_ms=None, trace=None, key="", kind=None):
    temporary = bool(TEMP_KEY.fullmatch(key))
    # A finishing group uses the default FULL synchronous setting on its
    # own connection. Only its checkpoint scheduling is shared: avoid a
    # foreground checkpoint at 1000 frames while other rooms are turning.
    managed = normal or (kind == "finish" and progress_writer is not None)
    checkpoint = room_wal_dirty if managed and not temporary else None
    writer = progress_writer if normal and checkpoint is not None else None
    with ExitStack() as cleanup:
        with before_write():
            conn = cleanup.enter_context(writer.lease(busy_ms) if writer else room_connection(key))
        try:
            if busy_ms is not None and not writer:
                conn.execute(f"PRAGMA busy_timeout={int(busy_ms)}")
            if normal and not temporary and not writer:
                conn.execute("PRAGMA synchronous=NORMAL")
            if checkpoint is not None and not writer:
                # A background PASSIVE checkpoint normally handles these writes. Keep
                # SQLite's automatic checkpoint as a fallback during sustained load.
                conn.execute(f"PRAGMA wal_autocheckpoint={ROOM_CHECKPOINT_BURST}")
            if trace is not None:
                trace["begin"] = time.monotonic()
            conn.execute("BEGIN" if temporary else "BEGIN IMMEDIATE")
            if trace is not None:
                trace["locked"] = time.monotonic()
            before = conn.total_changes if writer else 0
            yield conn
            started = time.monotonic()
            if trace is not None:
                trace["commit"] = started
            conn.commit()
            finished = time.monotonic()
            if checkpoint is not None and (not writer or conn.total_changes != before):
                if writer:
                    writer.last_commit = finished
                    if finished - started >= FIRST_NAVIGATION_SLOW_SECONDS:
                        checkpoint_at = writer.last_checkpoint
                        age = (round((started-checkpoint_at)*1000,1)
                               if checkpoint_at is not None and checkpoint_at <= started else None)
                        writer.slow_commits.append({
                            "commit_ms":round((finished-started)*1000,1),
                            "since_checkpoint_ms":age,
                            "kind":kind or ("progress" if busy_ms is None else
                                            "pair" if busy_ms == PAIR_BUSY_MS else "create"),
                        })
                checkpoint.set()
            if trace is not None:
                trace["committed"] = finished
        except sqlite3.OperationalError as exc:
            if temporary and getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
                raise HTTPException(503, "临时放映空间已满，请稍后重试") from exc
            if not is_sqlite_busy(exc):
                raise
            # A failed COMMIT can leave the transaction active. A rollback failure
            # propagates without a retry marker; an error after commit does too.
            conn.rollback()
            raise RoomStorageBusy() from exc


def progress_change(key, action, *, busy_ms=None, trace=None):
    writer = progress_writer
    if writer and room_wal_dirty is not None and not TEMP_KEY.fullmatch(key):
        return writer.submit(action, busy_ms, trace)
    with room_write(normal=True, busy_ms=busy_ms, trace=trace, key=key) as conn:
        return action(conn)


def room_deck_owner(conn, deck_id, credential):
    row = conn.execute("""SELECT u.id AS owner, d.status FROM web_sessions s
        JOIN users u ON u.id=s.user_id LEFT JOIN decks d ON d.id=? AND d.owner_id=u.id
        WHERE s.token=? AND s.expires>? AND u.verified=1 AND u.disabled=0""",
        (deck_id, credential, int(time.time()))).fetchone()
    if row is None:
        raise HTTPException(401, "请先登录")
    if row["status"] is None:
        raise HTTPException(404, "文件不存在")
    if row["status"] != "ready":
        raise HTTPException(409, "请等待文件处理完成")
    return row["owner"]


def prepare_room(deck_id, credential):
    with before_write(), room_read() as conn:
        room_deck_owner(conn, deck_id, credential)
    slides = manifest({"deck_id":deck_id})["slides"]
    first_page = next((i for i, slide in enumerate(slides) if not slide.get("hidden")), None)
    if first_page is None:
        raise HTTPException(409, "这份课件没有可放映的页面，请保留至少一张可见的幻灯片")
    state = initial()
    state["page"] = first_page
    return json.dumps(state)


def create_room_records(records, busy_ms):
    def insert(conn, room, deck_id, credential, state):
        owner = room_deck_owner(conn, deck_id, credential)
        conn.execute("INSERT INTO rooms(id,deck_id,owner_id,created,state) VALUES(?,?,?,?,?)",
                     (room, deck_id, owner, int(time.time()), state))
        return {"room_id":room, "display_url":"/show/"+room}
    actions = [lambda conn, record=record: insert(conn, *record) for record in records]
    with room_write(normal=True, busy_ms=busy_ms) as conn:
        results = apply_room_actions(conn, actions)
    for result in results:
        if not isinstance(result, Exception):
            pairing_activity(result["room_id"])
            break
    return results


def create_room_record(room, deck_id, credential, state, busy_ms):
    """The offline host allocates one room synchronously at startup."""
    return create_room_records([(room, deck_id, credential, state)], busy_ms)[0]


class CreationQueue:
    """One FIFO per event loop. Only the head of the queue borrows a worker."""
    def __init__(self):
        self.pending = deque()
        self.runner = None

    async def submit(self, record):
        loop = asyncio.get_running_loop()
        result = loop.create_future()
        job = (loop.time() + CREATE_WAIT_SECONDS, record, result)
        self.pending.append(job)
        if self.runner is None:
            self.runner = asyncio.create_task(self.drain())
        try:
            # A queued request can expire, but a write in progress must have a
            # definite commit outcome before the caller can be told to retry.
            await asyncio.wait([result], timeout=CREATE_WAIT_SECONDS)
            if not result.done() and job in self.pending:
                raise RoomStorageBusy()
            outcome = await result
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        finally:
            result.cancel()

    async def drain(self):
        loop = asyncio.get_running_loop()
        active = []
        try:
            while self.pending:
                now = loop.time()
                active = []
                while self.pending and len(active) < ROOM_COMMIT_LIMIT:
                    job = self.pending.popleft()
                    deadline, _, result = job
                    if result.done():
                        continue
                    if deadline <= now:
                        result.set_result(RoomStorageBusy())
                    else:
                        active.append(job)
                if not active:
                    continue
                budget = min(CREATE_BUSY_MS, max(1, int((active[0][0] - now) * 1000)))
                try:
                    outcomes = await run_in_threadpool(create_room_records, [j[1] for j in active], budget)
                except RoomStorageBusy:
                    # Only a rolled-back transaction may re-enter the queue.
                    self.pending.extendleft(reversed(active))
                    await asyncio.sleep(min(.05, max(0, active[0][0] - loop.time())))
                    continue
                except Exception as exc:
                    outcomes = [exc] * len(active)
                for (_, _, result), outcome in zip(active, outcomes):
                    if not result.done():
                        result.set_result(outcome)
        finally:
            self.runner = None
            for _, _, result in (*active, *self.pending):
                result.cancel()
            self.pending.clear()


async def room_fields(req: Request, *, limit=4096):
    raw = bytearray()
    async for block in req.stream():
        if len(raw) + len(block) > limit:
            raise HTTPException(413, "请求过大")
        raw.extend(block)
    try:
        payload = json.loads(raw)
        if isinstance(payload, dict):
            return payload
    except (ValueError, RecursionError):
        pass
    raise HTTPException(422, "请求格式无效")


@router.post("/api/rooms")
async def create_room(req: Request):
    payload = await room_fields(req)
    deck_id = str(payload.get("deck_id",""))
    token = req.cookies.get(COOKIE, "")
    if not token or len(token) > 140:
        raise HTTPException(401, "请先登录")
    credential = digest(token)
    state = await run_in_threadpool(prepare_room, deck_id, credential)
    room = secrets.token_urlsafe(16)
    queue = creation_gates.setdefault(asyncio.get_running_loop(), CreationQueue())
    return await queue.submit((room, deck_id, credential, state))


def player_config(row, role):
    room = row["id"]
    if EXTERNAL_KEY.fullmatch(room):
        from bridge import live
        source=live.configuration(row,role)
    else:
        source = ({"publication_id":row["publication_id"]} if PUBLIC_KEY.fullmatch(room) else {"deck_id":row["deck_id"]})
    # Carry only the active targets with the private controller's first
    # manifest. No second HTTP round trip on the pairing/first-turn path.
    if role == "remote" and "pace" in row.keys() and row["pace"] not in (None, "[]"):
        source["pace"] = json.loads(row["pace"])
    return {"room_id":room, **source, "title":row["title"], "manifest":playback_manifest(row),
            "role":role, "asset_base":"/assets/"+room+"/"}


def get_room(room: str, req: Request):
    row = room_row(room, with_state=True, with_plan=bool(req.cookies.get("ppt_remote_"+room)))
    return {**player_config(row, authority(req,row)), "server_ms":rehearsal.now_ms(),
            "state":json.loads(row["state"]), "capability":capabilities.get(room), **presence(room)}


@router.get("/api/rooms/{room}")
def room_details(room: str, req: Request):
    # Both the manifest and the snapshot are already JSON data. Serialize
    # here in the worker, instead of recursively walking them on the ASGI loop.
    return JSONResponse(get_room(room, req))


@router.get("/assets/{room}/{name:path}")
def asset(room: str, name: str, req: Request):
    row = room_row(room)
    authority(req,row)
    _, allowed = manifest_data(row)
    if name not in allowed:
        raise HTTPException(404)
    root = render_dir(row).resolve()
    target = (root/name).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise HTTPException(404)
    return FileResponse(target, headers={"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"})


@router.post("/api/rooms/{room}/invite")
def invite(room: str, req: Request):
    with before_write():
        row = room_row(room)
        if authority(req,row) != "display" or row["ended"]:
            raise HTTPException(403)
    key = (room[:4] if TEMP_KEY.fullmatch(room) else "") + secrets.token_urlsafe(24)
    credential = digest(req.cookies.get(COOKIE, ""))
    def issue(c):
        if TEMP_KEY.fullmatch(room):
            if not c.execute("SELECT 1 FROM live WHERE id=?", (room,)).fetchone():
                raise HTTPException(404)
        else:
            authorized_room(c, room, "display", credential)
        c.execute("DELETE FROM invites WHERE room=? OR expires<=?",(room,int(time.time())))
        c.execute("INSERT INTO invites(hash,room,expires) VALUES(?,?,?)",(digest(key),room,int(time.time())+180))
    progress_change(room, issue, busy_ms=PAIR_BUSY_MS)
    pairing_activity(room)
    return {"url":BASE+"/join/"+key,"expires_in":180}


def pending(c, key):
    source = ("live r ON i.room=r.id" if TEMP_KEY.fullmatch(key) else
              "rooms r ON i.room=r.id JOIN users u ON r.owner_id=u.id AND u.disabled=0")
    row = c.execute(f"""SELECT i.*,r.ended,r.remote AS previous_remote FROM invites i
        JOIN {source} WHERE hash=? AND expires>? AND attempts<6 AND r.ended IS NULL""",
        (digest(key),int(time.time()))).fetchone()
    if not row:
        raise HTTPException(410,"配对邀请已失效，请重新打开二维码")
    return row


async def pairing_change(key, action):
    writer = progress_writer
    if writer and not TEMP_KEY.fullmatch(key):
        return await writer.submit_async(action, busy_ms=PAIR_BUSY_MS)
    return await run_in_threadpool(progress_change, key, action, busy_ms=PAIR_BUSY_MS)


async def begin_pairing(key):
    def show_pin(c):
        row = pending(c,key)
        code = row["pin"] or f"{secrets.randbelow(1_000_000):06d}"
        if not row["pin"]:
            c.execute("UPDATE invites SET pin=? WHERE hash=?", (code,row["hash"]))
        return row["room"], code
    result = await pairing_change(key, show_pin)
    pairing_activity(key)
    return result


class PairWait:
    """Hide the TLS and WebSocket handshake behind manual PIN entry."""
    def __init__(self, key):
        self.invite = digest(key)
        self.tab = secrets.token_urlsafe(18)
        self.claimed = False
        loop = asyncio.get_running_loop()
        self.grant = loop.create_future()
        self.deadline = loop.time() + PAIR_WAIT_SECONDS

    def usable(self):
        loop = asyncio.get_running_loop()
        return (self.grant.get_loop() is loop and not self.grant.done()
                and loop.time() < self.deadline)


def wait_id(request):
    cookie = request.cookies.get(PAIR_WAIT_COOKIE, "")
    return digest(cookie) if len(cookie) == 43 else None


def release_wait(ident):
    slot = pair_waits.pop(ident, None)
    if slot:
        slot.expiry.cancel()
        if not slot.grant.done():
            slot.grant.set_result(None)


def prepare_pair(key, req):
    previous = wait_id(req)
    if previous in pair_waits and pair_waits[previous].usable():
        release_wait(previous)
    if len(pair_waits) >= PAIR_WAIT_LIMIT:
        return {}
    cookie = secrets.token_urlsafe(32)
    ident = digest(cookie)
    slot = pair_waits[ident] = PairWait(key)
    slot.expiry = asyncio.get_running_loop().call_at(slot.deadline, release_wait, ident)
    response = JSONResponse({"warm":slot.tab})
    response.set_cookie(PAIR_WAIT_COOKIE, cookie, httponly=True, secure=BASE.startswith("https://"),
                        samesite="strict", path="/", max_age=PAIR_WAIT_SECONDS)
    return response


def grant_pair(key, req, proof, room, token):
    # A second tab or a copied invitation must not claim another device's
    # waiting socket. Require both the browser-only cookie and this tab's proof.
    ident = wait_id(req)
    slot = pair_waits.get(ident)
    if (not slot or not slot.usable() or not isinstance(proof, str) or not SID.fullmatch(proof)
            or not hmac.compare_digest(slot.invite, digest(key)) or not hmac.compare_digest(slot.tab, proof)):
        return False
    if slot.claimed:
        slot.grant.set_result((room, digest(token)))
    release_wait(ident)
    return slot.claimed


@router.post("/api/join/{key}/begin")
async def begin(key: str, req: Request):
    room, code = await begin_pairing(key)
    await broadcast(room, {"type":"pair","code":code}, {"display","presenter"})
    if progress_writer is not None and req.query_params.get("warm") == "1":
        return prepare_pair(key, req)
    return {}


async def verify_pairing(key, code):
    def check(c):
        row = pending(c,key)
        valid = bool(re.fullmatch(r"[0-9]{6}",code) and row["pin"] and hmac.compare_digest(code,row["pin"]))
        if valid:
            token = secrets.token_urlsafe(32)
            c.execute("UPDATE rooms SET remote=? WHERE id=?",(digest(token),row["room"]))
            c.execute("DELETE FROM invites WHERE hash=?", (row["hash"],))
            return row["room"], token, row["previous_remote"]
        c.execute("UPDATE invites SET attempts=attempts+1 WHERE hash=?", (row["hash"],))
        return None
    # A wrong guess is still a committed attempt, even in a mixed batch.
    result = await pairing_change(key, check)
    if result is None:
        raise HTTPException(403, "配对码不正确或已失效")
    pairing_activity(key, verified=True)
    return result


@router.post("/api/join/{key}/verify")
async def verify(key: str, req: Request):
    payload = await room_fields(req)
    code = str(payload.get("code",""))
    room, token, previous = await verify_pairing(key, code)
    await drop_replaced_remote(room, previous)
    await broadcast(room,{"type":"paired"},{"display","presenter"})
    # A fresh remote can get configuration on its first authorized state.
    # The portable host customizes its own HTTP configuration and opts out.
    result = {"url":"/remote/"+room, "socket_config":progress_writer is not None}
    if grant_pair(key, req, payload.get("warm"), room, token):
        result["warm"] = True
    response = JSONResponse(result)
    if result.get("warm"):
        response.delete_cookie(PAIR_WAIT_COOKIE, path="/", secure=BASE.startswith("https://"),
                               httponly=True, samesite="strict")
    response.set_cookie("ppt_remote_"+room,token,httponly=True,secure=BASE.startswith("https://"),samesite="strict",path="/",max_age=86400)
    return response


def revoke_remote(room, req):
    if authority(req,room_row(room)) != "display":
        raise HTTPException(403)
    with room_write(normal=True, key=room) as c:
        row = c.execute("SELECT remote FROM rooms WHERE id=?", (room,)).fetchone()
        c.execute("UPDATE rooms SET remote=NULL WHERE id=?",(room,))
        c.execute("DELETE FROM invites WHERE room=?",(room,))
    return row["remote"] if row else None


@router.post("/api/rooms/{room}/disconnect")
async def disconnect(room: str, req: Request):
    previous = await run_in_threadpool(revoke_remote, room, req)
    await drop_replaced_remote(room, previous)
    await broadcast(room,{"type":"info",**presence(room)})
    return {}


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("页码或步骤无效")
    return value


def number(value, low, high):
    if type(value) not in (int,float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError("画面坐标超出范围")
    return round(value,6)


def laser_event(msg, pages):
    event = {"type":"laser", "page":integer(msg.get("page"), 0, pages-1)}
    if "points" not in msg:  # Existing open players only send the tip.
        return {**event, "x":number(msg.get("x"), 0, 1), "y":number(msg.get("y"), 0, 1)}
    points = msg["points"]
    packet = msg.get("packet")
    if not isinstance(packet, str) or not SID.fullmatch(packet):
        raise ValueError("激光笔轨迹编号无效")
    if not isinstance(points, list) or not 1 <= len(points) <= 16:
        raise ValueError("激光笔轨迹长度无效")
    normalized = []
    for point in points:
        if not isinstance(point, list) or len(point) != 2:
            raise ValueError("激光笔坐标无效")
        normalized.append([number(point[0], 0, 1), number(point[1], 0, 1)])
    if "gesture" in msg:
        gesture = msg["gesture"]
        released = msg.get("released", False)
        if not isinstance(gesture, str) or not SID.fullmatch(gesture) or not isinstance(released, bool):
            raise ValueError("激光笔手势无效")
        event.update(gesture=gesture, released=released)
    x, y = normalized[-1]
    return {**event, "x":x, "y":y, "points":normalized, "packet":packet}


def stroke(value):
    if not isinstance(value,dict) or not SID.fullmatch(str(value.get("id",""))) or not COLOR.fullmatch(str(value.get("color",""))):
        raise ValueError("画笔参数无效")
    pts = value.get("points")
    if not isinstance(pts,list) or not 1 <= len(pts) <= 8192:
        raise ValueError("笔迹太长")
    xy = []
    for p in pts:
        if not isinstance(p,list) or len(p)!=2:
            raise ValueError("笔迹坐标无效")
        xy.append([number(p[0],0,1),number(p[1],0,1)])
    return dict(id=value["id"],color=value["color"],width=number(value.get("width"),.0001,.1),points=xy)


def patch(state, update, pages):
    if not isinstance(update,dict):
        raise ValueError("画面更新无效")
    for k,v in update.items():
        if k=="page":
            state[k]=integer(v,0,pages-1)
        elif k=="step":
            state[k]=integer(v,0,10000)
        elif k=="zoom":
            state[k]=number(v,1,16)
        elif k in ("cx","cy"):
            state[k]=number(v,0,1)
        elif k=="media":
            if not isinstance(v,dict) or len(json.dumps(v))>1500 or any(isinstance(i,(dict,list)) for i in v.values()):
                raise ValueError("媒体进度无效")
            state[k]=v
        else:
            raise ValueError("未知的画面属性")


def clean_ink(data, pages):
    if not isinstance(data,dict) or len(data)>pages:
        raise ValueError("批注无效")
    out = {}
    count = 0
    for page, lines in data.items():
        if not str(page).isdigit() or int(page)>=pages or not isinstance(lines,list):
            raise ValueError("批注页无效")
        result=[stroke(s) for s in lines]
        count+=sum(len(s["points"]) for s in result)
        if count>MAX_POINTS:
            raise ValueError("本场笔迹已达容量上限")
        if result:
            out[str(int(page))]=result
    return out


def erasure_points(group):
    return sum(len(line["points"]) for _,line in group["removed"])


def clean_erasures(history, pages):
    """Validate the offline display's optional eraser undo history."""
    if not isinstance(history,list) or len(history)>ERASE_UNDO_LIMIT:
        raise ValueError("橡皮撤销记录无效")
    groups = []
    total = 0
    for group in history:
        if not isinstance(group,dict):
            raise ValueError("橡皮撤销记录无效")
        page = integer(group.get("page"),0,pages-1)
        after = integer(group.get("after"),0,MAX_POINTS)
        items = group.get("removed")
        if not isinstance(items,list) or not items or len(items)+after>MAX_POINTS:
            raise ValueError("橡皮撤销记录无效")
        removed = []
        previous = -1
        for item in items:
            if not isinstance(item,list) or len(item)!=2:
                raise ValueError("橡皮撤销记录无效")
            previous = integer(item[0],previous+1,after+len(items)-1)
            line = stroke(item[1])
            total += len(line["points"])
            if total>MAX_POINTS:
                raise ValueError("橡皮撤销记录过长")
            removed.append([previous,line])
        groups.append({"page":page,"after":after,"removed":removed})
    return groups


def erase_strokes(state, page, lines, ids):
    if not isinstance(ids,list) or not 1<=len(ids)<=MAX_POINTS or any(
            not isinstance(ident,str) or not SID.fullmatch(ident) for ident in ids):
        raise ValueError("要擦除的笔迹无效")
    targets = set(ids)
    removed = [[i,line] for i,line in enumerate(lines) if line["id"] in targets]
    if not removed:
        return
    lines[:] = [line for line in lines if line["id"] not in targets]
    history = state.setdefault("erasures",[])
    history.append({"page":page,"after":len(lines),"removed":removed})
    points = sum(map(erasure_points,history))
    while len(history)>ERASE_UNDO_LIMIT or points>MAX_POINTS:
        points -= erasure_points(history.pop(0))


def undo_ink(state, page, lines):
    history = state.get("erasures",[])
    index = next((i for i in range(len(history)-1,-1,-1) if history[i]["page"]==page),None)
    if index is None or history[index]["after"]!=len(lines):
        if lines:
            lines.pop()
        return
    group = history.pop(index)
    if erasure_points(group)+sum(len(line["points"]) for strokes in state["ink"].values() for line in strokes)>MAX_POINTS:
        raise ValueError("本场笔迹已达容量上限")
    removed = dict(group["removed"])
    current = iter(lines)
    # A linear merge preserves the original layering, even for overlapping strokes.
    lines[:] = [removed[i] if i in removed else next(current) for i in range(len(lines)+len(removed))]


def apply_message(state,msg,pages,role):
    kind=msg["type"]
    if state["ended"]:
        raise ValueError("放映已结束")
    if kind=="set":
        patch(state,msg.get("patch"),pages)
    elif kind in ("ink","erase","undo","clear"):
        key=str(integer(msg.get("page"),0,pages-1))
        lines=state["ink"].setdefault(key,[])
        if kind=="ink":
            line=stroke(msg.get("stroke"))
            if not any(x["id"]==line["id"] for x in lines):
                if len(line["points"])+sum(len(s["points"]) for ss in state["ink"].values() for s in ss)>MAX_POINTS:
                    raise ValueError("本场笔迹已达容量上限")
                lines.append(line)
        elif kind=="erase":
            erase_strokes(state,msg["page"],lines,msg.get("ids"))
        elif kind=="undo":
            undo_ink(state,msg["page"],lines)
        elif kind=="clear":
            lines.clear()
            if state.get("erasures"):
                state["erasures"] = [group for group in state["erasures"] if group["page"]!=msg["page"]]
    elif kind=="restore" and role=="display":
        restored=msg.get("state")
        if not isinstance(restored,dict):
            raise ValueError("恢复数据无效")
        patch(state,{k:restored[k] for k in ("page","step","zoom","cx","cy","media") if k in restored},pages)
        state["ink"]=clean_ink(restored.get("ink",{}),pages)
        state["erasures"]=clean_erasures(restored.get("erasures",[]),pages)
        if restored.get("ended") is True:
            state["ended"]=True
            if restored.get("discarded") is True:
                state["discarded"]=True
    elif kind=="timer":
        # The independent timing version allows a simultaneous first click
        # on the phone to keep using the display's navigation revision.
        return
    elif kind=="end" and role!="remote":
        if type(msg.get("save", True)) is not bool:
            raise ValueError("请选择是否保存本场记录")
        state["ended"]=True
        if msg.get("save") is False:
            state["discarded"]=True
    else:
        raise ValueError("该设备无权执行此操作")
    if state["ended"] or not state.get("erasures"):
        state.pop("erasures",None)
    state["rev"]+=1


def authorized_room(conn, room, role, credential, *, with_state=False):
    columns = "r.state,r.created" if with_state else "r.id"
    if TEMP_KEY.fullmatch(room):
        field = "remote" if role == "remote" else "display"
        available = " AND NOT r.finishing" if with_state and EXTERNAL_KEY.fullmatch(room) else ""
        row = conn.execute(f"SELECT {columns} FROM live r WHERE r.id=? AND r.{field}=?{available}",
                           (room, credential)).fetchone()
        if not row:
            raise HTTPException(403, "本场放映已失效")
        if field == "display":
            conn.execute("UPDATE rooms SET seen=unixepoch() WHERE id=? AND seen<unixepoch()-30", (room,))
        return row
    if role == "remote":
        condition = "r.remote=?"
        params = (room, credential)
    else:
        condition = """u.verified=1 AND EXISTS (
            SELECT 1 FROM web_sessions s WHERE s.token=? AND s.user_id=r.owner_id AND s.expires>?)"""
        params = (room, credential, int(time.time()))
    row = conn.execute(f"""SELECT {columns} FROM rooms r
        JOIN decks d ON d.id=r.deck_id JOIN users u ON u.id=r.owner_id
        WHERE r.id=? AND r.ended IS NULL AND d.status='ready' AND u.disabled=0 AND {condition}""", params).fetchone()
    if row is None:
        raise HTTPException(403, "请在播放端重新配对")
    return row


def room_action(room,msg,pages,role,credential,save_record=None):
    op=msg.get("id","")
    if not isinstance(op,str) or not SID.fullmatch(op):
        raise ValueError("缺少操作标识")
    def apply(c):
        # Verify a socket's current credential under the same write lock as its state change.
        current = (authorized_room(c, room, role, credential, with_state=True) if credential is not None else
                   c.execute("SELECT state,created FROM rooms WHERE id=?", (room,)).fetchone())
        if not current:
            raise ValueError("放映不存在")
        state=json.loads(current["state"])
        msg.pop("_timing_conflict",None)
        msg.pop("_replayed",None)
        if c.execute("SELECT 1 FROM room_ops WHERE room=? AND op=?",(room,op)).fetchone():
            msg["_replayed"]=True
            if state.get("restored_op")==op and state.get("restored_timing_conflict"):
                msg["_timing_conflict"]=True
            return state
        if msg["type"]=="set" and msg.get("base_rev") is not None and msg["base_rev"]!=state["rev"]:
            raise ValueError("进度已更新，请重试")
        if (EXTERNAL_KEY.fullmatch(room) and msg["type"]=="restore"
            and isinstance(msg.get("state"),dict) and msg["state"].get("ended")):
            raise ValueError("外部放映请联网后再结束")
        previous_page=state["page"]
        apply_message(state,msg,pages,role)
        if state.get("discarded") or (state["ended"] and PUBLIC_KEY.fullmatch(room)):
            # Deleting the room also revokes its remote credential, invitations and operation log.
            c.execute("DELETE FROM rooms WHERE id=?", (room,))
            return {**initial(), "page":state["page"], "rev":state["rev"], "ended":True, "discarded":True}
        rehearsal.update(state,msg,previous_page,pages,current["created"]*1000,rehearsal.now_ms())
        if state["ended"] and EXTERNAL_KEY.fullmatch(room):
            from bridge import live
            return live.prepare_finish(c,room,msg,state)
        if msg["type"]=="restore":
            state["restored_op"]=op
            state["restored_timing_conflict"]=bool(msg.get("_timing_conflict"))
        c.execute("INSERT INTO room_ops VALUES(?,?)",(room,op))
        if TEMP_KEY.fullmatch(room) and state["rev"] % 256 == 0:
            c.execute("""DELETE FROM room_ops WHERE room=? AND rowid IN
                (SELECT rowid FROM room_ops WHERE room=? ORDER BY rowid DESC LIMIT -1 OFFSET 2048)""", (room,room))
        c.execute("UPDATE rooms SET state=? WHERE id=?",(json.dumps(state,separators=(",",":")),room))
        if state["ended"]:
            ended = int(time.time())
            c.execute("UPDATE rooms SET ended=?,remote=NULL WHERE id=?",(ended,room))
            c.execute("DELETE FROM invites WHERE room=?",(room,))
            c.execute("DELETE FROM room_ops WHERE room=?",(room,))
            if save_record:
                save_record(room, current["created"], ended, state)
        return state

    return apply


def mutation(room,msg,pages,role,credential=None,trace=None,*,save_record=None):
    if trace is not None:
        trace["worker"] = time.monotonic()
    apply = room_action(room,msg,pages,role,credential,save_record)
    if msg["type"] in ("set","timer"):
        return progress_change(room, apply, trace=trace)
    # Ink, recovery and the finished report use the fully synchronous default.
    with room_write(normal=False, trace=trace, key=room) as c:
        result=apply(c)
    if msg["type"]=="end" and EXTERNAL_KEY.fullmatch(room):
        from bridge import live
        if isinstance(result,live.SaveRequest):
            return live.finish(result)
    return result


async def dispatch_mutation(mutate, room, msg, pages, role, credential, trace=None):
    writer = progress_writer
    if (writer and mutate is mutation and msg["type"] in ("set","timer","end")
            and not TEMP_KEY.fullmatch(room)):
        return await writer.submit_async(room_action(room,msg,pages,role,credential),trace=trace,
                                         finish=msg["type"]=="end")
    return await run_in_threadpool(mutate,room,msg,pages,role,credential,trace)


async def send_update(room, state, msg):
    event = {"type":"state", "ack":msg["id"], "capability":capabilities.get(room),
             "server_ms":rehearsal.now_ms(), **presence(room)}
    if msg.get("_timing_conflict"):
        event["timing_conflict"] = True
    kind = msg["type"]
    if kind in {"restore", "end"} or msg.get("_replayed"):
        await broadcast(room, {**event, "state":state})
        return

    navigation = {key:value for key,value in state.items() if key not in ("ink","erasures")}
    update = {**event, "state":navigation, "ink_scope":"unchanged"}
    if kind == "set" and ("page" in msg.get("patch",{}) or "step" in msg.get("patch",{})):
        if msg.get("_view_receipt"):
            update["view_receipt"] = True
        # A delayed TCP stream must not hold the next verified page hostage.
        # Both routes carry exactly the same committed revision. Skip large
        # states and busy links instead of adding to any network queue.
        encoded = None
        for peer in clients.get(room, {}):
            link = getattr(peer.state, "navigation", None)
            if link and link.extra and not link.sending:
                if encoded is None:
                    encoded = json.dumps(update, separators=(",",":"), ensure_ascii=False)
                    if len(encoded.encode()) > 4096:
                        break
                link.mirror(encoded)
    edit = None
    if kind in {"ink","erase","undo","clear"}:
        page = msg["page"]
        lines = state["ink"].get(str(page),[])
        update.update(ink_scope="page", ink_page={"page":page, "strokes":lines})
        edit = {"type":kind,"page":page}
        if kind in {"erase","undo","clear"}:
            # Compact clients already have the pre-edit strokes. Reconstruct undo
            # history without retransmitting erased geometry on every transition.
            update["ink_edit"] = edit
            if kind=="erase":
                edit["ids"] = msg["ids"]
        else:
            # Send the normalized server copy, never the raw client payload.
            edit["stroke"] = next(s for s in reversed(lines) if s["id"] == msg["stroke"]["id"])
    # The existing full and page formats are still used by older tabs. The new
    # format applies exactly one edit to the acknowledged revision on the client.
    sends = [broadcast(room, {**event, "state":state}, compact=False)]
    if edit:
        sends.append(broadcast(room, {**event,"state":navigation,"ink_scope":"edit",
                                      "ink_edit":edit,"ink_count":len(lines)}, compact=True, edits=True))
    sends.append(broadcast(room, update, compact=True, edits=False if edit else None))
    await asyncio.gather(*sends)


def open_socket(ws, room):
    requested = ws.query_params.get("role")
    bootstrap = progress_writer is not None and ws.query_params.get("bootstrap") == "1"
    row = room_row(room, with_plan=bootstrap)
    role = authority(ws, row, requested == "remote")
    if row["ended"]:
        raise HTTPException(410)
    if role == "display" and requested in ("presenter", "present"):
        role = "presenter"
    cookie = ("ppt_remote_" + room if role == "remote" else
              display_cookie(room) if TEMP_KEY.fullmatch(room) else COOKIE)
    config = None
    if role == "remote" and bootstrap:
        config = player_config(row, role)
        pages = len(config["manifest"]["slides"])
    else:
        pages = row["pages"] if "publication_id" in row.keys() else len(manifest(row)["slides"])
    return role, pages, digest(ws.cookies.get(cookie, "")), config


def socket_snapshot(room, role, credential):
    with room_read(room) as c:
        return json.loads(authorized_room(c, room, role, credential, with_state=True)["state"])


def recheck_socket(room, role, credential):
    with room_read(room) as c:
        authorized_room(c, room, role, credential)


class NavigationLink:
    """One optional, bounded second path owned by a live primary connection.

    It never joins clients or runs mutations. A copied, revision-conditional
    page command must enter the *same* reader and room lock as the original.
    No image, pen, session or pointer streams use this path.
    """
    def __init__(self, ws, role, credential):
        self.ident = secrets.token_hex(12)
        self.credential = credential
        self.extra = self.sending = self.reader = None
        self.recent = deque(maxlen=64)
        if role == "remote":
            self.inbox = asyncio.Queue(maxsize=4)
            self.reader = asyncio.create_task(self.read_main(ws))

    async def read_main(self, ws):
        try:
            while True:
                await self.inbox.put((False, await ws.receive_text()))
        except (WebSocketDisconnect, RuntimeError, OSError, KeyError):
            await self.inbox.put(None)

    async def receive(self):
        item = await self.inbox.get()
        if item is None:
            raise WebSocketDisconnect()
        return item

    def duplicate(self, msg, copy):
        if msg["type"] != "set" or not isinstance(msg.get("id"),str) or not SID.fullmatch(msg["id"]):
            return False
        key = msg["id"]
        if (key, not copy) in self.recent:
            return True
        self.recent.append((key, copy))
        return False

    def mirror(self, encoded):
        async def send(extra):
            try:
                await asyncio.wait_for(extra.send_text(encoded), .5)
            except (WebSocketDisconnect, RuntimeError, OSError, asyncio.TimeoutError):
                pass  # The ordinary state is always sent, independently.
            finally:
                self.sending = None
        self.sending = asyncio.create_task(send(self.extra))

    async def close(self):
        tasks = [task for task in (self.sending,self.reader) if task]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks,return_exceptions=True)
        if self.extra:
            with suppress(WebSocketDisconnect, RuntimeError, OSError, asyncio.TimeoutError):
                await asyncio.wait_for(self.extra.close(), .3)


def valid_navigation_copy(msg):
    if not isinstance(msg,dict) or msg.get("type") != "set" or type(msg.get("base_rev")) is not int:
        return False
    patch = msg.get("patch")
    return (isinstance(msg.get("id"),str) and bool(SID.fullmatch(msg["id"]))
            and set(msg) == {"type","id","base_rev","patch"}
            and isinstance(patch,dict) and ("page" in patch or "step" in patch)
            and patch.keys() <= {"page","step","zoom","cx","cy","media"} and patch.get("media",{}) == {})


@router.websocket("/ws/{room}/navigation")
async def extra_navigation(ws: WebSocket, room: str):
    # The link identifier only selects a primary. Its cookie, role, origin
    # and fresh database authorization are required independently.
    ident = ws.query_params.get("link")
    peers = clients.get(room, {})
    primary = next((peer for peer in peers if getattr(getattr(peer.state,"navigation",None),"ident",None)
                    == ident), None) if ident else None
    if (not request_origin_allowed(ws.headers.get("origin","")) or not primary
            or len(navigation_links) >= NAVIGATION_LINK_LIMIT):
        await ws.close(1008)
        return
    role = peers[primary]
    link = primary.state.navigation
    cookie = ("ppt_remote_" + room if role=="remote" else display_cookie(room) if TEMP_KEY.fullmatch(room) else COOKIE)
    if (link in navigation_links or not hmac.compare_digest(link.credential, digest(ws.cookies.get(cookie,"")))):
        await ws.close(1008)
        return
    navigation_links.add(link)
    try:
        await run_in_threadpool(recheck_socket,room,role,link.credential)
        if primary not in clients.get(room, {}):
            await ws.close(1008)
            return
        await ws.accept()
        link.extra = ws
        while primary in clients.get(room, {}):
            raw = await ws.receive_text()
            if role != "remote" or len(raw)>1024 or not valid_navigation_copy(json.loads(raw)):
                break
            if primary not in clients.get(room, {}):
                break
            link.inbox.put_nowait((True,raw))
    except (HTTPException, WebSocketDisconnect, RuntimeError, OSError, ValueError, KeyError,
            RecursionError, asyncio.QueueFull):
        pass
    finally:
        link.extra = None
        navigation_links.discard(link)
        with suppress(WebSocketDisconnect, RuntimeError, OSError):
            await ws.close(1008)


def suspend_clock(room, at):
    """Stop an abandoned display's clock without invalidating offline recovery."""
    def suspend(conn):
        row = conn.execute("SELECT state FROM rooms WHERE id=? AND ended IS NULL",(room,)).fetchone()
        if not row:
            return None
        state = json.loads(row["state"])
        clock = state.get("timing")
        if not clock or clock.get("since") is None or clock["since"] > at:
            return None
        rehearsal.settle(clock,state["page"],at)
        # This is a provisional pause. An offline display with the same clock
        # version can still restore its own timings. A manual change increments
        # that version in rehearsal.update and retains normal conflict checks.
        clock["suspended"] = True
        conn.execute("UPDATE rooms SET state=? WHERE id=?",(json.dumps(state,separators=(",",":")),room))
        return state
    return progress_change(room, suspend)


async def suspend_if_last_display(room, lock, at):
    async with lock:
        if presence(room)["display_connected"]:
            return
        try:
            state = await run_in_threadpool(suspend_clock,room,at)
        except (RoomStorageBusy, sqlite3.Error):
            logger.warning("Could not pause a disconnected display clock")
            return
        if state and clients.get(room):
            await broadcast(room,{"type":"state","state":state,"server_ms":rehearsal.now_ms(),**presence(room)})


def log_first_navigation(trace):
    elapsed = trace["acked"] - trace["received"]
    if elapsed < FIRST_NAVIGATION_SLOW_SECONDS:
        return
    # All timestamps are local to this process. ACK completion is the ASGI
    # send returning, not a client receipt or a measurement of the network.
    fields = {"event":"remote_first_navigation_slow", "server_receive_to_ack_ms":round(elapsed * 1000, 1)}
    previous = trace["received"]
    for field, boundary in (
        ("dispatch_ms","wait_room"), ("room_lock_ms","acquired"), ("submit_ms","submitted"),
        ("thread_queue_ms","worker"), ("db_setup_ms","begin"),
        ("sqlite_begin_ms","locked"), ("transaction_ms","commit"),
        ("commit_ms","committed"), ("worker_return_ms","resumed"),
        ("broadcast_ms","broadcasted"), ("ack_send_ms","acked"),
    ):
        fields[field] = round((trace[boundary] - previous) * 1000, 1)
        previous = trace[boundary]
    writer = progress_writer
    if not writer:
        write_slow_events([fields])
        return
    count, longest = writer.slow_navigation or (0, fields)
    if fields["server_receive_to_ack_ms"] > longest["server_receive_to_ack_ms"]:
        longest = fields
    writer.slow_navigation = (count + 1, longest)


@router.websocket("/ws/{room}")
async def socket(ws: WebSocket,room: str):
    if not request_origin_allowed(ws.headers.get("origin","")):
        await ws.close(1008)
        return
    await serve_room_socket(ws,room,mutation)


@router.websocket("/ws/join/wait")
async def wait_for_pair(ws: WebSocket):
    """Only a completed HTTP verification may promote this connection."""
    ident = wait_id(ws)
    slot = pair_waits.get(ident)
    if (not request_origin_allowed(ws.headers.get("origin","")) or not slot
            or slot.claimed or not slot.usable()):
        await ws.close(1008)
        return
    slot.claimed = True
    try:
        await ws.accept()
        incoming = asyncio.create_task(ws.receive())
        try:
            done, _ = await asyncio.wait((slot.grant, incoming), return_when=asyncio.FIRST_COMPLETED)
            if incoming in done or not slot.grant.result():
                with suppress(RuntimeError, OSError, WebSocketDisconnect):
                    await ws.close(1008)
                return
            room, credential = slot.grant.result()
        finally:
            incoming.cancel()
            await asyncio.gather(incoming, return_exceptions=True)
    finally:
        release_wait(ident)
    await serve_room_socket(ws, room, mutation, paired=credential)


async def relay_latency(room, ws, role, msg, now):
    """Route ephemeral probes between visible, opted-in peers without touching room state."""
    if not ws.state.latency_enabled:
        return
    peers = clients.get(room, {})
    if msg["type"] == "latency_visibility":
        active = msg.get("active")
        if not isinstance(active, bool) or active == ws.state.latency_visible:
            return
        ws.state.latency_visible = active
        ws.state.probe_id = None
        targets = {s for s,r in peers.items() if (r == "display") != (role == "display")
                   and getattr(s.state, "latency_enabled", False)}
        await broadcast(room, {"type":"latency_change"}, peers=targets)
        return
    ident = msg.get("id")
    if not ws.state.latency_visible or not isinstance(ident, str) or not SID.fullmatch(ident):
        return
    if msg["type"] == "latency_view" and role == "display":
        # Only the sending remote can receive a visual receipt. Ignore stale,
        # unsolicited or duplicate replies, including those from another tab.
        if ws.query_params.get("view") != "1" or type(msg.get("rev")) is not int:
            return
        for requester, kind in peers.items():
            waiting = getattr(requester.state, "view_pending", None)
            if kind != "remote" or not waiting or ident not in waiting:
                continue
            rev, started = waiting[ident]
            if msg["rev"] != rev or now-started > 15:
                continue
            del waiting[ident]
            result = {"type":"latency_view","id":ident,"rev":rev}
            elapsed = msg.get("render_ms")
            if type(elapsed) is int and 0 <= elapsed <= 15000:
                result["render_ms"] = elapsed
            await broadcast(room, result, peers={requester})
            return
    elif msg["type"] == "latency_probe":
        if now - getattr(ws.state, "last_probe_at", -10) < 1:
            return
        ws.state.last_probe_at = now
        candidates = {s:r for s,r in peers.items() if (r == "display") != (role == "display")
                      and getattr(s.state, "latency_visible", False)}
        # Prefer the actual remote to a presenter tab on the projection computer.
        targets = {s for s,r in candidates.items() if r == "remote"} or set(candidates)
        ws.state.probe_id = ident if targets else None
        ws.state.probe_targets = {s.state.latency_id for s in targets}
        if targets:
            await broadcast(room, {"type":"latency_probe","id":ident,"from":ws.state.latency_id}, peers=targets)
        else:
            await ws.send_json({"type":"latency_echo","id":ident,"scope":"server"})
    elif msg["type"] == "latency_echo":
        requester_id = msg.get("to")
        for requester in peers:
            if (getattr(requester.state, "latency_id", None) == requester_id
                    and getattr(requester.state, "probe_id", None) == ident
                    and ws.state.latency_id in requester.state.probe_targets
                    and now - requester.state.last_probe_at < 12):
                requester.state.probe_id = None
                # We only know the server-to-respondent round trip. A presenter
                # tab on the same machine must not count as a remote control.
                if responses is not None and {role, peers[requester]} == {"remote","display"}:
                    responses.add(**{role:now - requester.state.last_probe_at})
                await broadcast(room, {"type":"latency_echo","id":ident,"scope":"peer"}, peers={requester})
                break


def paired_remote(room, credential):
    recheck_socket(room, "remote", credential)
    config = player_config(room_row(room, with_plan=True), "remote")
    return "remote", len(config["manifest"]["slides"]), credential, config


async def serve_room_socket(ws, room, mutate, *, paired=None):
    """The caller validates the deployment's origin before entering this protocol."""
    started_setup = time.monotonic()
    try:
        if paired is None:
            role, pages, credential, config = await run_in_threadpool(open_socket, ws, room)
            await ws.accept()
        else:
            role, pages, credential, config = await run_in_threadpool(paired_remote, room, paired)
    except HTTPException:
        await ws.close(4403 if paired is not None else 1008)
        return
    # A client that draws its own pointer does not need its preview echoed
    # back. Older clients keep receiving every frame, as do all other peers.
    local_pointer = ws if ws.query_params.get("pointer") == "local" else None
    ws.state.latency_enabled = ws.query_params.get("rtt") == "1"
    if ws.state.latency_enabled:
        ws.state.latency_id = secrets.token_hex(8)
        ws.state.latency_visible = True
        if role == "remote" and ws.query_params.get("view") == "1":
            ws.state.view_pending = {}
    lock=room_lock(room)
    # One pointer can draw at a time on a socket. Its preview lives until the
    # ink transaction is broadcast or this sender abandons the stroke.
    active_trail = None
    registered_display = False
    link = None

    def completes_trail(msg):
        return (active_trail is not None and isinstance(msg,dict) and msg.get("type") == "ink"
                and isinstance(msg.get("stroke"),dict) and msg["stroke"].get("id") == active_trail["stroke"]["id"])

    async def cancel_trail():
        nonlocal active_trail
        if active_trail is not None:
            event, active_trail = active_trail, None
            event.pop("released", None)
            await broadcast(room, {**event, "last": True})

    try:
        async with lock:
            snapshot = await run_in_threadpool(socket_snapshot, room, role, credential)
            connected = presence(room)
            if role in ("remote", "display"):
                connected[role + "_connected"] = True
            if ws.state.latency_enabled:
                connected["peer_latency"] = True
                if (mutate is mutation and role in ("display","remote") and
                        ws.query_params.get("assist") == "1" and ws.query_params.get("sync") == "compact"):
                    link = ws.state.navigation = NavigationLink(ws, role, credential)
                    connected["navigation_link"] = link.ident
            if config is not None:
                # socket_snapshot rechecked the current credential under
                # the room lock. Do not expose a document before that check.
                connected["config"] = config
            await ws.send_json({"type":"state","state":snapshot,
                                "server_ms":rehearsal.now_ms(), **connected})
            observe_setup("remote_socket" if role == "remote" else "display_socket", started_setup)
            del config, connected, snapshot
            if role == "remote":
                ws.state.remote_credential = credential
            clients[room][ws] = role
            registered_display = role == "display"
            if room in capabilities:
                await ws.send_json(capabilities[room])
            await broadcast(room,{"type":"info",**presence(room)})
        budget=0
        started=time.monotonic()
        last_auth=time.monotonic()
        legacy_laser = None
        first_navigation = role == "remote"
        while True:
            try:
                copied = False
                if link and link.reader:
                    copied, raw = await asyncio.wait_for(link.receive(), timeout=30)
                else:
                    raw=await asyncio.wait_for(ws.receive_text(),timeout=30)
            except asyncio.TimeoutError:
                await run_in_threadpool(recheck_socket, room, role, credential)
                continue
            now=time.monotonic()
            if now-started>=1:
                budget=0
                started=now
            budget+=1
            if budget>120:
                await ws.close(1008)
                break
            msg={}
            try:
                msg=json.loads(raw)
                if not isinstance(msg,dict) or not isinstance(msg.get("type"),str):
                    raise ValueError("消息格式无效")
                if link and link.reader and link.duplicate(msg, copied):
                    continue
                ephemeral = msg["type"] in {"ping","laser","trail","capability"}
                telemetry = msg["type"] in {"latency_probe","latency_echo","latency_visibility","latency_view"}
                if (ephemeral and now-last_auth >= 3) or (telemetry and now-last_auth >= 30):
                    await run_in_threadpool(recheck_socket, room, role, credential)
                    last_auth=now
                if ws not in clients.get(room, {}):
                    break
                if telemetry:
                    await relay_latency(room, ws, role, msg, now)
                    continue
                if msg["type"]=="ping":
                    await ws.send_json({"type":"pong"})
                    continue
                if msg["type"]=="laser":
                    event = laser_event(msg, pages)
                    if "points" not in event:
                        tip = [event["x"], event["y"]]
                        if legacy_laser and legacy_laser[0] == event["page"] and now-legacy_laser[1] < .25:
                            event["points"] = [legacy_laser[2], tip]
                        legacy_laser = (event["page"], now, tip)
                    await broadcast(room, event, exclude=local_pointer)
                    continue
                if msg["type"]=="capability" and role=="display":
                    fact={"type":"capability","page":integer(msg.get("page"),0,pages-1),
                          "steps":integer(msg.get("steps"),0,10000),"dynamic":msg.get("dynamic") is True}
                    capabilities[room]=fact
                    await broadcast(room,fact)
                    continue
                if msg["type"]=="trail":
                    line=stroke(msg.get("stroke"))
                    if len(line["points"])>256:
                        raise ValueError("预览笔迹过长")
                    event = {"type":"trail", "page":integer(msg.get("page"),0,pages-1),
                             "stroke":line, "last":bool(msg.get("last")), "managed":True}
                    if msg.get("released") is True and not event["last"]:
                        event["released"] = True
                    if active_trail and active_trail["stroke"]["id"] != line["id"]:
                        await cancel_trail()
                    active_trail = None if event["last"] else event
                    await broadcast(room, event, exclude=None if event["last"] or event.get("released") else local_pointer)
                    continue
                trace = None
                update = msg.get("patch")
                navigation = (role=="remote" and msg["type"]=="set" and isinstance(update,dict)
                              and ("page" in update or "step" in update))
                if first_navigation and navigation:
                    trace = {"received":now, "wait_room":time.monotonic()}
                async with lock:
                    if trace is not None:
                        trace["acquired"] = time.monotonic()
                    if role=="remote" and not presence(room)["display_connected"]:
                        raise ValueError("播放设备未连接")
                    if trace is not None:
                        trace["submitted"] = time.monotonic()
                    state = await dispatch_mutation(mutate,room,msg,pages,role,credential,trace)
                    last_auth=time.monotonic()
                    if state["ended"]:
                        # The commit has already settled the timer (or deleted
                        # the room). Closing these displays is not a network loss.
                        for peer, kind in clients.get(room,{}).items():
                            if kind == "display":
                                peer.state.room_finished = True
                    if trace is not None:
                        trace["resumed"] = last_auth
                    msg.pop("_view_receipt",None)
                    if navigation and not msg.get("_replayed") and hasattr(ws.state,"view_pending"):
                        if any(r == "display" and peer.query_params.get("view") == "1"
                               and getattr(peer.state,"latency_visible",False)
                               for peer,r in clients[room].items()):
                            waiting = ws.state.view_pending
                            if len(waiting) >= 16:
                                del waiting[next(iter(waiting))]
                            waiting[msg["id"]] = (state["rev"],last_auth)
                            msg["_view_receipt"] = True
                    await send_update(room,state,msg)
                    if completes_trail(msg):
                        lines = state.get("ink", {}).get(str(active_trail["page"]), [])
                        if any(s["id"] == msg["stroke"]["id"] for s in lines):
                            active_trail = None
                        else:  # A replay can refer to a stroke that was already erased.
                            await cancel_trail()
                    if trace is not None:
                        trace["broadcasted"] = time.monotonic()
                    await ws.send_json({"type":"ack","id":msg["id"],"rev":state["rev"]})
                    if navigation and responses is not None:
                        # Includes waiting for this room, thread dispatch and the
                        # state transaction. Excludes the later socket broadcast.
                        responses.add(navigation=time.monotonic()-now, storage=last_auth-now)
                    if trace is not None:
                        trace["acked"] = time.monotonic()
                        first_navigation = False
                    if state["ended"]:
                        await drop_remote(room,ended=True)
                        break
                if trace is not None:
                    log_first_navigation(trace)
            except RoomStorageBusy as e:
                if completes_trail(msg):
                    await cancel_trail()
                await ws.send_json({"type":"error","id":msg.get("id"),"message":e.detail})
            except (ValueError,TypeError,KeyError,OverflowError,RecursionError) as e:
                if completes_trail(msg):
                    await cancel_trail()
                await ws.send_json({"type":"error","id":msg.get("id") if isinstance(msg,dict) else None,"message":str(e)[:100]})
    except HTTPException:
        with suppress(Exception):
            await ws.close(4403)
    except (WebSocketDisconnect,RuntimeError,OSError):
        pass
    finally:
        disconnected_at = rehearsal.now_ms()
        # broadcast() can already have removed an unresponsive socket.
        clients.get(room,{}).pop(ws,None)
        if link:
            with CancelScope(shield=True):
                await link.close()
        if (registered_display and not getattr(ws.state,"room_finished",False)
                and mutate is mutation and not TEMP_KEY.fullmatch(room)):
            # ASGI may cancel the socket task as soon as the peer closes.
            with CancelScope(shield=True):
                await suspend_if_last_display(room,lock,disconnected_at)
        await cancel_trail()
        if clients.get(room):
            await broadcast(room,{"type":"info",**presence(room)})
        else:
            clients.pop(room,None)
            capabilities.pop(room,None)
        with suppress(Exception):
            await ws.close()


@router.get("/show/{room}")
@router.get("/present/{room}")
@router.get("/remote/{room}")
@router.get("/join/{room}")
def show(room: str):
    if not SID.fullmatch(room):
        raise HTTPException(404)
    return FileResponse(STATIC/"show.html",headers={"Cache-Control":"no-store"})


archive_templates = Environment(loader=FileSystemLoader(STATIC.parent/"templates"),
                                autoescape=select_autoescape(("html",)))


def archive_response(view, title, **values):
    return HTMLResponse(archive_templates.get_template("archive.html").render(
        view=view, title=title, **values), headers={"Cache-Control": "private, no-store"})


def moment(ts):
    return datetime.fromtimestamp(ts, ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")


def pagination(page, count, size):
    pages = max(1, (count+size-1)//size)
    current = max(1, min(page, pages))
    return current, pages, (current-1)*size


@router.get("/history/{deck}")
def history(deck: str, req: Request, page: int = 1):
    user = require_user(req)
    with db() as c:
        doc = c.execute("SELECT title FROM decks WHERE id=? AND owner_id=?", (deck,user["id"])).fetchone()
        if not doc:
            raise HTTPException(404)
        count = c.execute("SELECT count(*) FROM rooms WHERE deck_id=?", (deck,)).fetchone()[0]
        page, pages, offset = pagination(page, count, 24)
        rows = c.execute("""SELECT id,created,ended FROM rooms WHERE deck_id=?
                            ORDER BY created DESC,id DESC LIMIT 24 OFFSET ?""", (deck,offset)).fetchall()
    sessions = []
    for row in rows:
        ended = row["ended"]
        finished = ended is not None
        active = not finished and presence(row["id"])["display_connected"]
        sessions.append({
            "label":moment(row["created"]),
            "detail":"结束于 "+moment(ended) if finished else ("放映设备在线" if active else "可以从上次进度继续"),
            "url":"/archive/"+row["id"]+"?view=timing" if finished else "/show/"+row["id"]+"?resume=1",
            "status":"回看练习" if row["id"].startswith("practice_") else "回看场次" if finished else "继续放映", "live":active})
    return archive_response("history","放映记录",subtitle=doc["title"],rows=sessions,
        empty_message="还没有放映记录",parent_url="/decks/"+deck,parent_label="返回课件",
        page=page,pages=pages,query="")


def owner_snapshot(room, req):
    if TEMP_KEY.fullmatch(room):
        raise HTTPException(404, "临时放映无个人归档")
    user = require_user(req)
    row = room_row(room, with_state=True)
    if user["id"] != row["owner_id"]:
        raise HTTPException(403)
    return row


def slide_geometry(folder, slide):
    width, height = slide.get("width"), slide.get("height")
    if width and height:
        return width, height
    # Older manifests can omit dimensions. PNG stores its dimensions in the IHDR header.
    try:
        target = (folder/slide["image"]).resolve()
        if target.is_relative_to(folder.resolve()):
            size = png_size(target)
            if size:
                return size
    except OSError:
        pass
    return 1280,720


def archive_marks(lines, width, height):
    marks = []
    for line in lines:
        points = [(x*width,y*height) for x,y in line["points"]]
        if not points:
            continue
        weight = line["width"]*width
        mark = {"color":line["color"],"width":weight}
        if all(p==points[0] for p in points):
            mark.update(dot=True, x=points[0][0], y=points[0][1], radius=weight/2)
        else:
            mark["points"] = " ".join(f"{x:.3f},{y:.3f}" for x,y in points)
        marks.append(mark)
    return marks


ARCHIVE_GROUP = 12
TIMING_GROUP = 24


def visible_archive_pages(row):
    return [(index, slide) for index, slide in enumerate(manifest(row)["slides"])
            if not slide.get("hidden")]


def duration_label(milliseconds):
    if milliseconds == 0:
        return "0 秒"
    if milliseconds < 1000:
        return "不足 1 秒"
    minutes, seconds = divmod(milliseconds // 1000, 60)
    if not minutes:
        return f"{seconds} 秒"
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} 小时 {minutes:02d} 分 {seconds:02d} 秒"
    return f"{minutes} 分 {seconds:02d} 秒"


def archive_timing(state, visible):
    timing = state.get("timing")
    pages = timing.get("pages") if isinstance(timing, dict) else None
    if not isinstance(pages, dict):
        return None
    measured = {}
    for index, _ in visible:
        value = pages.get(str(index))
        if type(value) is int and value >= 0:
            measured[index] = value
    return measured


def page_time_label(measured, index):
    if measured is None:
        return "未记录"
    if index not in measured:
        return "未讲"
    return duration_label(measured[index])


def summary_page_title(slide, number):
    title = str(slide.get("title") or "").strip()
    return "" if title in {f"第 {number} 页", f"第{number}页"} else title


def require_ended_archive(row):
    if row["ended"] is None:
        raise HTTPException(409, "放映结束后可查看用时和讲稿")


@router.get("/archive/{room}")
def archive(room: str, req: Request, view: str = "all", page: int = 1):
    row = owner_snapshot(room, req)
    timing_view = view == "timing"
    if timing_view:
        require_ended_archive(row)
    state = json.loads(row["state"])
    ink = state.get("ink", {})
    visible = visible_archive_pages(row)
    marked = [item for item in visible if ink.get(str(item[0]))]
    ended = row["ended"] is not None
    measured = archive_timing(state, visible) if ended else None
    marked_only = view == "marked"
    selection = marked if marked_only else visible
    group = TIMING_GROUP if timing_view else ARCHIVE_GROUP
    page, pages, offset = pagination(page, len(selection), group)
    slides = []
    source = "timing" if timing_view else "marked" if marked_only else "all"
    for index, slide in selection[offset:offset+group]:
        number = index + 1
        item = {"number": number, "notes_url": f"/archive/{room}/notes/{number}?source={source}"}
        if timing_view:
            item.update(title=summary_page_title(slide,number), duration=page_time_label(measured,index),
                        visited=measured is not None and index in measured)
        else:
            width,height = slide_geometry(render_dir(row), slide)
            item.update(image=slide["image"], width=width, height=height,
                        marks=archive_marks(ink.get(str(index),()),width,height))
        slides.append(item)
    label = "练习回看" if room.startswith("practice_") else "放映回看"
    return archive_response("archive",row["title"],subtitle=moment(row["created"])+" · "+label,
        parent_url="/history/"+row["deck_id"],parent_label="放映记录",room=room,slides=slides,
        deck_id=row["deck_id"], total=len(visible),marked=len(marked),marked_only=marked_only,page=page,pages=pages,
        ended=ended, timing_view=timing_view, recorded=measured is not None,
        total_duration=duration_label(sum(measured.values())) if measured is not None else "未记录",
        visited=len(measured) if measured is not None else None, query="view="+source+"&")


@router.get("/archive/{room}/notes/{number}")
def archive_notes(room: str, number: int, req: Request, source: str = "timing"):
    row = owner_snapshot(room, req)
    require_ended_archive(row)
    visible = visible_archive_pages(row)
    positions = {i + 1: pos for pos, (i, _) in enumerate(visible)}
    if number not in positions:
        raise HTTPException(404, "此页未参与放映")
    pos = positions[number]
    index, slide = visible[pos]
    state = json.loads(row["state"])
    selected = visible
    source = source if source in {"timing", "all", "marked"} else "timing"
    if source == "marked":
        ink = state.get("ink", {})
        if ink.get(str(index)):
            selected = [item for item in visible if ink.get(str(item[0]))]
        else:
            source = "all"
    cursor = next(i for i, (original, _) in enumerate(selected) if original == index)
    group = TIMING_GROUP if source == "timing" else ARCHIVE_GROUP
    listing = f"/archive/{room}?view={source}&page={cursor // group + 1}#p{number}"
    notes_url = f"/archive/{room}/notes/"
    def adjacent(step):
        target = cursor + step
        if not 0 <= target < len(selected):
            return None
        adjacent_number = selected[target][0] + 1
        return {"number": adjacent_number, "url": f"{notes_url}{adjacent_number}?source={source}"}
    notes = str(slide.get("notes") or "")
    return archive_response("notes", f"第 {number} 页讲稿", subtitle=row["title"],
        parent_url=listing, parent_label={"timing":"逐页用时", "marked":"有批注的页面", "all":"全部页面"}[source],
        slide_title=summary_page_title(slide,number), notes=notes if notes.strip() else "",
        duration=page_time_label(archive_timing(state,visible),index),
        preview_url=f"/archive/{room}?view=all&page={pos // ARCHIVE_GROUP + 1}#p{number}",
        previous=adjacent(-1), following=adjacent(1), pages=1)


@router.get("/api/rooms/{room}/export.pdf")
def export_pdf(room: str,req: Request):
    from renderer.export import queue_ink_pdf, cleanup_export, ExportUnavailable
    row = owner_snapshot(room, req)
    try:
        path=queue_ink_pdf(render_dir(row),json.loads(row["state"])["ink"])
    except ExportUnavailable as exc:
        raise HTTPException(503,str(exc)) from exc
    return FileResponse(path,filename=row["title"]+"-批注.pdf",media_type="application/pdf",
                        background=BackgroundTask(cleanup_export,path))


@router.get("/admin/rooms")
def room_admin(req: Request):
    if require_user(req)["role"] != "admin":
        raise HTTPException(403)
    connections = [(room,tuple(peers.values())) for room,peers in list(clients.items()) if peers]
    rows = []
    with db() as c:
        for room,roles in connections:
            try:
                row = room_row(room) if TEMP_KEY.fullmatch(room) else c.execute(
                    ROOM_COLUMNS.format(state_column=""), (room,)).fetchone()
            except HTTPException:
                continue
            if not row or row["ended"] or ("disabled" in row.keys() and row["disabled"]):
                continue
            names = [name for role,name in (("display","投影"),("presenter","演讲者窗口"),("remote","遥控器"))
                     if role in roles]
            rows.append({"label":row["title"], "detail":moment(row["created"])+" · "+"、".join(names),
                         "status":f"{len(roles)} 个连接", "live":True})
    if cast_status:
        rows.extend(cast_status())
    return archive_response("admin","在线放映",rows=rows,pages=1,empty_message="当前没有设备连接",
                            parent_url="/admin",parent_label="管理后台")
