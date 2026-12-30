"""Cross-room progress and revocation at the SQLite transaction boundary."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, WebSocketDisconnect
from fastapi.testclient import TestClient

from app import app
import database
import rooms


class RoomLockIsolation(unittest.TestCase):
    def test_contended_lock_is_shared_only_during_its_own_loop(self):
        async def host():
            lock = rooms.room_lock("loop-fixture")
            async with lock:
                self.assertIs(lock, rooms.room_lock("loop-fixture"))
                self.assertIsNot(lock, rooms.room_lock("different-room"))
                waiter = asyncio.create_task(lock.acquire())
                await asyncio.sleep(0)
                self.assertFalse(waiter.done())
            await asyncio.wait_for(waiter,1)
            lock.release()
            return lock
        previous = asyncio.run(host())
        self.assertIsNot(previous,asyncio.run(host()))


class RoomScheduling(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name)
        for module, names in ((database, {"DATA":path,"DECKS":path/"decks","PUBLIC":path/"public"}), (rooms, {"DATA":path})):
            for key, value in names.items():
                self.enterContext(patch.object(module, key, value))
        self.enterContext(patch.dict(os.environ, {"ADMIN_EMAIL":""}))
        database.init_db()
        rooms.init_rooms()
        self.owner = secrets.token_urlsafe(25)
        self.remote = secrets.token_urlsafe(25)
        self.key = secrets.token_urlsafe(25)
        self.room = "timing-playing"
        self.pairing = "timing-pairing"
        render = path/"decks"/"timing-deck"/"render"
        render.mkdir(parents=True)
        (render/"manifest.json").write_text(json.dumps({"slides":[{"image":"0.png"},{"image":"1.png"}]}))
        with database.db() as c:
            user = c.execute("""INSERT INTO users(email,password,role,verified,quota,created_at)
                VALUES('fixture@example.invalid','','user',1,1000,0)""").lastrowid
            c.execute("INSERT INTO web_sessions VALUES(?,?,?)", (database.digest(self.owner),user,int(time.time())+1800))
            c.execute("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                VALUES('timing-deck',?,'Fixture','pdf',1,'ready',0,0)""",(user,))
            c.executemany("INSERT INTO rooms(id,deck_id,owner_id,created,state,remote) VALUES(?,'timing-deck',?,0,?,?)",
                [(key,user,json.dumps(rooms.initial()),rooms.digest(self.remote)) for key in (self.room,self.pairing)])
            c.execute("INSERT INTO invites(hash,room,expires) VALUES(?,?,?)",
                (rooms.digest(self.key),self.pairing,int(time.time())+1800))

    def test_invalid_room_requests_do_not_start_writes(self):
        client = TestClient(app,base_url=rooms.BASE)
        self.addCleanup(client.close)
        client.cookies.set(database.COOKIE,self.owner)
        for path in ("/api/rooms",f"/api/join/{self.key}/verify"):
            for payload, status in ((b"[",422),(b"null",422),(b"[]"*2049,413),(b"["*1500+b"]"*1500,422)):
                self.assertEqual(client.post(path,content=payload).status_code,status)
        with database.db() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM rooms").fetchone()[0],2)
            self.assertEqual(c.execute("SELECT attempts FROM invites").fetchone()[0],0)

    def enable_writer(self):
        writer = rooms.ProgressWriter(database.DATA/"platform.db")
        self.addCleanup(writer.close)
        self.enterContext(patch.object(rooms,"progress_writer",writer))
        self.enterContext(patch.object(rooms,"room_wal_dirty",threading.Event()))
        return writer

    def test_finishes_share_a_full_commit_with_independent_choices_and_permissions(self):
        writer = self.enable_writer()
        events = []
        original = rooms.room_write
        @contextmanager
        def traced(**options):
            with original(**options) as c:
                events.append((options["normal"], c.execute("PRAGMA synchronous").fetchone()[0],
                               c.execute("PRAGMA wal_autocheckpoint").fetchone()[0]))
                yield c
        async def exercise():
            with database.db() as blocker:
                blocker.execute("BEGIN IMMEDIATE")
                def finish(key, save, token=self.owner):
                    return asyncio.create_task(rooms.dispatch_mutation(
                        rooms.mutation, key, {"id":secrets.token_hex(12),"type":"end","save":save},
                        2, "display", rooms.digest(token)))
                tasks = [finish(self.room,False,"revoked"),finish(self.room,True),finish(self.pairing,False)]
                await asyncio.sleep(0)
                with writer.group_lock:
                    self.assertEqual(len(writer.waiting[(None,"finish")]),3)
                self.assertFalse(any(task.done() for task in tasks))
            return await asyncio.gather(*tasks,return_exceptions=True)
        with database.db() as c:
            default_sync = c.execute("PRAGMA synchronous").fetchone()[0]
        with patch.object(rooms,"room_write",traced):
            failed,kept,removed = asyncio.run(exercise())
        self.assertIsInstance(failed,HTTPException)
        self.assertEqual(failed.status_code,403)
        self.assertTrue(kept["ended"])
        self.assertTrue(removed["discarded"])
        self.assertEqual(events,[(False,default_sync,rooms.ROOM_CHECKPOINT_BURST)])
        self.assertTrue(rooms.room_wal_dirty.is_set())
        self.assertIsNone(writer.conn)
        with database.db() as c:
            self.assertIsNotNone(c.execute("SELECT ended FROM rooms WHERE id=?",(self.room,)).fetchone()[0])
            self.assertFalse(c.execute("SELECT 1 FROM rooms WHERE id=?",(self.pairing,)).fetchone())

    def test_confirmed_end_does_not_enqueue_a_disconnect_pause(self):
        root=rooms.BASE.replace("https:", "wss:").replace("http:", "ws:")+"/ws/"+self.room
        with self.pairing_client() as client, patch.object(rooms,"suspend_if_last_display",new_callable=AsyncMock) as pause:
            client.cookies.set(database.COOKIE,self.owner)
            with client.websocket_connect(root+"?role=display",headers={"Origin":rooms.BASE}) as ws:
                self.assertEqual(ws.receive_json()["type"],"state")
                ws.send_json({"type":"end","id":"ending-without-save","save":False})
                while (event:=ws.receive_json())["type"]=="info":
                    pass
                self.assertTrue(event["state"]["discarded"])
                self.assertEqual(ws.receive_json()["type"],"ack")
            pause.assert_not_awaited()

    @contextmanager
    def pairing_client(self):
        with TestClient(app,base_url=rooms.BASE) as client:
            writer=rooms.ProgressWriter(database.DATA/"platform.db")
            try:
                with (patch.object(rooms,"progress_writer",writer), patch.object(rooms,"pair_waits",{}),
                      patch.object(rooms,"room_wal_dirty",threading.Event())):
                    yield client
            finally:
                writer.close()

    def waiting_ws(self, client, origin=rooms.BASE):
        base=rooms.BASE.replace("https:", "wss:").replace("http:", "ws:")
        return client.websocket_connect(base+"/ws/join/wait?role=remote&rtt=1&sync=compact",
                                        headers={"Origin":origin})

    def test_pair_wait_promotes_only_after_code_and_handles_replacement(self):
        path="/api/join/"+self.key
        with self.pairing_client() as client:
            self.assertEqual(client.post(path+"/begin").json(),{})
            response=client.post(path+"/begin?warm=1")
            self.assertIn("HttpOnly",response.headers["set-cookie"])
            proof=response.json()["warm"]
            _,pin=client.portal.call(rooms.begin_pairing,self.key)
            with self.waiting_ws(client) as ws:
                self.assertFalse(rooms.presence(self.pairing)["remote_connected"])
                self.assertEqual(client.get("/api/rooms/"+self.pairing).status_code,403)
                self.assertEqual(client.post(path+"/verify",json={"code":"bad","warm":proof}).status_code,403)
                self.assertFalse(rooms.presence(self.pairing)["remote_connected"])
                with self.assertRaises(WebSocketDisconnect), self.waiting_ws(client):
                    pass
                reply=client.post(path+"/verify",json={"code":pin,"warm":proof})
                self.assertTrue(reply.json()["warm"])
                self.assertNotIn(rooms.PAIR_WAIT_COOKIE,client.cookies)
                initial=ws.receive_json()
                self.assertEqual(initial["config"]["role"],"remote")
                self.assertEqual(initial["config"]["room_id"],self.pairing)
                self.assertEqual(initial["state"]["rev"],0)
                self.assertFalse(rooms.pair_waits)
                self.assertEqual(client.post(path+"/verify",json={"code":pin,"warm":proof}).status_code,410)
                self.assertEqual(client.get("/api/rooms/"+self.pairing).json()["role"],"remote")
                client.cookies.set(database.COOKIE,self.owner)
                self.assertEqual(client.post("/api/rooms/"+self.pairing+"/disconnect").status_code,200)
                self.assertEqual(ws.receive_json()["type"],"info")
                self.assertEqual(ws.receive_json()["type"],"superseded")

    def test_wait_has_bounded_lifetime_and_does_not_accept_commands(self):
        path="/api/join/"+self.key
        with self.pairing_client() as client:
            with self.assertRaises(WebSocketDisconnect), self.waiting_ws(client):
                pass
            with patch.object(rooms,"PAIR_WAIT_LIMIT",0):
                self.assertEqual(client.post(path+"/begin?warm=1").json(),{})
            client.post(path+"/begin?warm=1")
            with self.assertRaises(WebSocketDisconnect), self.waiting_ws(client,"https://other.invalid"):
                pass
            with self.waiting_ws(client) as ws:
                ws.send_json({"type":"ping"})
                with self.assertRaises(WebSocketDisconnect):
                    ws.receive_json()
            self.assertFalse(rooms.pair_waits)
            with patch.object(rooms,"PAIR_WAIT_SECONDS",1):
                client.post(path+"/begin?warm=1")
                with self.waiting_ws(client) as ws:
                    with self.assertRaises(WebSocketDisconnect):
                        ws.receive_json()
            self.assertFalse(rooms.pair_waits)

    def test_other_tab_or_browser_falls_back_without_promoting_wrong_socket(self):
        path="/api/join/"+self.key
        with self.pairing_client() as client:
            proof=client.post(path+"/begin?warm=1").json()["warm"]
            _,pin=client.portal.call(rooms.begin_pairing,self.key)
            with self.waiting_ws(client) as ws:
                first=client.cookies[rooms.PAIR_WAIT_COOKIE]
                client.cookies.clear()
                reply=client.post(path+"/verify",json={"code":pin,"warm":proof})
                self.assertEqual(reply.status_code,200)
                self.assertNotIn("warm",reply.json())
                self.assertEqual(client.get("/api/rooms/"+self.pairing).json()["role"],"remote")
                self.assertFalse(rooms.presence(self.pairing)["remote_connected"])
                client.portal.call(rooms.release_wait,rooms.digest(first))
                with self.assertRaises(WebSocketDisconnect):
                    ws.receive_json()
            self.assertFalse(rooms.pair_waits)

    def test_slow_setup_diagnostics_group_by_stage_without_urls_or_credentials(self):
        writer = self.enable_writer()
        client = TestClient(app,base_url=rooms.BASE)
        self.addCleanup(client.close)
        client.cookies.set(database.COOKIE,self.owner)
        rooms.observe_setup("fast",time.monotonic())
        self.assertFalse(writer.slow_setup)
        with patch.object(rooms,"FIRST_NAVIGATION_SLOW_SECONDS",0):
            self.assertEqual(client.get("/api/rooms/"+self.room).status_code,200)
            for _ in range(2):
                self.assertEqual(client.post("/api/join/"+self.key+"/begin").status_code,200)
            self.assertEqual(client.post("/api/join/"+self.key+"/verify", json={"code":"bad"}).status_code,403)
            self.assertEqual(client.get("/healthz").status_code,200)
            ws_base=rooms.BASE.replace("https:", "wss:").replace("http:", "ws:")
            with client.websocket_connect(ws_base+"/ws/"+self.room+"?role=display",headers={"Origin":rooms.BASE}) as ws:
                self.assertEqual(ws.receive_json()["type"],"state")
        self.assertEqual({key:value[0] for key,value in writer.slow_setup.items()},
                         {"config":1,"begin":2,"verify":1,"display_socket":1})
        self.assertTrue(all(isinstance(value[1],float) for value in writer.slow_setup.values()))

    def test_assisted_turn_is_committed_once_in_both_arrival_orders(self):
        root=rooms.BASE.replace("https:", "wss:").replace("http:", "ws:")+"/ws/"+self.room
        with self.pairing_client() as client:
            client.cookies.set(database.COOKIE,self.owner)
            client.cookies.set("ppt_remote_"+self.room,self.remote)
            def ws(query):
                return client.websocket_connect(root+query,headers={"Origin":rooms.BASE})
            def receive(sock,kind):
                for _ in range(12):
                    event=sock.receive_json()
                    if event["type"]==kind:
                        return event
                    self.assertEqual(event["type"],"info")
                self.fail(kind)
            opts="?sync=compact&rtt=1&assist=1&role="
            with ws(opts+"display") as display, ws(opts+"remote") as phone:
                screen=receive(display,"state")["navigation_link"]
                sender=receive(phone,"state")["navigation_link"]
                with ws("/navigation?link="+sender) as up, ws("/navigation?link="+screen) as down:
                    self.assertEqual(len(rooms.clients[self.room]),2)
                    self.assertEqual(len(rooms.navigation_links),2)
                    for rev in (0,1):
                        packet={"type":"set","id":f"nav-unique-{rev}","base_rev":rev,"patch":{"page":1-rev}}
                        first,other=(phone,up) if rev else (up,phone)
                        first.send_json(packet)
                        main=receive(display,"state")
                        self.assertEqual(main,receive(phone,"state"))
                        self.assertEqual(main,receive(down,"state"))
                        self.assertEqual(main,receive(up,"state"))
                        self.assertEqual(receive(phone,"ack")["rev"],rev+1)
                        self.assertEqual(main["ack"],packet["id"])
                        self.assertNotIn("ink",main["state"])
                        self.assertEqual(main["state"]["page"],1-rev)
                        other.send_json(packet)
                        phone.send_json({"type":"ping"})
                        receive(phone,"pong")
                    up.send_json({"type":"end","save":False,"id":"unwanted-command"})
                    with self.assertRaises(WebSocketDisconnect):
                        up.receive_json()
                    self.assertEqual(client.get("/api/rooms/"+self.room).json()["state"]["rev"],2)
                phone.send_json({"type":"ping"})
                receive(phone,"pong")
                with database.db() as c:
                    self.assertEqual(c.execute("SELECT count(*) FROM room_ops WHERE room=?", (self.room,)).fetchone()[0],2)
        self.assertFalse(rooms.navigation_links)

    def test_view_receipt_matches_only_the_requesting_tab_and_revision(self):
        root=rooms.BASE.replace("https:", "wss:").replace("http:", "ws:")+"/ws/"+self.room
        with self.pairing_client() as client:
            client.cookies.set(database.COOKIE,self.owner)
            client.cookies.set("ppt_remote_"+self.room,self.remote)
            def ws(role):
                return client.websocket_connect(root+"?sync=compact&rtt=1&view=1&role="+role,
                                                headers={"Origin":rooms.BASE})
            def drain(sock):
                sock.send_json({"type":"ping"})
                result=[]
                for _ in range(20):
                    event=sock.receive_json()
                    if event["type"]=="pong":
                        return result
                    if event["type"]!="info":
                        result.append(event)
                self.fail("missing pong")
            with ws("display") as screen, ws("remote") as phone, ws("remote") as second:
                for peer in (screen,phone,second):
                    drain(peer)
                packet={"type":"set","id":"view-receipt-test","base_rev":0,"patch":{"page":1}}
                phone.send_json(packet)
                self.assertEqual([m["type"] for m in drain(phone)],["state","ack"])
                self.assertTrue(drain(screen)[0]["view_receipt"])
                drain(second)
                receipt={"type":"latency_view","id":packet["id"],"rev":1,"render_ms":34}
                second.send_json(receipt)
                screen.send_json({**receipt,"rev":2})
                screen.send_json({**receipt,"id":"another-update"})
                self.assertFalse(drain(screen))
                self.assertFalse(drain(second))
                self.assertFalse(drain(phone))
                screen.send_json({**receipt,"ignored":"drop-this"})
                screen.send_json(receipt)
                self.assertFalse(drain(screen))
                self.assertEqual(drain(phone),[receipt])
                self.assertFalse(drain(second))
                self.assertEqual(client.get("/api/rooms/"+self.room).json()["state"]["rev"],1)

    def test_navigation_link_cannot_authorize_a_socket_or_replace_a_primary(self):
        root=rooms.BASE.replace("https:", "wss:").replace("http:", "ws:")+"/ws/"+self.room
        with self.pairing_client() as client:
            client.cookies.set("ppt_remote_"+self.room,self.remote)
            def ws(path,origin=rooms.BASE):
                return client.websocket_connect(root+path,headers={"Origin":origin})
            with ws("?role=remote&sync=compact&rtt=1&assist=1") as primary:
                link="/navigation?link="+primary.receive_json()["navigation_link"]
                with self.assertRaises(WebSocketDisconnect), ws(link,"https://elsewhere.invalid"):
                    pass
                client.cookies.clear()
                with self.assertRaises(WebSocketDisconnect), ws(link):
                    pass
                client.cookies.set("ppt_remote_"+self.room,self.remote)
                with patch.object(rooms,"NAVIGATION_LINK_LIMIT",0):
                    with self.assertRaises(WebSocketDisconnect), ws(link):
                        pass
                with ws(link):
                    with self.assertRaises(WebSocketDisconnect), ws(link):
                        pass
                with database.db() as c:
                    c.execute("UPDATE rooms SET remote=NULL WHERE id=?",(self.room,))
                with self.assertRaises(WebSocketDisconnect), ws(link):
                    pass
            with self.assertRaises(WebSocketDisconnect), ws(link):
                pass
        self.assertFalse(rooms.navigation_links)

    def test_simultaneous_guesses_count_and_invite_can_only_succeed_once(self):
        writer = self.enable_writer()
        _,pin = asyncio.run(rooms.begin_pairing(self.key))
        with ThreadPoolExecutor(8) as pool:
            def check(code):
                try:
                    room, token, _ = asyncio.run(rooms.verify_pairing(self.key,code))
                    return room,rooms.digest(token)
                except HTTPException as error:
                    return error.status_code
            with writer.lease(None):
                wrong = [pool.submit(check,"wrong") for _ in range(7)]
            self.assertEqual(sorted(f.result(4) for f in wrong),[403]*6+[410])
            self.assertEqual(check(pin),410)
            with database.db() as c:
                self.assertEqual(c.execute("SELECT attempts FROM invites").fetchone()[0],6)
                c.execute("UPDATE invites SET attempts=0")
            with writer.lease(None):
                correct = [pool.submit(check,pin) for _ in range(8)]
            answers = [f.result(4) for f in correct]
            self.assertEqual(answers.count(410),7)
            with database.db() as c:
                remote = c.execute("SELECT remote FROM rooms WHERE id=?",(self.pairing,)).fetchone()[0]
            self.assertIn((self.pairing,remote),answers)
            self.assertNotEqual(remote,rooms.digest(self.remote))

    def test_invite_rechecks_owner_after_waiting_for_writer(self):
        self.enable_writer()
        req = SimpleNamespace(cookies={database.COOKIE:self.owner}, scope={"type":"http"}, state=SimpleNamespace())
        original = rooms.progress_change
        def logout(*args, **kwargs):
            with database.db() as c:
                c.execute("DELETE FROM web_sessions")
            return original(*args, **kwargs)
        with patch.object(rooms,"progress_change",logout), self.assertRaises(HTTPException) as error:
            rooms.invite(self.room,req)
        self.assertEqual(error.exception.status_code,403)
        with database.db() as c:
            self.assertIsNone(c.execute("SELECT room FROM invites WHERE room=?",(self.room,)).fetchone())

    def test_pin_burst_shares_one_worker_and_a_mixed_batch_has_one_winner(self):
        writer = self.enable_writer()
        async def run():
            with patch.object(writer,"_flush",wraps=writer._flush) as flush:
                issued = await asyncio.gather(*(rooms.begin_pairing(self.key) for _ in range(10)))
                self.assertEqual(len(set(issued)),1)
                self.assertEqual(flush.call_count,1)
                pin = issued[0][1]
                self.assertEqual(len(pin),6)
                answers = await asyncio.gather(
                    *(rooms.verify_pairing(self.key,guess) for guess in ("bad",pin,pin,"bad")),
                    return_exceptions=True)
                self.assertEqual(flush.call_count,2)
                self.assertEqual([answers[i].status_code for i in (0,2,3)],[403,410,410])
                return answers[1]
        room,token,previous = asyncio.run(run())
        self.assertEqual(room,self.pairing)
        self.assertEqual(previous,rooms.digest(self.remote))
        with database.db() as c:
            self.assertEqual(c.execute("SELECT remote FROM rooms WHERE id=?",(room,)).fetchone()[0],rooms.digest(token))
            self.assertIsNone(c.execute("SELECT 1 FROM invites WHERE room=?",(room,)).fetchone())

    def test_first_frame_config_requires_live_remote_and_explicit_opt_in(self):
        self.enable_writer()
        client = TestClient(app,base_url=rooms.BASE)
        self.addCleanup(client.close)
        client.cookies.set("ppt_remote_"+self.room,self.remote)
        ws_url = rooms.BASE.replace("https:", "wss:").replace("http:", "ws:")+"/ws/"+self.room+"?role=remote"
        def connect(extra=""):
            return client.websocket_connect(ws_url+extra,headers={"Origin":rooms.BASE})
        expected = client.get("/api/rooms/"+self.room).json()
        with connect() as ws:
            self.assertNotIn("config",ws.receive_json())
        with connect("&bootstrap=1") as ws:
            initial = ws.receive_json()
            self.assertEqual(initial["state"],expected["state"])
            keys = {"room_id","deck_id","title","manifest","role","asset_base"}
            self.assertEqual(initial["config"],{k:expected[k] for k in keys})
            self.assertNotIn("config",ws.receive_json())
        original = rooms.open_socket
        def revoke(ws,room):
            result = original(ws,room)
            with database.db() as c:
                c.execute("UPDATE rooms SET remote=NULL WHERE id=?",(room,))
            return result
        with patch.object(rooms,"open_socket",revoke), connect("&bootstrap=1") as ws:
            with self.assertRaises(WebSocketDisconnect) as stopped:
                ws.receive_json()
        self.assertEqual(stopped.exception.code,4403)

    def test_another_room_responds_while_pairing_transaction_is_suspended(self):
        entered, release = threading.Event(), threading.Event()
        real_pending = rooms.pending
        def slow_pending(conn, key):
            row = real_pending(conn, key)
            entered.set()
            if not release.wait(12):
                raise AssertionError("pairing transaction wasn't released")
            return row
        async def quiet_maintenance():
            await asyncio.Event().wait()
        with patch("catalog.maintenance_loop", quiet_maintenance), patch.object(rooms, "pending",slow_pending), TestClient(app, base_url=rooms.BASE) as client:
            client.cookies.set(database.COOKIE,self.owner)
            ws_base = rooms.BASE.replace("https:", "wss:").replace("http:", "ws:")
            with client.websocket_connect(ws_base+"/ws/"+self.room+"?role=display",headers={"Origin":rooms.BASE}) as ws:
                self.assertEqual(ws.receive_json()["type"],"state")
                with ThreadPoolExecutor(2) as pool:
                    other = pool.submit(client.post, f"/api/join/{self.key}/begin")
                    try:
                        self.assertTrue(entered.wait(6))
                        def ping():
                            ws.send_json({"type":"ping"})
                            while True:
                                msg = ws.receive_json()
                                if msg["type"]=="pong":
                                    return msg
                        self.assertEqual(pool.submit(ping).result(timeout=4)["type"],"pong")
                    finally:
                        release.set()
                    self.assertEqual(other.result(timeout=6).status_code,200)

    def test_inflight_command_checks_credential_after_the_write_lock(self):
        entered = threading.Event()
        real_db = database.db
        @contextmanager
        def observed_db():
            with real_db() as con:
                entered.set()
                yield con
        cmd = {"id":"race-navigation", "type":"set", "base_rev":0, "patch":{"page":1}}
        for role, token in (("remote", self.remote), ("presenter", self.owner)):
            with self.subTest(role=role), ThreadPoolExecutor(1) as pool:
                with real_db() as con:
                    con.execute("BEGIN IMMEDIATE")
                    entered.clear()
                    with patch.object(rooms, "db", observed_db):
                        result=pool.submit(rooms.mutation,self.room,dict(cmd),2,role,rooms.digest(token))
                        self.assertTrue(entered.wait(6))
                        if role=="remote":
                            con.execute("UPDATE rooms SET remote=NULL WHERE id=?", (self.room,))
                        else:
                            con.execute("DELETE FROM web_sessions WHERE token=?", (database.digest(token),))
                with self.assertRaises(HTTPException) as caught:
                    result.result(timeout=6)
                self.assertEqual(caught.exception.status_code,403)
        with real_db() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM room_ops").fetchone()[0],0)
            self.assertEqual(json.loads(con.execute("SELECT state FROM rooms WHERE id=?", (self.room,)).fetchone()[0])["rev"],0)

    def test_late_replacement_only_evicts_the_replaced_token(self):
        class Peer:
            def __init__(self, token):
                self.state=SimpleNamespace(remote_credential=token)
                self.close=AsyncMock()
                self.send_json=AsyncMock()
        old, new = Peer("old"), Peer("new")
        with patch.dict(rooms.clients,{self.room:{old:"remote",new:"remote"}}):
            asyncio.run(rooms.drop_replaced_remote(self.room, "old"))
            self.assertEqual(set(rooms.clients[self.room]),{new})
            old.close.assert_awaited_once_with(4403)
            new.close.assert_not_awaited()

    def create_request(self):
        from starlette.requests import Request
        async def receive():
            return {"type":"http.request", "body":b'{"deck_id":"timing-deck"}', "more_body":False}
        return Request({"type":"http", "headers":[(b"cookie",(database.COOKIE+"="+self.owner).encode())]},receive)

    def test_fifo_waits_for_sqlite_without_competing_writers(self):
        original = rooms.create_room_records
        enqueue = rooms.CreationQueue.submit
        arrivals, attempts, overlapping, sizes = [], [], [], []
        count, first = 0, threading.Event()
        async def observe(queue, record):
            arrivals.append(record[0])
            return await enqueue(queue, record)
        def traced(records, *args):
            nonlocal count
            count += 1
            overlapping.append(count)
            attempts.extend(record[0] for record in records)
            sizes.append(len(records))
            first.set()
            try:
                return original(records,*args)
            finally:
                count -= 1
        async def run():
            with database.db() as external:
                external.execute("BEGIN IMMEDIATE")
                jobs = [asyncio.create_task(rooms.create_room(self.create_request()))]
                self.assertTrue(await asyncio.to_thread(first.wait, 4))
                for order in range(1, 10):
                    jobs.append(asyncio.create_task(rooms.create_room(self.create_request())))
                    async with asyncio.timeout(5):
                        while len(arrivals) < order + 1:
                            await asyncio.sleep(.005)
                async with asyncio.timeout(5):
                    while len(sizes)<2:
                        await asyncio.sleep(.01)
                external.rollback()
            return await asyncio.gather(*jobs)
        with patch.object(rooms.CreationQueue, "submit", observe), patch.object(rooms, "create_room_records", traced), \
             patch.object(rooms,"CREATE_BUSY_MS",25):
            result = asyncio.run(run())
        ids=[item["room_id"] for item in result]
        self.assertEqual(arrivals,ids)
        self.assertEqual(list(dict.fromkeys(attempts)), ids)
        self.assertGreater(max(sizes),1)
        self.assertLessEqual(max(sizes),rooms.ROOM_COMMIT_LIMIT)
        self.assertEqual(len(set(ids)),10)
        self.assertEqual(max(overlapping),1)
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM rooms").fetchone()[0],12)

    def test_cancelled_client_keeps_gate_until_active_writer_finishes(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        original=rooms.create_room_records
        def delayed(*args):
            entered.set()
            try:
                if not release.wait(8):
                    raise AssertionError("writer never released")
                return original(*args)
            finally:
                finished.set()
        async def run():
            first=asyncio.create_task(rooms.create_room(self.create_request()))
            self.assertTrue(await asyncio.to_thread(entered.wait,5))
            try:
                first.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await first
                with self.assertRaises(rooms.RoomStorageBusy):
                    await rooms.create_room(self.create_request())
                self.assertFalse(finished.is_set())
            finally:
                release.set()
            self.assertTrue(await asyncio.to_thread(finished.wait,5))
        with patch.object(rooms,"create_room_records",delayed), patch.object(rooms,"CREATE_WAIT_SECONDS",.2):
            asyncio.run(run())
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM rooms").fetchone()[0],3)

    def test_creation_batch_checks_each_session_and_never_saves_cancelled_waiters(self):
        writer = self.enable_writer()
        credential = rooms.digest(self.owner)
        state = rooms.prepare_room("timing-deck",credential)
        def record(n):
            return (f"new-{n}","timing-deck","revoked" if n==3 else credential,state)
        async def run():
            queue = rooms.CreationQueue()
            with writer.lease(None):
                first = asyncio.create_task(queue.submit(record(0)))
                async with asyncio.timeout(3):
                    while not queue.runner or queue.pending:
                        await asyncio.sleep(.001)
                jobs = [asyncio.create_task(queue.submit(record(n))) for n in range(1,26)]
                await asyncio.sleep(0)
                self.assertEqual(len(queue.pending),25)
                jobs[6].cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await jobs[6]
            results = await asyncio.gather(first,*jobs,return_exceptions=True)
            self.assertEqual(results[3].status_code,401)
            self.assertIsInstance(results[7],asyncio.CancelledError)
            self.assertIsNone(queue.runner)
            return [result["room_id"] for n,result in enumerate(results) if n not in (3,7)]
        expected = [record(n)[0] for n in range(26) if n not in (3,7)]
        with patch.object(rooms,"CREATE_BUSY_MS",2500):
            self.assertEqual(asyncio.run(run()),expected)
        with database.db() as conn:
            actual = [r[0] for r in conn.execute("SELECT id FROM rooms WHERE id LIKE 'new-%' ORDER BY rowid")]
            self.assertEqual(actual,expected)

    def test_creation_queue_keeps_distinct_deadlines_after_busy(self):
        async def run():
            queue = rooms.CreationQueue()
            with patch.object(rooms,"CREATE_WAIT_SECONDS",.08):
                early = asyncio.create_task(queue.submit(("early",)))
                await asyncio.sleep(0)
            late = asyncio.create_task(queue.submit(("late",)))
            with self.assertRaises(rooms.RoomStorageBusy):
                await early
            self.assertEqual(await late,"late")
        attempts = []
        def busy_first(records,budget):
            attempts.append(records)
            if ("early",) in records:
                raise rooms.RoomStorageBusy()
            return [name for name, in records]
        with patch.object(rooms,"create_room_records",busy_first):
            asyncio.run(run())
        self.assertGreaterEqual(len(attempts),2)
        self.assertEqual(attempts[-1],[("late",)])

    def test_busy_http_and_websocket_recover_without_duplicate_effects(self):
        async def quiet():
            await asyncio.Event().wait()
        @contextmanager
        def quick_db():
            with database.db() as conn:
                conn.execute("PRAGMA busy_timeout=20")
                yield conn
        with patch("catalog.maintenance_loop",quiet), patch.object(rooms,"db",quick_db), \
             patch.object(rooms,"PAIR_BUSY_MS",20), patch.object(rooms,"CREATE_BUSY_MS",20), \
             patch.object(rooms,"CREATE_WAIT_SECONDS",.2), TestClient(app,base_url=rooms.BASE) as client:
            client.cookies.set(database.COOKIE,self.owner)
            ws_base=rooms.BASE.replace("https:", "wss:").replace("http:", "ws:")
            with client.websocket_connect(ws_base+"/ws/"+self.room+"?role=display",headers={"Origin":rooms.BASE}) as ws:
                self.assertEqual(ws.receive_json()["type"],"state")
                command={"type":"set","id":"retry-this-page","base_rev":0,"patch":{"page":1}}
                def take(kind):
                    while True:
                        msg=ws.receive_json()
                        if msg["type"]==kind:
                            return msg
                with database.db() as held:
                    held.execute("BEGIN IMMEDIATE")
                    for path, data in (("/api/rooms",{"deck_id":"timing-deck"}),
                                       ("/api/rooms/"+self.room+"/invite",{}),
                                       ("/api/join/"+self.key+"/begin",{}),
                                       ("/api/join/"+self.key+"/verify",{"code":"000000"})):
                        reply=client.post(path,json=data)
                        self.assertEqual(reply.status_code,503)
                        self.assertEqual(reply.headers["retry-after"],"2")
                        self.assertEqual(reply.headers["x-ppt-retry-safe"],"1")
                    ws.send_json(command)
                    self.assertEqual(take("error")["id"],command["id"])
                    self.assertEqual(held.execute("SELECT count(*) FROM rooms").fetchone()[0],2)
                    self.assertEqual(held.execute("SELECT count(*) FROM room_ops").fetchone()[0],0)
                    self.assertEqual(held.execute("SELECT attempts FROM invites").fetchone()[0],0)
                ws.send_json(command)
                self.assertEqual(take("ack")["rev"],1)
                self.assertEqual(client.post("/api/rooms",json={"deck_id":"timing-deck"}).status_code,200)
                self.assertEqual(client.post("/api/join/"+self.key+"/verify",json={"code":"invalid"}).status_code,403)
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM rooms").fetchone()[0],3)
            self.assertEqual(conn.execute("SELECT count(*) FROM room_ops").fetchone()[0],1)
            self.assertEqual(conn.execute("SELECT attempts FROM invites").fetchone()[0],1)

    def test_busy_commit_rolls_back_before_retry_and_late_failure_is_not_retryable(self):
        import sqlite3
        def busy():
            exc=sqlite3.OperationalError("diagnostic contention")
            exc.sqlite_errorcode=sqlite3.SQLITE_BUSY
            return exc
        class FailCommit:
            def __init__(self, conn):
                self.conn=conn
            def __getattr__(self,name):
                return getattr(self.conn,name)
            def commit(self):
                raise busy()
        @contextmanager
        def commit_fails():
            with database.db() as conn:
                yield FailCommit(conn)
        @contextmanager
        def close_fails_after_commit():
            with database.db() as conn:
                yield conn
            raise busy()
        args=("retry-fixed-room","timing-deck",rooms.digest(self.owner),json.dumps(rooms.initial()),30)
        with patch.object(rooms,"db",commit_fails), self.assertRaises(rooms.RoomStorageBusy):
            rooms.create_room_record(*args)
        with database.db() as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM rooms WHERE id=?", (args[0],)).fetchone())
        with patch.object(rooms,"db",close_fails_after_commit), self.assertRaises(sqlite3.OperationalError):
            rooms.create_room_record(*args)
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM rooms WHERE id=?", (args[0],)).fetchone()[0],1)
        with self.assertRaises(sqlite3.OperationalError):
            with rooms.room_write(normal=True) as conn:
                conn.execute("SELECT * FROM nonexistent_fixture_table")

    def test_room_creation_rechecks_session_and_ready_deck_before_writing(self):
        credential=rooms.digest(self.owner)
        state=rooms.prepare_room("timing-deck",credential)
        with database.db() as conn:
            conn.execute("UPDATE decks SET status='processing' WHERE id='timing-deck'")
        with self.assertRaises(HTTPException) as preparing:
            rooms.create_room_record("must-not-be-created","timing-deck",credential,state,30)
        self.assertEqual(preparing.exception.status_code,409)
        with database.db() as conn:
            conn.execute("UPDATE decks SET status='ready' WHERE id='timing-deck'")
            conn.execute("DELETE FROM web_sessions WHERE token=?",(credential,))
        with self.assertRaises(HTTPException) as revoked:
            rooms.create_room_record("must-not-be-created","timing-deck",credential,state,30)
        self.assertEqual(revoked.exception.status_code,401)
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM rooms").fetchone()[0],2)
