"""Uploads must leave the web loop and the shared room writer available."""
import json
import os
import secrets
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect

import catalog
import database
import rooms


class UploadScheduling(unittest.TestCase):
    pdf = b"%PDF-1.4\nfixture"

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        paths = {"DATA":self.root, "DECKS":self.root/"decks", "PUBLIC":self.root/"public"}
        for module in (catalog,database):
            for name,value in paths.items():
                self.enterContext(patch.object(module,name,value))
        self.enterContext(patch.object(rooms,"DATA",self.root))
        self.enterContext(patch.dict(os.environ,{"ADMIN_EMAIL":""}))
        database.init_db()
        rooms.init_rooms()
        token = secrets.token_urlsafe(20)
        self.room = "upload-scheduling"
        deck = "room-deck"
        ts = int(time.time())
        with database.db() as c:
            c.execute("INSERT INTO users(id,email,password,verified,quota,created_at) VALUES(1,'test@example.invalid','x',1,100000,?)",(ts,))
            c.execute("INSERT INTO web_sessions VALUES(?,1,?)",(database.digest(token),ts+3600))
            c.execute("INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at) VALUES(?,1,'existing','pdf',1,'ready',?,?)",(deck,ts,ts))
            c.execute("INSERT INTO rooms(id,deck_id,owner_id,created,state) VALUES(?,?,1,?,?)",(self.room,deck,ts,json.dumps(rooms.initial())))
        render = self.root/"decks"/deck/"render"
        render.mkdir(parents=True)
        (render/"manifest.json").write_text(json.dumps({"slides":[{"image":"1.png"},{"image":"2.png"}]}))
        app = FastAPI()
        app.include_router(catalog.router)
        app.include_router(rooms.router)
        self.client = self.enterContext(TestClient(app,base_url=rooms.BASE))
        self.client.cookies.set(database.COOKIE,token)

    def upload(self, payload=None):
        raw=self.pdf if payload is None else payload
        return self.client.post("/api/decks",params={"filename":"talk.pdf","size":len(raw)},content=raw)

    def assert_can_navigate(self, slow_context, entered, release):
        url=rooms.BASE.replace("https:", "wss:").replace("http:", "ws:")+"/ws/"+self.room+"?role=display"
        with self.client.websocket_connect(url,headers={"origin":rooms.BASE}) as ws:
            self.assertEqual(ws.receive_json()["type"],"state")
            def navigate():
                ws.send_json({"type":"set","id":"other-room-advance","patch":{"page":1}})
                while True:
                    msg=ws.receive_json()
                    if msg["type"]=="state":
                        return msg["state"]["page"]
            with slow_context, ThreadPoolExecutor(2) as pool:
                upload=pool.submit(self.upload)
                try:
                    # Assert ordering, independent of the speed of the backing filesystem.
                    self.assertTrue(entered.wait(30))
                    self.assertEqual(pool.submit(navigate).result(timeout=20),1)
                finally:
                    release.set()
                self.assertEqual(upload.result(timeout=40).status_code,200)

    def test_capacity_scan_does_not_stall_navigation(self):
        entered,release=threading.Event(),threading.Event()
        def slow_scan(root, reservations):
            entered.set()
            self.assertTrue(release.wait(45))
            return 1,0
        self.assert_can_navigate(patch.object(catalog,"storage_totals",slow_scan),entered,release)

    def test_promotion_wait_does_not_stall_navigation(self):
        entered,release=threading.Event(),threading.Event()
        real_rename=Path.rename
        def delayed_rename(source,target):
            if source.parent.name==".uploads":
                entered.set()
                self.assertTrue(release.wait(45))
            return real_rename(source,target)
        self.assert_can_navigate(patch.object(Path,"rename",delayed_rename),entered,release)

    def test_concurrent_reservations_do_not_overbook(self):
        # Put variable-size SQLite files outside the measured tree. Use the
        # actual single-pass scanner: separate walks for used and pending bytes
        # can see the same upload before and after its last chunk is written.
        volume = self.root/"quota-volume"
        (volume/"decks").mkdir(parents=True)
        self.enterContext(patch.multiple(catalog,DATA=volume,DECKS=volume/"decks",PUBLIC=volume/"public"))
        for quota in ("personal","site"):
            with self.subTest(quota=quota):
                with database.db() as c:
                    c.execute("UPDATE users SET quota=? WHERE id=1",(1+len(self.pdf) if quota=="personal" else 100000,))
                with patch.object(catalog,"SITE_QUOTA",len(self.pdf) if quota=="site" else 100000):
                    with ThreadPoolExecutor(2) as pool:
                        a,b=[pool.submit(self.upload) for _ in range(2)]
                        responses=[f.result(timeout=60) for f in (a,b)]
                    self.assertEqual(sorted(r.status_code for r in responses),[200,413 if quota=="personal" else 507])
                winner=next(r.json()["id"] for r in responses if r.status_code==200)
                self.assertEqual((volume/"decks"/winner/"original.pdf").read_bytes(),self.pdf)
                self.assertEqual(catalog.storage_totals(volume),(len(self.pdf),0))
                with database.db() as c:
                    self.assertEqual(c.execute("SELECT count(*) FROM upload_reservations").fetchone()[0],0)
                    c.execute("DELETE FROM decks WHERE id=?",(winner,))
                catalog.cleanup_dirs((volume/"decks"/winner,))

    def test_failed_transfer_promotion_and_lost_response(self):
        interrupted=self.client.post("/api/decks",params={"filename":"partial.pdf","size":len(self.pdf)+1},
                                     content=iter([self.pdf]))
        self.assertEqual(interrupted.status_code,400)
        self.assertEqual(self.upload(b"not-a-pdf").status_code,422)
        real_finish=catalog.finish_upload
        def revoked(user,*args):
            with database.db() as c:
                c.execute("UPDATE users SET disabled=1 WHERE id=?",(user["id"],))
            return real_finish(user,*args)
        with patch.object(catalog,"finish_upload",revoked):
            self.assertEqual(self.upload().status_code,409)
        self.assertEqual(list((self.root/".uploads").iterdir()),[])
        self.assertEqual([p.name for p in (self.root/"decks").iterdir()],["room-deck"])
        with database.db() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM upload_reservations").fetchone()[0],0)
            c.execute("UPDATE users SET disabled=0 WHERE id=1")
        def lost_response(*args):
            real_finish(*args)
            raise ClientDisconnect()
        with patch.object(catalog,"finish_upload",lost_response):
            self.assertEqual(self.upload().status_code,400)
        with database.db() as c:
            row=c.execute("SELECT id FROM decks WHERE status='queued'").fetchone()
            self.assertEqual(c.execute("SELECT count(*) FROM upload_reservations").fetchone()[0],0)
        self.assertEqual((self.root/"decks"/row["id"]/"original.pdf").read_bytes(),self.pdf)


if __name__=="__main__":
    unittest.main()
