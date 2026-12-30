"""Test-only pause on a private room's next commit after a complete WAL checkpoint.

Use only with room_latency_probe, a disposable DATA_DIR on tmpfs and one ASGI
worker. This models a slow WAL header sync without slowing a real device.
"""
from contextlib import contextmanager
import os
import threading
import time


def install(rooms, delay_ms):
    if os.environ.get("PPT_TIMING_FIXTURE") != "1" or not 1 <= delay_ms <= 2000:
        raise ValueError("This pause is limited to the disposable timing fixture (1..2000 ms).")
    if not (rooms.DATA / ".room-timing-fixture").is_file():
        raise ValueError("Missing fixture marker.")
    checkpoint = rooms.checkpoint_room_wal
    lease = rooms.ProgressWriter.lease
    recycle = threading.Event()

    def counters():
        with rooms.db() as conn:
            return tuple(conn.execute("PRAGMA wal_checkpoint(NOOP)").fetchone())

    def observe():
        _, before, copied = counters()
        checkpoint()
        busy, after, done = counters()
        if not busy and before > copied and after == done and after >= before:
            recycle.set()

    class Connection:
        def __init__(self, conn):
            self.conn = conn
            self.changes = conn.total_changes

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def commit(self):
            if self.conn.total_changes != self.changes and recycle.is_set():
                recycle.clear()
                print("Synthetic WAL reuse pause", delay_ms, "ms", flush=True)
                time.sleep(delay_ms / 1000)
            return self.conn.commit()

    @contextmanager
    def inject(writer, busy_ms):
        with lease(writer, busy_ms) as conn:
            yield Connection(conn)

    rooms.checkpoint_room_wal = observe
    rooms.ProgressWriter.lease = inject
