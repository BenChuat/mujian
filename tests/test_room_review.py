"""Regression coverage for legacy clients, compact updates, archived notes and return navigation."""
import asyncio
import json
import os
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import admin_overview
import database
import rooms
from app import app


class RoomCompatibility(unittest.TestCase):
    def setUp(self):
        self.disk = TemporaryDirectory()
        self.addCleanup(self.disk.cleanup)
        root = Path(self.disk.name)
        for module, values in ((database, {"DATA":root, "DECKS":root/"decks", "PUBLIC":root/"public"}),
                               (rooms, {"DATA":root})):
            for name, value in values.items():
                override = patch.object(module, name, value)
                override.start()
                self.addCleanup(override.stop)
        with patch.dict(os.environ, {"ADMIN_EMAIL":""}):
            database.init_db()
        rooms.init_rooms()
        self.token = secrets.token_urlsafe(32)
        self.room = "compatibility-room"
        self.client = TestClient(app, base_url=rooms.BASE)
        async def idle():
            await asyncio.Event().wait()
        override = patch("catalog.maintenance_loop", idle)
        override.start()
        self.addCleanup(override.stop)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.client.cookies.set(database.COOKIE, self.token)
        self.state = rooms.initial()
        stroke = {"id":"existing-stroke", "color":"#8674af", "width":.004,
                  "points":[[round(i/1000,4),.25] for i in range(1001)]}
        self.state["ink"] = {"2":[stroke],"3":[{"id":"existing-dot","color":"#108077","width":.005,"points":[[.2,.5]]}]}
        docs = [{"image":f"{i}.png","width":960,"height":540,"hidden":i==1,"notes":"仅演讲者可见"} for i in range(28)]
        render = root/"decks"/"audit-deck"/"render"
        render.mkdir(parents=True)
        (render/"manifest.json").write_text(json.dumps({"slides":docs,"files":[s["image"] for s in docs]}))
        with database.db() as c:
            uid = c.execute("""INSERT INTO users(email,password,role,verified,quota,created_at)
                             VALUES('owner@example.invalid','','user',1,10000000,0)""").lastrowid
            c.execute("INSERT INTO web_sessions VALUES(?,?,?)",(database.digest(self.token),uid,int(time.time())+360))
            c.execute("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                         VALUES('audit-deck',?,'实验<手册>','pdf',100,'ready',0,0)""",(uid,))
            c.execute("INSERT INTO rooms(id,deck_id,owner_id,created,state) VALUES(?,'audit-deck',?,0,?)",
                      (self.room,uid,json.dumps(self.state)))

    def open_ws(self, sync):
        return self.client.websocket_connect(rooms.BASE.replace("https:","wss:").replace("http:","ws:")+"/ws/"+self.room+"?role=display"+sync,
                                             headers={"origin":rooms.BASE})

    def event(self, ws, kind):
        for _ in range(12):
            data = ws.receive_json()
            if data["type"] == kind: return data
        self.fail("Missing "+kind)

    def test_incremental_ink_only_sends_edits_and_replay_gets_a_fresh_snapshot(self):
        with self.open_ws("&sync=compact&ink=edit&pointer=local") as editor, self.open_ws("&sync=compact") as older:
            for ws in (editor,older):
                self.assertEqual(self.event(ws,"state")["state"]["ink"],self.state["ink"])
            stroke={"id":"new-stroke","color":"#22aa44","width":.004,"points":[[.4,.8],[.7,.9]]}
            cmd={"type":"ink","page":2,"id":"new-ink-op","stroke":{**stroke,"extra":"do not forward"}}
            editor.send_json(cmd)
            edit, full = self.event(editor,"state"),self.event(older,"state")
            self.assertEqual(edit["ink_scope"],"edit")
            self.assertEqual(edit["ink_edit"],{"type":"ink","page":2,"stroke":stroke})
            self.assertEqual(edit["ink_count"],2)
            self.assertNotIn("ink_page",edit)
            self.assertLess(len(json.dumps(edit))*10,len(json.dumps(full)))
            self.assertEqual(len(full["ink_page"]["strokes"]),2)
            print("Ink frames in bytes",len(json.dumps(full,separators=(',',':'))),len(json.dumps(edit,separators=(',',':'))))
            for kind,count in (("erase",1),("undo",2),("clear",0)):
                op={"type":kind,"page":2,"id":"edit-op-"+kind}
                if kind=="erase":
                    op["ids"]=[stroke["id"]]
                editor.send_json(op)
                frame=self.event(editor,"state")
                self.assertEqual(frame["ink_count"],count)
                self.assertEqual(frame["ink_edit"],{k:v for k,v in op.items() if k!="id"})
                self.assertEqual(len(self.event(older,"state")["ink_page"]["strokes"]),count)
            editor.send_json(cmd)
            replay=self.event(editor,"state")
            self.assertEqual(replay["state"]["ink"]["2"],[])
            self.assertEqual(replay["state"]["rev"],4)

    def test_local_transient_preview_is_not_echoed_but_reaches_other_peers(self):
        with self.open_ws("&pointer=local") as editor, self.open_ws("") as screen:
            for ws in (editor,screen):
                self.event(ws,"state")
            editor.send_json({"type":"laser","page":0,"x":.22,"y":.36})
            self.assertEqual(self.event(screen,"laser")["x"],.22)
            line=self.state["ink"]["3"][0]
            editor.send_json({"type":"trail","page":0,"stroke":line})
            self.assertEqual(self.event(screen,"trail")["stroke"],line)
            editor.send_json({"type":"ping"})
            while True:
                msg=editor.receive_json()
                self.assertNotIn(msg["type"],("laser","trail"))
                if msg["type"]=="pong":
                    break
            editor.send_json({"type":"trail","page":0,"stroke":line,"released":True})
            self.assertTrue(self.event(editor,"trail")["released"])

    def test_last_display_disconnect_suspends_clock_and_does_not_end_the_room(self):
        with self.open_ws("") as display:
            self.event(display,"state")
            display.send_json({"type":"timer","action":"start","id":"timer-first"})
            self.event(display,"state")
            with self.open_ws("") as second:
                self.assertIsNotNone(self.event(second,"state")["state"]["timing"]["since"])
            display.send_json({"type":"set","patch":{"page":2},"id":"navigate-private"})
            self.assertIsNotNone(self.event(display,"state")["state"]["timing"]["since"])
        with self.open_ws("") as display:
            state=self.event(display,"state")["state"]
            self.assertFalse(state["ended"])
            self.assertIsNone(state["timing"]["since"])
            self.assertTrue(state["timing"]["suspended"])

    def test_mixed_clients_and_reconnect(self):
        with self.open_ws("&sync=compact") as compact, self.open_ws("") as legacy:
            for ws in (compact,legacy):
                self.assertEqual(self.event(ws,"state")["state"]["ink"],self.state["ink"])
            compact.send_json({"type":"set","id":"advance-page-1","patch":{"page":4}})
            nav = self.event(compact,"state")
            full = self.event(legacy,"state")
            self.assertEqual(nav["ink_scope"],"unchanged")
            self.assertNotIn("ink",nav["state"])
            self.assertEqual(full["state"]["ink"],self.state["ink"])
            self.assertEqual(full["state"]["rev"], nav["state"]["rev"])
            def size(frame):
                return len(json.dumps(frame, separators=(",",":"), ensure_ascii=False).encode())
            self.assertLess(size(nav),size(full)//10)
            print("Navigation frame, 1,002 saved points:",size(full),"->",size(nav),"bytes")
            for kind,lines in (("undo",[]),("ink",self.state["ink"]["3"]),("clear",[])):
                cmd={"type":kind,"id":"operation-"+kind,"page":3}
                if kind=="ink": cmd["stroke"]=lines[0]
                compact.send_json(cmd)
                frame=self.event(compact,"state")
                self.assertNotIn("ink",frame["state"])
                self.assertEqual(frame["ink_page"],{"page":3,"strokes":lines})
                self.assertEqual(self.event(legacy,"state")["state"]["ink"]["3"],lines)
            compact.send_json({"type":"clear","id":"operation-clear","page":3})
            self.assertEqual(self.event(compact,"state")["state"]["rev"],4)
            self.event(legacy,"state")
        with self.open_ws("&sync=compact") as rejoined:
            restored=self.event(rejoined,"state")["state"]
            self.assertEqual(restored["page"],4)
            self.assertEqual(restored["ink"]["2"],self.state["ink"]["2"])

    def test_only_valid_two_device_echoes_and_remote_navigation_feed_admin_timings(self):
        monitor = admin_overview.ResponseTimes()
        token = secrets.token_urlsafe(32)
        with database.db() as c:
            c.execute("UPDATE rooms SET remote=? WHERE id=?",(database.digest(token),self.room))
        self.client.cookies.set("ppt_remote_"+self.room,token)
        url = rooms.BASE.replace("https:", "wss:").replace("http:", "ws:")+"/ws/"+self.room
        with patch.object(rooms,"responses",monitor), self.open_ws("&rtt=1") as display, self.client.websocket_connect(
                url+"?role=remote&rtt=1", headers={"origin":rooms.BASE}) as remote:
            for socket in (display,remote):
                self.event(socket,"state")
            for first,second in ((display,remote),(remote,display)):
                first.send_json({"type":"latency_probe","id":"test-probe"})
                request = self.event(second,"latency_probe")
                for key in ("wrong-probe","test-probe","test-probe"):
                    second.send_json({"type":"latency_echo","id":key,"to":request["from"]})
                self.assertEqual(self.event(first,"latency_echo")["scope"],"peer")
            for n,patches in enumerate(({"zoom":2},{"page":2},{"page":3})):
                remote.send_json({"type":"set","patch":patches,"id":f"test-turn-{n}"})
                self.event(remote,"ack")
            remote.send_json({"type":"ping"})
            self.event(remote,"pong")
            snapshot = monitor.snapshot()
            self.assertEqual({k:v["count"] for k,v in snapshot.items()},
                             {"remote":1,"display":1,"navigation":2,"storage":2})
            self.assertNotIn(self.room,json.dumps(snapshot))
            self.assertNotIn(token,json.dumps(snapshot))

    def test_latency_is_per_socket_and_compatible_with_legacy(self):
        monitor = admin_overview.ResponseTimes()
        self.enterContext(patch.object(rooms,"responses",monitor))
        def presenter():
            url = rooms.BASE.replace("https:", "wss:").replace("http:", "ws:")
            return self.client.websocket_connect(url+"/ws/"+self.room+"?role=presenter&rtt=1", headers={"origin":rooms.BASE})

        def drain(socket):
            socket.send_json({"type":"ping"})
            frames = []
            while True:
                frame = socket.receive_json()
                if frame["type"] == "pong":
                    return frames
                frames.append(frame)

        key = "same-probe-both-controllers"
        with self.open_ws("") as legacy, presenter() as first, presenter() as second:
            self.assertNotIn("peer_latency", self.event(legacy,"state"))
            self.assertTrue(self.event(first,"state")["peer_latency"])
            first.send_json({"type":"latency_probe","id":"only-the-server"})
            self.assertEqual(self.event(first,"latency_echo")["scope"], "server")
            with self.open_ws("&rtt=1") as left, self.open_ws("&rtt=1") as right:
                self.event(left,"state")
                self.event(right,"state")
                # The two presenters intentionally reuse an ID. The server binds
                # each probe and response to its originating socket.
                time.sleep(1.05)
                first.send_json({"type":"latency_probe","id":key})
                request1 = self.event(left,"latency_probe")
                self.assertEqual(self.event(right,"latency_probe"),request1)
                second.send_json({"type":"latency_probe","id":key})
                request2 = self.event(left,"latency_probe")
                self.assertEqual(self.event(right,"latency_probe"),request2)
                self.assertNotEqual(request1["from"],request2["from"])
                for socket in (right,left):
                    socket.send_json({"type":"latency_echo","id":key,"to":request2["from"]})
                    drain(socket)
                self.assertEqual([f for f in drain(second) if f["type"]=="latency_echo"],
                                 [{"type":"latency_echo","id":key,"scope":"peer"}])
                self.assertFalse(any(f["type"]=="latency_echo" for f in drain(first)))
                self.assertFalse(any(f["type"].startswith("latency_") for f in drain(legacy)))
                left.send_json({"type":"latency_echo","id":key,"to":request1["from"]})
                self.assertEqual(self.event(first,"latency_echo")["scope"],"peer")
                for socket in (first,second):
                    socket.send_json({"type":"latency_visibility","active":False})
                    self.event(left,"latency_change")
                left.send_json({"type":"latency_probe","id":"hidden-remotes"})
                self.assertEqual(self.event(left,"latency_echo")["scope"], "server")
        self.assertEqual(monitor.snapshot(),{})
        with database.db() as conn:
            final = conn.execute("SELECT state FROM rooms WHERE id=?",(self.room,)).fetchone()
            self.assertEqual(json.loads(final[0]), self.state)

    def test_erase_reconnect_undo_and_archive(self):
        source = self.state["ink"]["3"][0]
        marks = [{**source,"id":f"new-stroke-{i}"} for i in range(3)]
        def edit(ws,kind,op,**fields):
            ws.send_json({"type":kind,"id":op,"page":3,**fields})
            return self.event(ws,"state")
        with self.open_ws("&sync=compact") as ws:
            self.event(ws,"state")
            for mark in marks:
                edit(ws,"ink","add-"+mark["id"],stroke=mark)
            ids = [source["id"],marks[1]["id"],"absent-id"]
            erased = edit(ws,"erase","erase-two-marks",ids=ids)
            self.assertEqual(erased["ink_page"]["strokes"],[marks[0],marks[2]])
            self.assertEqual(erased["ink_edit"],{"type":"erase","page":3,"ids":ids})
            self.assertNotIn("erasures",erased["state"])
            retry = edit(ws,"erase","erase-two-marks",ids=ids)
            self.assertEqual(retry["state"]["rev"],erased["state"]["rev"])
        with self.open_ws("&sync=compact") as ws, self.open_ws("") as monitor:
            snapshot = self.event(monitor,"state")["state"]
            self.event(ws,"state")
            self.assertEqual(snapshot["ink"]["2"],self.state["ink"]["2"])
            self.assertEqual(len(snapshot["erasures"]),1)
            another = {**source,"id":"concurrent-ink"}
            edit(ws,"ink","concurrent-brush",stroke=another)
            self.event(monitor,"state")
            self.assertEqual(edit(ws,"undo","undo-the-new-ink")["ink_page"]["strokes"],[marks[0],marks[2]])
            self.event(monitor,"state")
            self.assertEqual(edit(ws,"undo","undo-the-erasure")["ink_page"]["strokes"],[source,*marks])
            self.assertNotIn("erasures",self.event(monitor,"state")["state"])
            edit(ws,"erase","remove-for-archive",ids=[source["id"]])
            self.event(monitor,"state")
            final = edit(ws,"end","save-this-record")["state"]
            self.assertEqual(final["ink"]["3"],marks)
            self.assertNotIn("erasures",final)

    def test_erase_offline_history_and_bounds(self):
        src = self.state["ink"]["3"][0]
        for i in range(rooms.ERASE_UNDO_LIMIT+1):
            mark = {**src,"id":f"local-mark-{i}"}
            rooms.apply_message(self.state,{"type":"ink","page":3,"stroke":mark},28,"display")
            rooms.apply_message(self.state,{"type":"erase","page":3,"ids":[mark["id"]]},28,"display")
        self.assertEqual(len(self.state["erasures"]),rooms.ERASE_UNDO_LIMIT)
        resumed = rooms.initial()
        rooms.apply_message(resumed,{"type":"restore","state":self.state},28,"display")
        self.assertEqual(resumed["erasures"],self.state["erasures"])
        rooms.apply_message(resumed,{"type":"undo","page":3},28,"remote")
        self.assertEqual(resumed["ink"]["3"][-1]["id"],f"local-mark-{rooms.ERASE_UNDO_LIMIT}")
        rooms.apply_message(resumed,{"type":"clear","page":3},28,"remote")
        self.assertNotIn("erasures",resumed)
        bad = {**self.state,"erasures":[{"page":3,"after":0,"removed":[[4,src]]}]}
        with self.assertRaises(ValueError):
            rooms.apply_message(resumed,{"type":"restore","state":bad},28,"display")
        with self.assertRaises(ValueError):
            rooms.apply_message(resumed,{"type":"erase","page":3,"ids":[None]},28,"remote")

    def test_ink_previews_clear_on_rejection_and_disconnect(self):
        line = {"id":"pen-stroke-01","color":"#227755","width":.004,"points":[[.1,.2],[.8,.2]]}
        preview = {"type":"trail","page":0,"stroke":line,"last":False}
        with self.open_ws("&sync=compact") as viewer, self.open_ws("&sync=compact") as pen:
            for ws in (viewer,pen):
                self.event(ws,"state")
            pen.send_json(preview)
            self.assertEqual(self.event(viewer,"trail"), {**preview, "managed":True})
            pen.send_json({"type":"ink","id":"test-reject-ink","page":0,"stroke":{**line,"color":"invalid"}})
            self.event(pen,"error")
            self.assertEqual(self.event(viewer,"trail"), {**preview, "last":True, "managed":True})
            pen.send_json({**preview, "released":True})
            self.assertEqual(self.event(viewer,"trail"), {**preview, "managed":True, "released":True})
            pen.close()
            self.assertEqual(self.event(viewer,"trail"), {**preview, "last":True, "managed":True})
        with database.db() as c:
            state = c.execute("SELECT state FROM rooms WHERE id=?", (self.room,)).fetchone()[0]
            self.assertEqual(json.loads(state), self.state)

    def test_laser_paths_are_bounded_and_ephemeral(self):
        event = {"type":"laser","page":2,"packet":"laser-packet-01","points":[[.1,.2],[.3,.4],[.5,.3]]}
        with self.open_ws("&sync=compact") as source, self.open_ws("") as screen:
            self.event(source, "state")
            self.event(screen, "info")
            source.send_json(event)
            self.assertEqual(self.event(screen, "laser"), {**event,"x":.5,"y":.3})
            release = {**event, "gesture":"mouse-hold-01", "released":True}
            source.send_json(release)
            self.assertEqual(self.event(screen, "laser"), {**release,"x":.5,"y":.3})
            for malformed in ({"gesture":"!"}, {"gesture":"mouse-hold-01","released":1}):
                source.send_json({**event, **malformed})
                self.assertEqual(self.event(source, "error")["type"], "error")
            for invalid in ([[.5,.5]]*17, [[1.1,0]], [[0]], []):
                source.send_json({**event, "points":invalid})
                self.assertEqual(self.event(source, "error")["type"], "error")
        with database.db() as conn:
            row = conn.execute("SELECT state FROM rooms WHERE id=?", (self.room,)).fetchone()
            self.assertEqual(json.loads(row["state"]), self.state)
            self.assertEqual(conn.execute("SELECT count(*) FROM room_ops WHERE room=?", (self.room,)).fetchone()[0], 0)

    def test_pointer_traffic_and_replacement(self):
        remote_token = secrets.token_urlsafe(32)
        with database.db() as c:
            c.execute("UPDATE rooms SET remote=? WHERE id=?",(rooms.digest(remote_token),self.room))
        self.client.cookies.set("ppt_remote_"+self.room,remote_token)
        with self.client.websocket_connect(rooms.BASE.replace("https:","wss:").replace("http:","ws:")+"/ws/"+self.room+"?role=remote",
                headers={"origin":rooms.BASE}) as ws:
            self.event(ws,"state")
            with patch.object(rooms,"recheck_socket",wraps=rooms.recheck_socket) as lookup:
                for i in range(20):
                    ws.send_json({"type":"laser","page":0,"x":i/20,"y":.5})
                    self.assertEqual(self.event(ws,"laser")["x"],i/20)
                self.assertLess(lookup.call_count, 4)
                print("20 laser movements, database authorization lookups:",lookup.call_count)
            self.client.post(f"/api/rooms/{self.room}/disconnect",json={}).raise_for_status()
            self.assertEqual(self.event(ws,"superseded")["type"],"superseded")

    def test_older_deck_with_all_pages_hidden(self):
        with patch.object(rooms, "manifest", return_value={"slides":[{"hidden":True}]}):
            response = self.client.post("/api/rooms",json={"deck_id":"audit-deck"})
        self.assertEqual(response.status_code,409)
        with database.db() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM rooms").fetchone()[0],1)

    def test_discard_removes_only_the_room_and_revokes_pairing(self):
        with database.db() as conn:
            conn.execute("INSERT INTO invites(hash,room,expires) VALUES('fixture-invite',?,?)",
                         (self.room,int(time.time())+300))
            conn.execute("INSERT INTO room_ops VALUES(?,'fixture-op')",(self.room,))
            conn.execute("UPDATE rooms SET remote=? WHERE id=?",(rooms.digest('remote-fixture'),self.room))
        with self.assertRaises(ValueError):
            rooms.mutation(self.room,{"type":"end","id":"remote-discard","save":False},28,"remote",
                           rooms.digest('remote-fixture'))
        with self.open_ws("&sync=compact") as editor, self.open_ws("") as monitor:
            self.event(editor,"state")
            self.event(monitor,"state")
            editor.send_json({"type":"end","id":"invalid-choice","save":"false"})
            self.event(editor,"error")
            editor.send_json({"type":"end","id":"discard-room","save":False})
            for peer in (editor,monitor):
                state=self.event(peer,"state")["state"]
                self.assertTrue(state["ended"] and state["discarded"])
                self.assertEqual(state["ink"],{})
                self.assertNotIn("timing",state)
        with database.db() as conn:
            for table,field in (("rooms","id"),("room_ops","room"),("invites","room")):
                self.assertIsNone(conn.execute(f"SELECT 1 FROM {table} WHERE {field}=?",(self.room,)).fetchone())
            self.assertIsNotNone(conn.execute("SELECT 1 FROM decks WHERE id='audit-deck'").fetchone())
        self.assertNotIn(self.room,self.client.get("/history/audit-deck").text)
        for path in ("/api/rooms/","/archive/"):
            self.assertEqual(self.client.get(path+self.room).status_code,404)
        with self.assertRaises(ValueError):
            rooms.mutation(self.room,{"type":"restore","id":"stale-restore","state":self.state},28,"display")

    def test_archive_and_private_navigation(self):
        path="/archive/"+self.room
        res=self.client.get(path+"?view=marked")
        self.assertEqual(res.status_code,200)
        self.assertEqual(res.text.count("<figure "),2)
        self.assertIn('<circle cx="192.0" cy="270.0" r="2.4"',res.text)
        self.assertNotIn("仅演讲者可见",res.text)
        self.assertIn("实验&lt;手册&gt;",res.text)
        self.assertEqual(self.client.get(path).text.count("<figure "),12)
        self.assertEqual(self.client.get(path+"?page=3").text.count("<figure "),3)
        self.client.cookies.clear()
        # Private archive read by someone without a session or room token.
        self.assertEqual(self.client.get(path).status_code,401)
        resp=self.client.get("/history/audit-deck?page=2",headers={"accept":"text/html"},follow_redirects=False)
        self.assertEqual(resp.status_code,303)
        self.assertEqual(resp.headers["location"],"/login?next=%2Fhistory%2Faudit-deck%3Fpage%3D2")


if __name__=="__main__":
    unittest.main()
