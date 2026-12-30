"""Bounded housekeeping. The refresh path never walks the NAS during a slide change."""
import asyncio
from collections import deque
import logging
import re
import shutil
import sqlite3
import threading

from starlette.concurrency import run_in_threadpool

import catalog
from database import db
from . import documents, live
from .store import cache_root, now


def cleanup():
    protected=live.sweep()
    with db() as c:
        current=now()
        c.execute("DELETE FROM integration_tokens WHERE expires<=?",(current,))
        c.execute("DELETE FROM integration_events WHERE created<? OR id<=(SELECT max(id)-5000 FROM integration_events)",
                  (current-30*86400,))
        expired=[r[0] for r in c.execute("""SELECT id FROM integration_documents
                  WHERE status!='processing' AND (revoked OR expires<=? OR
                  (status='uploading' AND updated_at<?)) LIMIT 80""",(current,current-3600))]
    for key in expired:
        if key in protected:
            continue
        lock=documents.doc_lock(key)
        if not lock.acquire(False):
            continue
        try:
            with catalog.storage_budget():
                with db() as c:
                    deleted=c.execute("""DELETE FROM integration_documents WHERE id=? AND status!='processing'
                          AND (revoked OR expires<=? OR (status='uploading' AND updated_at<?))""",
                          (key,current,current-3600)).rowcount
                if deleted:
                    shutil.rmtree(cache_root()/key,ignore_errors=True)
        finally:
            lock.release()


def recover():
    # Only run before accepting traffic in the single web process. Never touch the
    # queue's render staging area or a directory outside this service's cache.
    with db() as c:
        known={row[0] for row in c.execute("SELECT id FROM integration_documents")}
    for directory in cache_root().iterdir():
        if (not re.fullmatch(r"[a-zA-Z0-9_-]{24}",directory.name) or directory.is_symlink()
                or not directory.is_dir()):
            continue
        if directory.name not in known:
            shutil.rmtree(directory,ignore_errors=True)
            continue
        for path in directory.glob(".batch-*"):
            if re.fullmatch(r"\.batch-[0-9a-f]{16}",path.name) and not path.is_symlink():
                shutil.rmtree(path,ignore_errors=True)


class Calls:
    """Batch operational counters. Consent, disable, saves and key rotation stay transactional."""
    def __init__(self):
        self._pending=deque(maxlen=2048)
        self._lock=threading.Lock()

    def record(self,app_id,action,status):
        with self._lock:
            self._pending.append((app_id,"api."+action,status,now()))

    def present(self,app_id):
        with self._lock:
            self._pending.append((app_id,"present",200,now()))

    def flush(self):
        with self._lock:
            entries=list(self._pending)
            self._pending.clear()
        if not entries:
            return
        try:
            with db() as c:
                c.execute("PRAGMA busy_timeout=200")
                c.execute("PRAGMA synchronous=NORMAL")
                c.executemany("INSERT INTO integration_events(app_id,action,status,created) VALUES(?,?,?,?)",entries)
        except sqlite3.OperationalError:
            with self._lock:
                self._pending=deque([*entries,*self._pending],maxlen=2048)
        except sqlite3.Error:
            logging.getLogger(__name__).warning("Could not record application usage")

    async def loop(self):
        tick=0
        while True:
            await asyncio.sleep(2)
            tick+=1
            try:
                if self._pending:
                    await run_in_threadpool(self.flush)
                if tick%30==0:
                    await run_in_threadpool(cleanup)
            except Exception:
                logging.getLogger(__name__).exception("Integration housekeeping failed")
