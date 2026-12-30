"""Private library queries stay scoped, version-aware and resumable."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.requests import Request
from fastapi.testclient import TestClient

import catalog
import database
import rooms
from app import app
from deploy import poster_hints


class LibraryReview(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for module in (catalog, database):
            self.enterContext(patch.multiple(module, DATA=root, DECKS=root/"decks", PUBLIC=root/"public"))
        self.enterContext(patch.object(rooms, "DATA", root))
        self.enterContext(patch.dict(os.environ, {"ADMIN_EMAIL": ""}))
        database.init_db()
        rooms.init_rooms()
        self.now = int(time.time())
        self.enterContext(patch.object(catalog, "now", return_value=self.now))
        with database.db() as c:
            c.executemany("""INSERT INTO users(id,email,password,verified,quota,created_at)
                             VALUES(?,?,'fixture',1,1000000,1)""",
                          [(i,f"member{i}@example.invalid") for i in (1,2)])
            c.execute("INSERT INTO web_sessions VALUES(?,1,?)",(database.digest("owner"),self.now+300))
        self.first, self.other = "1"*32, "2"*32
        self.deck(self.first,"First",created=2)
        self.deck(self.other,"Not mine",owner=2)
        self.request = Request({"type":"http","method":"GET","path":"/library","query_string":b"",
                                "scheme":"http","server":("localhost",80),
                                "headers":[(b"cookie",(database.COOKIE+"=owner").encode())]})

    def deck(self, ident, title, owner=1, status="ready", family="", created=1):
        with database.db() as c:
            c.execute("""INSERT INTO decks(id,owner_id,title,size,ext,status,created_at,updated_at,family)
                         VALUES(?,?,?,20,'pdf',?,?,1,?)""",(ident,owner,title,status,created,family))
        directory = database.DECKS / ident / "render"
        directory.mkdir(parents=True)
        slides = [{"image":f"{n}.png","hidden":n==1} for n in range(4)]
        (directory/"manifest.json").write_text(json.dumps({"slides":slides}))

    def room(self, ident, *, deck=None, owner=1, age=30, ended=None, page=2):
        state = rooms.initial()
        state.update(page=page,timing={"since":(self.now-13*3600)*1000})
        with database.db() as c:
            c.execute("""INSERT INTO rooms(id,deck_id,owner_id,created,ended,state)
                         VALUES(?,?,?,?,?,?)""",(ident,deck or self.first,owner,self.now-age,ended,json.dumps(state)))

    def list_context(self, **query):
        with patch.object(catalog,"page",side_effect=lambda *a,**kw: kw):
            return catalog.library(self.request,**query)

    def test_recent_private_room_uses_visible_position_only(self):
        self.room("mine")
        self.room("foreign",deck=self.other,owner=2,age=0)
        recent = self.list_context()["resume"]
        self.assertEqual((recent["id"], recent["position"], recent["total"]), ("mine",2,3))
        self.assertTrue(recent["long_run"])
        self.assertIsNone(self.list_context(q="First")["resume"])
        self.assertIsNone(self.list_context(status="ready")["resume"])
        self.assertNotIn("foreign",catalog.library(self.request).body.decode())
        self.room("finished",age=0,ended=self.now)
        self.assertIsNone(self.list_context()["resume"])

    def test_expired_missing_and_hidden_positions_not_resumable(self):
        self.room("old",age=7*86400+1)
        self.assertIsNone(self.list_context()["resume"])
        self.room("hidden",page=1)
        self.assertIsNone(self.list_context()["resume"])
        self.room("out-of-range",page=33)
        self.assertIsNone(self.list_context()["resume"])
        self.room("missing")
        (database.DECKS/self.first/"render"/"manifest.json").unlink()
        self.assertIsNone(self.list_context()["resume"])

    def test_filter_after_latest_version_and_owner_scope(self):
        self.deck("3"*32,"New",family=self.first,status="queued",created=3)
        self.deck("4"*32,"Awaiting",status="processing")
        self.deck("5"*32,"Broken",status="failed")
        self.deck("6"*32,"Open")
        with database.db() as c:
            c.execute("INSERT INTO publications(id,deck_id,title,state,pages,created_at) VALUES(?,?,'Open','approved',3,1)",
                      ("a"*32,"6"*32))
        for key, expected in (("busy",{"New","Awaiting"}),("failed",{"Broken"}),
                              ("approved",{"Open"}),("ready",{"Open"}),("all",{"Open","New","Awaiting","Broken"})):
            with self.subTest(key=key):
                data = self.list_context(status=key)
                self.assertEqual({d["title"] for d in data["decks"]},expected)
                self.assertEqual(data["matched"],len(expected))
                self.assertEqual(data["usage"],100)
        self.assertEqual(self.list_context(q="first")["matched"],0)
        self.assertEqual(self.list_context(status="bad")["status_filter"],"all")
        self.assertEqual(self.list_context(q=" awAIT ",status="busy")["matched"],1)

    def test_paging_counts_only_latest_owned_rows(self):
        with patch.object(catalog,"PAGE_SIZE",2):
            for i in (3,4):
                self.deck(str(i)*32,"Page",created=3)
            first, second = self.list_context(p=0),self.list_context(p=2)
            self.assertEqual((first["matched"],len(first["decks"]),first["has_more"]),(3,2,True))
            self.assertEqual((second["matched"],len(second["decks"]),second["has_more"]),(3,1,False))
            self.assertEqual(second["decks"][0]["id"],self.first)
            self.assertNotIn("Not mine",catalog.library(self.request,p=2).body.decode())

    def test_legacy_static_hint_is_bound_to_the_immutable_manifest(self):
        folder = database.DECKS/self.first/"render"
        path = folder/"manifest.json"
        raw = path.read_bytes()
        doc = json.loads(raw)
        doc.update(dynamic="deck.pptx",files=["deck.pptx","1.png"],
                   total_bytes=1100,file_sizes={"deck.pptx":1000,"1.png":100})
        path.write_text(json.dumps(doc))
        (folder/"deck.pptx").write_bytes(b"x"*1000)
        before = path.read_bytes()
        hint = poster_hints.stamp(folder)
        poster_hints.install({self.first:hint})
        self.assertFalse((folder/".poster-only").exists())
        poster_hints.install({self.first:[*hint[:-1],33]},apply=True)
        self.assertFalse((folder/".poster-only").exists())
        poster_hints.install({self.first:hint},apply=True)
        self.assertEqual(path.read_bytes(),before)
        played = rooms.playback_manifest({"deck_id":self.first})
        self.assertIsNone(played["dynamic"])
        self.assertEqual((played["files"],played["file_sizes"],played["total_bytes"]),(["1.png"],{"1.png":100},100))
        metadata, allowed = database.read_render(path)
        self.assertIn("deck.pptx",allowed)
        self.assertEqual(metadata["dynamic"],"deck.pptx")
        path.write_bytes(before+b" ")
        self.assertEqual(rooms.playback_manifest({"deck_id":self.first})["dynamic"],"deck.pptx")

    def test_static_optimization_requires_a_positive_decision_and_no_media_or_steps(self):
        for slide in ({"steps":1},{"media":2},{"staticOnly":True},{}):
            doc = {"dynamic":"deck.pptx","slides":[slide],"poster_only":True}
            with patch.object(rooms,"manifest",return_value=doc):
                self.assertEqual(rooms.playback_manifest({})["dynamic"],"deck.pptx" if slide else None)
                doc.pop("poster_only")
                self.assertIs(rooms.playback_manifest({}),doc)

    def test_content_cache_excludes_accounts_and_offline_player(self):
        client = TestClient(app,base_url=catalog.BASE)
        self.addCleanup(client.close)
        client.cookies.set(database.COOKIE,"owner")
        page = client.get("/library")
        url = catalog.static_url("workspace.css")
        self.assertIn(url,page.text)
        self.assertIn("no-store",page.headers["cache-control"])
        sheet = client.get(url)
        self.assertEqual(sheet.status_code,200)
        self.assertIn("immutable",sheet.headers["cache-control"])
        cached = client.get(url,headers={"if-none-match":sheet.headers["etag"]})
        self.assertEqual(cached.status_code,304)
        for path in ("/static/workspace.css?v=old","/static/player.js","/sw.js"):
            self.assertEqual(client.get(path).headers["cache-control"],"no-cache")
        self.assertIn("no-store",client.get("/api/decks/"+self.first+"/status").headers["cache-control"])
