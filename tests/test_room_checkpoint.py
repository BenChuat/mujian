"""SQLite settings and the foreground/background boundary on the NAS."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import asyncio
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

import database
import rooms


class RoomCheckpoints(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(database, "DATA", self.path))
        self.enterContext(patch.object(rooms, "DATA", self.path))
        with database.db() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE progress(page INTEGER)")
        keeper = self.enterContext(database.db())
        keeper.execute("SELECT page FROM progress").fetchone()
        self.default_sync = keeper.execute("PRAGMA synchronous").fetchone()[0]
        self.default_pages = keeper.execute("PRAGMA wal_autocheckpoint").fetchone()[0]

    def stored_pages(self):
        # Read only the database file so committed frames still in WAL are excluded.
        uri = (self.path / "platform.db").as_uri() + "?immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            return conn.execute("SELECT page FROM progress").fetchall()

    def writer(self):
        writer = rooms.ProgressWriter(self.path / "platform.db")
        self.addCleanup(writer.close)
        self.enterContext(patch.object(rooms,"progress_writer",writer))
        self.enterContext(patch.object(rooms,"room_wal_dirty",threading.Event()))
        return writer

    def test_readers_are_bounded_fresh_query_only_and_closed_on_return(self):
        writer = self.writer()
        with rooms.room_read() as first, rooms.room_read() as second:
            self.assertIsNot(first,second)
            self.assertEqual(first.execute("PRAGMA query_only").fetchone()[0],1)
            self.assertEqual(first.execute("SELECT count(*) FROM progress").fetchone()[0],0)
            self.assertEqual(len(writer.readers.idle),0)
            with rooms.room_write(normal=True) as c:
                c.execute("INSERT INTO progress VALUES (42)")
            self.assertEqual(first.execute("SELECT page FROM progress").fetchone()[0],42)
            first.execute("BEGIN")
        with rooms.room_read() as reused:
            self.assertIs(reused,first)
            self.assertFalse(reused.in_transaction)
        with self.assertRaises(sqlite3.OperationalError), rooms.room_read() as broken:
            broken.execute("INSERT INTO progress VALUES (13)")
        with rooms.room_read() as fresh:
            self.assertIsNot(fresh,broken)
            writer.close()
            self.assertEqual(fresh.execute("SELECT count(*) FROM progress").fetchone()[0],1)
        for conn in (first,second,fresh):
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")
        with self.assertRaises(rooms.RoomStorageBusy), rooms.room_read():
            self.fail("closed readers admitted an operation")

    def held_batch(self, writer, actions):
        pool = self.enterContext(ThreadPoolExecutor(len(actions)))
        results = []
        with writer.lease(None):
            for action in actions:
                results.append(pool.submit(rooms.progress_change, "private", action))
                deadline = time.monotonic()+4
                while time.monotonic()<deadline:
                    with writer.group_lock:
                        if len(writer.waiting.get((None, "worker"),())) == len(results):
                            break
                    time.sleep(.001)
                else:
                    self.fail("workers did not join the pending commit")
            self.assertFalse(any(r.done() for r in results))
        return results

    def test_group_commit_isolates_rejections_and_only_returns_after_commit(self):
        writer = self.writer()
        calls = []
        with writer.lease(None) as conn:
            conn.set_trace_callback(calls.append)
        entered, release = threading.Event(), threading.Event()
        def change(conn, page):
            conn.execute("INSERT INTO progress VALUES (?)",(page,))
            if page == 2:
                raise ValueError("rejected")
            if page == 3:
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("test release timed out")
            return page
        results = self.held_batch(writer, [lambda c,n=n: change(c,n) for n in (1,2,3)])
        try:
            self.assertTrue(entered.wait(3))
            self.assertFalse(any(r.done() for r in results))
            with rooms.room_read() as conn:
                self.assertEqual(conn.execute("SELECT * FROM progress").fetchall(),[])
        finally:
            release.set()
        self.assertEqual(results[0].result(4),1)
        with self.assertRaises(ValueError):
            results[1].result(4)
        self.assertEqual(results[2].result(4),3)
        self.assertEqual(calls.count("BEGIN IMMEDIATE"),1)
        self.assertEqual(calls.count("COMMIT"),1)
        with rooms.room_read() as conn:
            self.assertEqual([r[0] for r in conn.execute("SELECT * FROM progress")],[1,3])
        self.assertFalse(writer.waiting)

    def test_commit_failure_rolls_back_all_followers_and_next_group_can_write(self):
        writer = self.writer()
        with database.db() as c:
            c.execute("CREATE TABLE parent(id INTEGER PRIMARY KEY)")
            c.execute("CREATE TABLE child(id INTEGER REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)")
        def add(conn):
            conn.execute("INSERT INTO progress VALUES (55)")
            return True
        def invalid(conn):
            conn.execute("INSERT INTO child VALUES(1)")
        results = self.held_batch(writer, [add,invalid,add])
        for future in results:
            with self.assertRaises(sqlite3.IntegrityError):
                future.result(4)
        self.assertFalse(writer.waiting)
        self.assertFalse(rooms.room_wal_dirty.is_set())
        self.assertTrue(rooms.progress_change("private", add))
        with rooms.room_read() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM progress").fetchone()[0],1)

    def test_sync_worker_cannot_wait_for_a_batch_still_queued_for_a_worker(self):
        writer = self.writer()
        async def run():
            queued = asyncio.Event()
            available = asyncio.Event()
            run_worker = rooms.run_in_threadpool
            async def saturated(*args, **kwargs):
                queued.set()
                await available.wait()
                return await run_worker(*args, **kwargs)
            with patch.object(rooms, "run_in_threadpool", saturated):
                pending = asyncio.create_task(writer.submit_async(lambda c: "async"))
                await asyncio.wait_for(queued.wait(), 3)
                # The last worker is already inside a synchronous operation.
                # It must finish so that a queued async leader can run at all.
                active = asyncio.create_task(asyncio.to_thread(writer.submit, lambda c: "sync", None, None))
                try:
                    done, _ = await asyncio.wait([active], timeout=1)
                finally:
                    available.set()
                self.assertEqual(await asyncio.gather(active, pending), ["sync", "async"])
                self.assertIn(active, done)
        asyncio.run(run())
        self.assertFalse(writer.waiting)

    def test_turns_need_one_worker_and_cancellation_cannot_abort_another_room(self):
        writer = self.writer()
        traces = [{"submitted":time.monotonic()} for _ in range(10)]
        threads = set()
        def action(c,n):
            threads.add(threading.get_ident())
            c.execute("INSERT INTO progress VALUES(?)",(n,))
            if n == 5:
                raise ValueError("invalid turn")
            return n
        async def run():
            with writer.lease(None):
                tasks = [asyncio.create_task(writer.submit_async(lambda c,n=n:action(c,n), trace=traces[n]))
                         for n in range(10)]
                await asyncio.sleep(0)
                tasks[0].cancel()
                tasks[3].cancel()
                await asyncio.sleep(.01)
                self.assertFalse(any(t.done() for t in tasks))
            return await asyncio.wait_for(asyncio.gather(*tasks,return_exceptions=True),4)
        with patch.object(writer, "_flush", wraps=writer._flush) as flush:
            outcomes = asyncio.run(run())
            self.assertEqual(flush.call_count,1)
        self.assertEqual(len(threads),1)
        self.assertNotIn(threading.get_ident(),threads)
        for n,outcome in enumerate(outcomes):
            if n in (0,3):
                self.assertIsInstance(outcome,asyncio.CancelledError)
            elif n == 5:
                self.assertIsInstance(outcome,ValueError)
            else:
                self.assertEqual(outcome,n)
        self.assertEqual(len({t["committed"] for t in traces}),1)
        self.assertTrue(all(t["submitted"] <= t["worker"] <= t["begin"] <= t["committed"] for t in traces))
        self.assertFalse(writer.waiting)
        with rooms.room_read() as c:
            self.assertEqual([r[0] for r in c.execute("SELECT * FROM progress")],[0,1,2,3,4,6,7,8,9])

    @unittest.skipUnless(sqlite3.sqlite_version_info >= (3, 51, 3), "NAS checkpoint policy")
    def test_pairing_pause_survives_brief_silence_but_caps_win(self):
        writer = self.writer()
        with patch.object(rooms,"ROOM_CHECKPOINT_PAGES",1):
            for n in range(3):
                with rooms.room_write(normal=True) as c:
                    c.execute("INSERT INTO progress VALUES(?)",(n,))
                rooms.room_wal_dirty.clear()
                writer.last_commit -= rooms.ROOM_CHECKPOINT_IDLE + .5
                rooms.pairing_activity("private")
                stamp = writer.last_pairing
                rooms.pairing_activity("pub_"+"x"*32)
                self.assertEqual(writer.last_pairing,stamp)
                rooms.checkpoint_room_wal()
                self.assertTrue(rooms.room_wal_dirty.is_set())
                self.assertEqual(len(self.stored_pages()),n)
                if n == 0:
                    writer.last_pairing -= rooms.ROOM_PAIRING_GRACE
                elif n == 1:
                    writer.deferred_at -= rooms.ROOM_CHECKPOINT_DELAY
                with patch.object(rooms,"ROOM_CHECKPOINT_BURST",1 if n==2 else 4096):
                    rooms.checkpoint_room_wal()
                self.assertEqual(len(self.stored_pages()),n+1)

    @unittest.skipUnless(sqlite3.sqlite_version_info >= (3, 51, 3), "NAS checkpoint policy")
    def test_verified_remote_can_read_notes_but_does_not_restart_maintenance_budget(self):
        writer = self.writer()
        with rooms.room_write(normal=True) as conn:
            conn.execute("INSERT INTO progress VALUES(7)")
        with patch.object(rooms,"ROOM_CHECKPOINT_PAGES",1):
            rooms.pairing_activity("pub_"+"a"*32, verified=True)
            self.assertEqual(writer.verified_until,0)
            rooms.pairing_activity("private", verified=True)
            start = writer.last_pairing
            writer.deferred_at = start
            with patch.object(rooms.time,"monotonic",return_value=start+9.5):
                rooms.checkpoint_room_wal()
                self.assertEqual(self.stored_pages(),[])
                self.assertEqual(writer.deferred_at,start)
                rooms.pairing_activity("private",verified=True)
            with patch.object(rooms.time,"monotonic",return_value=start+rooms.ROOM_CHECKPOINT_DELAY+.01):
                rooms.checkpoint_room_wal()
                self.assertEqual(self.stored_pages(),[(7,)])

    def test_noop_does_not_trigger_maintenance_or_move_last_change(self):
        writer = self.writer()
        with rooms.room_write(normal=True) as conn:
            conn.execute("UPDATE progress SET page=3 WHERE page=-1")
        self.assertEqual(writer.last_commit,0)
        self.assertFalse(rooms.room_wal_dirty.is_set())

    @unittest.skipUnless(sqlite3.sqlite_version_info >= (3, 51, 3), "NAS checkpoint policy")
    def test_hot_checkpoint_copies_the_earlier_frames_and_releases_snapshot(self):
        writer = self.writer()
        dirty = rooms.room_wal_dirty
        with rooms.room_write(normal=True) as c:
            c.execute("INSERT INTO progress VALUES(41)")
        with rooms.room_read() as c:
            before = c.execute("PRAGMA wal_checkpoint(NOOP)").fetchone()[1]
        dirty.clear()
        rooms.pairing_activity("private")
        writer.deferred_at = time.monotonic() - rooms.ROOM_CHECKPOINT_DELAY + 3
        def next_change(timeout):
            self.assertGreater(timeout,0)
            self.assertLessEqual(timeout,rooms.ROOM_CHECKPOINT_IDLE)
            # No foreground connection or lock can be held during the wait.
            with rooms.room_read() as first, rooms.room_read() as second:
                self.assertIsNot(first,second)
            with rooms.room_write(normal=True,busy_ms=30) as conn:
                conn.execute("INSERT INTO progress VALUES(42)")
            return dirty.is_set()
        with patch.object(rooms,"ROOM_CHECKPOINT_PAGES",1), patch.object(dirty,"wait",next_change):
            rooms.checkpoint_room_wal()
        with rooms.room_read() as c:
            busy,total,copied = c.execute("PRAGMA wal_checkpoint(NOOP)").fetchone()
            self.assertEqual(busy,0)
            self.assertEqual(copied,before)
            self.assertGreater(total,copied)
            self.assertEqual([r[0] for r in c.execute("SELECT page FROM progress")],[41,42])
        # Even a small uncopied tail must not allow the WAL to grow past
        # its safety threshold. No snapshot may survive a maintenance tick.
        with patch.object(rooms,"ROOM_CHECKPOINT_BURST",total):
            rooms.checkpoint_room_wal()
        self.assertEqual(self.stored_pages(),[(41,),(42,)])
        self.assertIsNotNone(writer.last_checkpoint)

    @unittest.skipUnless(sqlite3.sqlite_version_info >= (3, 51, 3), "NAS checkpoint policy")
    def test_no_new_work_during_snapshot_cannot_extend_the_deadline(self):
        writer = self.writer()
        with rooms.room_write(normal=True) as c:
            c.execute("INSERT INTO progress VALUES(7)")
        rooms.room_wal_dirty.clear()
        rooms.pairing_activity("private")
        start = writer.deferred_at = time.monotonic() - rooms.ROOM_CHECKPOINT_DELAY + 3
        with patch.object(rooms,"ROOM_CHECKPOINT_PAGES",1), \
             patch.object(rooms.room_wal_dirty,"wait",return_value=False) as wait:
            rooms.checkpoint_room_wal()
            self.assertTrue(rooms.room_wal_dirty.is_set())
            self.assertEqual(writer.deferred_at,start)
            self.assertEqual(self.stored_pages(),[])
            writer.deferred_at -= 4
            rooms.checkpoint_room_wal()
            wait.assert_called_once()
            self.assertEqual(self.stored_pages(),[(7,)])

    def test_slow_commit_samples_are_bounded_and_contain_no_application_data(self):
        writer = self.writer()
        writer.last_checkpoint = time.monotonic()
        with patch.object(rooms,"FIRST_NAVIGATION_SLOW_SECONDS",0):
            for _ in range(20):
                with rooms.room_write(normal=True,busy_ms=rooms.PAIR_BUSY_MS) as c:
                    c.execute("INSERT INTO progress VALUES(?)",("private-fixture",))
        self.assertEqual(len(writer.slow_commits),16)
        for record in writer.slow_commits:
            self.assertEqual(set(record),{"kind","commit_ms","since_checkpoint_ms"})
            self.assertEqual(record["kind"],"pair")
            self.assertGreaterEqual(record["since_checkpoint_ms"],0)
            self.assertGreaterEqual(record["commit_ms"],0)

    def test_slow_navigation_burst_has_one_numeric_summary_written_off_loop(self):
        writer = self.writer()
        stages = ("received", "wait_room", "acquired", "submitted", "worker",
                  "begin", "locked", "commit", "committed", "resumed", "broadcasted")
        thread_ids = []
        def record(*args):
            thread_ids.append(threading.get_ident())
        with patch.object(rooms.logger,"warning",side_effect=record):
            for i in range(10):
                trace = dict.fromkeys(stages, 0)
                trace.update(acked=1-i*.05, token="private-fixture")
                rooms.log_first_navigation(trace)
            self.assertFalse(thread_ids)
            events = rooms.take_slow_events(writer)
            self.assertEqual(len(events),1)
            self.assertEqual(events[0]["count"],10)
            self.assertEqual(events[0]["server_receive_to_ack_ms"],1000)
            self.assertNotIn("private-fixture",str(events))
            self.assertFalse(rooms.take_slow_events(writer))
            asyncio.run(rooms.run_in_threadpool(rooms.write_slow_events,events))
        self.assertEqual(len(thread_ids),1)
        self.assertNotIn(threading.get_ident(),thread_ids)

    def test_reuse_rolls_back_and_preserves_durable_action_policy(self):
        writer = self.writer()
        with self.assertRaises(ValueError), rooms.room_write(normal=True) as first:
            first.execute("INSERT INTO progress VALUES(1)")
            raise ValueError("stale state")
        with rooms.room_write(normal=True) as next_one:
            self.assertIs(first,next_one)
            self.assertEqual(next_one.execute("SELECT * FROM progress").fetchall(),[])
            self.assertEqual(next_one.execute("PRAGMA foreign_keys").fetchone()[0],1)
            self.assertEqual(next_one.execute("PRAGMA synchronous").fetchone()[0],1)
        with rooms.room_write(normal=False) as durable:
            self.assertIsNot(durable,first)
            self.assertEqual(durable.execute("PRAGMA synchronous").fetchone()[0],self.default_sync)
        writer.close()
        with self.assertRaises(rooms.RoomStorageBusy), rooms.room_write(normal=True):
            self.fail("closed writer admitted a new operation")

    def test_concurrent_progress_and_busy_timeout_never_share_a_transaction(self):
        self.writer()
        def add(n,timeout=1500):
            with rooms.room_write(normal=True,busy_ms=timeout) as conn:
                conn.execute("INSERT INTO progress VALUES(?)",(n,))
                return id(conn)
        with ThreadPoolExecutor(max_workers=10) as pool:
            with rooms.room_write(normal=True):
                with self.assertRaises(rooms.RoomStorageBusy):
                    pool.submit(add,99,20).result(timeout=2)
            self.assertEqual(len(set(pool.map(add,range(25)))),1)
        with database.db() as c:
            self.assertEqual([r[0] for r in c.execute("SELECT * FROM progress ORDER BY page")],list(range(25)))

    def test_writer_recovers_after_external_lock_and_database_error(self):
        self.writer()
        with database.db() as elsewhere:
            elsewhere.execute("BEGIN IMMEDIATE")
            with self.assertRaises(rooms.RoomStorageBusy), rooms.room_write(normal=True,busy_ms=15):
                self.fail("write lock must be respected")
        with self.assertRaises(sqlite3.OperationalError), rooms.room_write(normal=True) as broken:
            broken.execute("SELECT * FROM missing")
        with rooms.room_write(normal=True) as healthy:
            self.assertIsNot(healthy, broken)
            healthy.execute("INSERT INTO progress VALUES(7)")

    @unittest.skipUnless(sqlite3.sqlite_version_info >= (3, 51, 3), "NAS checkpoint policy")
    def test_checkpoint_waits_for_a_pause_but_is_bounded(self):
        import time
        writer = self.writer()
        with patch.object(rooms,"ROOM_CHECKPOINT_PAGES",1):
            for n in range(3):
                with rooms.room_write(normal=True) as conn:
                    conn.execute("INSERT INTO progress VALUES(?)",(n,))
                rooms.room_wal_dirty.clear()
                writer.last_commit = time.monotonic()
                rooms.checkpoint_room_wal()
                self.assertTrue(rooms.room_wal_dirty.is_set())
                self.assertEqual(len(self.stored_pages()),n)
                if n == 0:
                    writer.last_commit -= 2
                elif n == 1:
                    writer.deferred_at -= rooms.ROOM_CHECKPOINT_DELAY
                with patch.object(rooms,"ROOM_CHECKPOINT_BURST",1 if n==2 else 4096):
                    rooms.checkpoint_room_wal()
                self.assertEqual(len(self.stored_pages()),n+1)

    @unittest.skipUnless(sqlite3.sqlite_version_info >= (3, 51, 3), "NAS checkpoint policy")
    def test_shutdown_releases_writer(self):
        async def run():
            task = asyncio.create_task(rooms.room_checkpoint_loop())
            await asyncio.sleep(0)
            writer = rooms.progress_writer
            with rooms.room_write(normal=True) as conn:
                conn.execute("INSERT INTO progress VALUES(8)")
            self.assertIs(conn,writer.conn)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertIsNone(rooms.progress_writer)
            self.assertIsNone(writer.conn)
            self.assertTrue(writer.closed)
        asyncio.run(run())

    def test_default_policy_without_maintenance_and_for_durable_actions(self):
        with patch.object(rooms, "room_wal_dirty", None), rooms.room_write(normal=True) as conn:
            self.assertEqual(conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0], self.default_pages)
        dirty = threading.Event()
        with patch.object(rooms, "room_wal_dirty", dirty), rooms.room_write(normal=False) as conn:
            self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], self.default_sync)
            self.assertEqual(conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0], self.default_pages)
        self.assertFalse(dirty.is_set())

    @unittest.skipUnless(sqlite3.sqlite_version_info >= (3, 51, 3), "NAS checkpoint policy requires SQLite 3.51.3+")
    def test_only_committed_progress_requests_batched_checkpoint(self):
        dirty = self.enterContext(patch.object(rooms, "room_wal_dirty", threading.Event()))
        with self.assertRaises(ValueError), rooms.room_write(normal=True):
            raise ValueError("rolled back")
        self.assertFalse(dirty.is_set())
        with rooms.room_write(normal=True) as conn:
            self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 1)
            self.assertEqual(conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0], 4096)
            conn.execute("INSERT INTO progress VALUES(1)")
        self.assertTrue(dirty.is_set())
        rooms.checkpoint_room_wal()
        self.assertEqual(self.stored_pages(), [])
        with patch.object(rooms, "ROOM_CHECKPOINT_PAGES", 1):
            rooms.checkpoint_room_wal()
        self.assertEqual(self.stored_pages(), [(1,)])
