"""Server-only timing of a paired controller's first successful navigation."""
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import WebSocketDisconnect
import database
import rooms


class Peer:
    def __init__(self, role, cookies, commands=()):
        self.scope = {"type":"websocket"}
        self.query_params = {"role": role}
        self.cookies = cookies
        self.headers = {"origin": rooms.BASE}
        self.state = SimpleNamespace()
        self.commands = iter(commands)
        self.sent = []
        self.closed = []
        self.before_receive = self.after_send = lambda message: None

    async def accept(self):
        pass

    async def receive_text(self):
        message = next(self.commands, None)
        if message is None:
            raise WebSocketDisconnect()
        self.before_receive(message)
        return json.dumps(message)

    async def send_json(self, message):
        self.sent.append(message)
        self.after_send(message)

    async def send_text(self, raw):
        self.sent.append(json.loads(raw))

    async def close(self, code=1000):
        self.closed.append(code)


def command(op, **changes):
    return {"type":"set", "id":op, "patch":changes}


class FirstNavigationLog(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        for module, paths in ((database, {"DATA":directory, "DECKS":directory/"decks", "PUBLIC":directory/"public"}),
                              (rooms, {"DATA":directory})):
            for name, path in paths.items():
                self.enterContext(patch.object(module, name, path))
        self.enterContext(patch.dict(os.environ, {"ADMIN_EMAIL":""}))
        database.init_db()
        rooms.init_rooms()
        self.room, self.owner, self.remote = "private-fixture-room", "private-owner-token", "private-phone-token"
        render = directory / "decks" / "deck" / "render"
        render.mkdir(parents=True)
        (render/"manifest.json").write_text(json.dumps({"slides":[{"image":"1.png"}, {"image":"2.png"}]}))
        with database.db() as db:
            user = db.execute("""INSERT INTO users(email,password,role,verified,quota,created_at)
                VALUES('private@example.invalid','','user',1,1000,0)""").lastrowid
            db.execute("INSERT INTO web_sessions VALUES(?,?,?)", (database.digest(self.owner),user,int(time.time())+900))
            db.execute("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                VALUES('deck',?,'Private title','pdf',1,'ready',0,0)""",(user,))
            db.execute("INSERT INTO rooms(id,deck_id,owner_id,created,state,remote) VALUES(?,'deck',?,0,?,?)",
                       (self.room,user,json.dumps(rooms.initial()),rooms.digest(self.remote)))
        rooms.clients[self.room][Peer("display", {})] = "display"
        self.addCleanup(rooms.clients.pop, self.room, None)

    def phone(self, *commands):
        return Peer("remote", {"ppt_remote_"+self.room:self.remote}, commands)

    async def test_sqlite_contention_reports_first_valid_navigation_once(self):
        first = command("private-first-page", page=1)
        first.update(trace={"ack_send_ms":987654}, received=-987654, _timing_conflict=True)
        phone = self.phone(command("zoom-before-page", zoom=2), command("invalid-page", page=10),
                           first, command("later-navigation", step=2))
        loop = asyncio.get_running_loop()
        armed = threading.Event()
        with database.db() as blocker:
            def hold_for_navigation(message):
                if message["id"] == first["id"]:
                    blocker.execute("BEGIN IMMEDIATE")
                    armed.set()

            def sql_started(sql):
                if sql == "BEGIN IMMEDIATE" and armed.is_set():
                    armed.clear()
                    loop.call_soon_threadsafe(loop.call_later, .82, blocker.rollback)

            @contextmanager
            def observed_db():
                with database.db() as conn:
                    conn.set_trace_callback(sql_started)
                    yield conn

            phone.before_receive = hold_for_navigation
            with patch.object(rooms,"db",observed_db), self.assertLogs(rooms.logger, level="WARNING") as log:
                await asyncio.wait_for(rooms.socket(phone,self.room), 15)
        self.assertEqual(len(log.records), 1)
        fields = json.loads(log.records[0].getMessage())
        self.assertEqual(fields.pop("event"), "remote_first_navigation_slow")
        self.assertEqual(set(fields), {"server_receive_to_ack_ms","dispatch_ms","room_lock_ms","submit_ms",
                                       "thread_queue_ms","db_setup_ms","sqlite_begin_ms","transaction_ms",
                                       "commit_ms","worker_return_ms","broadcast_ms","ack_send_ms"})
        self.assertGreaterEqual(fields["sqlite_begin_ms"], 750)
        self.assertTrue(all(isinstance(v, (int,float)) and v >= 0 for v in fields.values()))
        elapsed = fields.pop("server_receive_to_ack_ms")
        self.assertAlmostEqual(elapsed, sum(fields.values()), delta=1)
        self.assertEqual([m["id"] for m in phone.sent if m["type"]=="ack"],
                         ["zoom-before-page",first["id"],"later-navigation"])

    async def test_fast_first_step_consumes_sample_even_when_next_ack_is_slow(self):
        phone = self.phone(command("first-step-fast", step=1), command("later-page-slow", page=1))
        now = [18.]
        def delay_second_ack(message):
            if message.get("type") == "ack" and message["id"] == "later-page-slow":
                now[0] += 4.
        phone.after_send = delay_second_ack
        clock = SimpleNamespace(monotonic=lambda: now[0], time=time.time)
        with patch.object(rooms,"time",clock), patch.object(rooms,"log_first_navigation",wraps=rooms.log_first_navigation) as measured, self.assertNoLogs(rooms.logger, level="WARNING"):
            await rooms.socket(phone, self.room)
        self.assertEqual(measured.call_count, 1)
        self.assertEqual(now[0], 22.)

    async def test_owner_commands_and_revoked_remote_never_emit_diagnostics(self):
        display = Peer("display", {database.COOKIE:self.owner}, [command("display-page-turn", page=1)])
        phone = self.phone(command("revoked-page-turn", page=0))
        def revoke(message):
            with database.db() as conn:
                conn.execute("UPDATE rooms SET remote=NULL WHERE id=?", (self.room,))
        phone.before_receive = revoke
        with patch.object(rooms,"log_first_navigation") as measured:
            await rooms.socket(display,self.room)
            await rooms.socket(phone,self.room)
        measured.assert_not_called()
        self.assertTrue(any(m.get("id")=="display-page-turn" for m in display.sent))
        self.assertIn(4403, phone.closed)
        self.assertFalse(any(m["type"]=="ack" for m in phone.sent))
        self.assertEqual(rooms.socket_snapshot(self.room,"display",database.digest(self.owner))["page"], 1)


if __name__ == "__main__":
    unittest.main()
