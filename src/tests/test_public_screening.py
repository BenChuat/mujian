"""Access control, ephemeral sessions, withdrawal and public-only PPTX contents."""
import asyncio
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from fastapi.testclient import TestClient

from app import app
import catalog
import database
import rooms


class PublicScreening(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for mod in (catalog, database):
            self.enterContext(patch.multiple(mod, DATA=root, PUBLIC=root/"public", DECKS=root/"decks"))
        self.enterContext(patch.object(rooms, "DATA",root))
        self.enterContext(patch.dict(os.environ, {"ADMIN_EMAIL":""}))
        database.init_db()
        rooms.init_rooms()
        self.ident = "a"*32
        self.api = "/api/gallery/"+self.ident
        self.download = self.api + "/public.pptx"
        self.client = TestClient(app,base_url=rooms.BASE)
        self.other = TestClient(app,base_url=rooms.BASE)
        folder = database.PUBLIC/self.ident
        folder.mkdir()
        for n in (1,2):
            (folder/f"{n}.png").write_bytes(f"reviewed page {n}".encode())
        (folder/"3.png").write_bytes(b"unapproved page")
        (folder/"private.pptx").write_bytes(b"private notes")
        with database.db() as c:
            for uid,token in enumerate(("author","reader"),1):
                c.execute("""INSERT INTO users(id,email,password,verified,quota,created_at)
                    VALUES(?,?,'',1,100000,0)""",(uid,token+"@example.invalid"))
                c.execute("INSERT INTO web_sessions VALUES(?,?,?)",(database.digest(token),uid,time.time()+600))
            c.execute("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                         VALUES('private-deck',1,'private name','pptx',123,'ready',1,1)""")
            c.execute("""INSERT INTO publications(id,deck_id,title,state,pages,created_at)
                         VALUES(?,'private-deck','测试','approved',2,0)""",(self.ident,))
        self.addCleanup(self.cleanup_store)

    def cleanup_store(self):
        with rooms.public_lock:
            if rooms.public_store is not None:
                rooms.public_store.close()
                rooms.public_store = None

    def start(self, client):
        res = client.post(self.api+"/rooms")
        self.assertEqual(res.status_code,200,res.text)
        return res.json()["room_id"]

    def test_public_counter_uses_the_writer_and_keeps_its_limit(self):
        writer = rooms.ProgressWriter(database.DATA/"platform.db")
        self.addCleanup(writer.close)
        with (patch.object(rooms, "progress_writer", writer),
              patch.object(rooms, "room_wal_dirty", threading.Event()),
              patch.object(catalog, "client_ip", return_value="192.0.2.1"),
              patch.object(catalog, "limit", side_effect=AssertionError("second writer"))):
            key = database.digest("public-show:192.0.2.1")
            with database.db() as c:
                c.execute("INSERT INTO auth_limits VALUES(?,?,?)", (key,59,int(time.time())+60))
            self.assertTrue(self.start(self.client).startswith("pub_"))
            response = self.other.post(self.api+"/rooms")
            self.assertEqual(response.status_code,429)
            self.assertGreater(int(response.headers["Retry-After"]),0)
            with database.db() as c:
                self.assertEqual(c.execute("SELECT count FROM auth_limits WHERE key=?",(key,)).fetchone()[0],60)
                self.assertFalse(c.execute("SELECT 1 FROM rooms").fetchone())
            with patch.object(writer,"submit_async",side_effect=rooms.RoomStorageBusy()):
                response = self.client.post(self.api+"/rooms")
                self.assertEqual(response.status_code,503)
                self.assertEqual(response.headers["X-PPT-Retry-Safe"],"1")

    def test_guest_and_member_download(self):
        for method in (self.client.head,self.client.get):
            self.assertEqual(method(self.download).status_code,401)
        self.client.cookies.set(database.COOKIE,"reader")
        self.assertEqual(self.client.head(self.download).status_code,204)
        res=self.client.get(self.download)
        self.assertEqual(res.status_code,200)
        self.assertIn(".pptx",res.headers["content-disposition"])
        self.assertIn("no-store",res.headers["cache-control"])
        with ZipFile(io.BytesIO(res.content)) as z:
            self.assertIsNone(z.testzip())
            media = [name for name in z.namelist() if name.startswith("ppt/media/")]
            self.assertEqual([z.read(name) for name in media],[b"reviewed page 1",b"reviewed page 2"])
            for name in z.namelist():
                if name not in media:
                    ElementTree.fromstring(z.read(name))
                    self.assertNotIn("notesSlides",name)
        for path in ("original","offline-package"):
            self.assertEqual(self.client.get("/api/decks/private-deck/"+path).status_code,404)
        self.client.cookies.clear()
        self.assertEqual(self.client.get(self.download).status_code,401)

    def test_publication_notes_are_opt_in_reviewed_and_numbered_by_visible_page(self):
        deck = "b"*32
        api = f"/api/decks/{deck}"
        with database.db() as c:
            c.execute("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                         VALUES(?,1,'讲稿','pptx',123,'ready',1,1)""",(deck,))
        folder = database.DECKS/deck/"render"
        folder.mkdir(parents=True)
        first = "开场 & <script>\n介绍"
        slides = []
        (folder/"thumbs").mkdir()
        for n, text in enumerate([first, "隐藏页私密备注", "  ", "结束语"],1):
            (folder/f"{n}.png").write_bytes(f"slide-{n}".encode())
            (folder/"thumbs"/f"{n}.webp").write_bytes(f"thumb-{n}".encode())
            slides.append({"image":f"{n}.png","thumb":f"thumbs/{n}.webp", "hidden":n==2, "notes":text,
                           "width":1000+n,"height":700+n})
        manifest = folder/"manifest.json"
        manifest.write_text(json.dumps({"slides":slides}))
        self.other.cookies.set(database.COOKIE,"author")
        for invalid in ("false",1):
            self.assertEqual(self.other.post(api+"/publish",json={"include_notes":invalid}).status_code,422)
        res = self.other.post(api+"/publish",json={"include_notes":True, "notes":"不应采信"})
        self.assertEqual(res.status_code,200,res.text)
        with database.db() as c:
            pub = c.execute("SELECT id FROM publications WHERE deck_id=?",(deck,)).fetchone()[0]
            self.assertEqual(database.public_sizes(c,pub,3),[(1001,701),(1003,703),(1004,704)])
            self.assertIsNone(database.public_sizes(c,pub,4))
        path = "/gallery/"+pub
        public = "/api"+path
        self.assertEqual(database.publication_notes(pub),{1:first,3:"结束语"})
        self.assertEqual(self.client.get(path).status_code,404)
        self.assertEqual(self.client.post(public+"/rooms").status_code,404)
        self.assertEqual(self.other.get(public+"/public.pptx").status_code,404)
        review = self.other.get(path).text
        self.assertEqual(self.client.get(path+"/pages/2.png?thumbnail=1").status_code,404)
        self.assertEqual(self.other.get(api+"/preview/3?thumbnail=1").content,b"thumb-3")
        self.assertEqual(self.client.get(api+"/preview/3?thumbnail=1").status_code,401)
        self.assertIn("开场 &amp; &lt;script&gt;",review)
        self.assertNotIn("隐藏页私密备注",review)
        slides[0]["notes"]="后来修改的私人备注"
        manifest.write_text(json.dumps({"slides":slides}))
        with database.db() as c:
            c.execute("UPDATE publications SET state='approved' WHERE id=?",(pub,))
        preview = self.client.get(path).text.split('class="viewer-data">',1)[1].split('</script>',1)[0]
        self.assertEqual([s["notes"] for s in json.loads(preview)],[first,"","结束语"])
        url = "/api/rooms/"+self.client.post(public+"/rooms").json()["room_id"]
        with patch.object(rooms,"slide_geometry",side_effect=AssertionError("reread a reviewed PNG header")):
            doc = self.client.get(url).json()["manifest"]
        self.assertEqual([(s["width"],s["height"]) for s in doc["slides"]],[(1001,701),(1003,703),(1004,704)])
        self.assertEqual([s["notes"] for s in doc["slides"]],[first,"","结束语"])
        assets = self.client.get(url).json()["asset_base"]
        self.assertEqual([s["thumb"] for s in doc["slides"]],["cover.webp","2.webp","3.webp"])
        for i,original in enumerate((1,3,4)):
            thumb=assets+doc["slides"][i]["thumb"]
            self.assertEqual(self.client.get(thumb).content,f"thumb-{original}".encode())
            self.assertEqual(self.client.get(f"{path}/pages/{i+1}.png?thumbnail=1").content,f"thumb-{original}".encode())
        self.assertEqual(self.client.get(assets+"thumbs/2.webp").status_code,404)
        self.assertEqual(self.client.get(assets+"4.webp").status_code,404)
        self.assertEqual(self.client.get(path+"/pages/4.png?thumbnail=1").status_code,404)
        self.assertEqual(self.client.get(public+"/public.pptx").status_code,401)
        self.other.cookies.set(database.COOKIE,"reader")
        download = self.other.get(public+"/public.pptx")
        with ZipFile(io.BytesIO(download.content)) as z:
            self.assertEqual(z.read("ppt/media/2.png"),b"slide-3")
            self.assertNotIn("ppt/notesSlides/notesSlide2.xml",z.namelist())
            for n, text in ((1,first),(3,"结束语")):
                name = f"notesSlide{n}.xml"
                root = ElementTree.fromstring(z.read("ppt/notesSlides/"+name))
                self.assertEqual("\n".join(t.text for t in root.findall(".//{*}t")),text)
                self.assertIn(name.encode(),z.read(f"ppt/slides/_rels/slide{n}.xml.rels"))
                self.assertIn(f"slide{n}.xml".encode(),z.read(f"ppt/notesSlides/_rels/{name}.rels"))
        self.other.cookies.set(database.COOKIE,"author")
        self.assertEqual(self.other.post(api+"/withdraw").status_code,200)
        self.assertEqual(database.publication_notes(pub),{})
        with database.db() as c:
            self.assertIsNone(database.public_sizes(c,pub,3))
        self.assertEqual(self.client.get(url).status_code,404)
        self.assertEqual(self.other.get(public+"/public.pptx").status_code,404)
        # Old clients and fresh submissions default to a new image-only snapshot.
        self.assertEqual(self.other.post(api+"/publish").status_code,200)
        with database.db() as c:
            new = c.execute("SELECT id FROM publications WHERE deck_id=?",(deck,)).fetchone()[0]
            c.execute("UPDATE publications SET state='approved' WHERE id=?",(new,))
        self.assertNotEqual(new,pub)
        self.assertEqual(database.publication_notes(new),{})
        self.assertNotIn("data-public-notes",self.client.get("/gallery/"+new).text)
        public = "/api/gallery/"+new
        url = "/api/rooms/"+self.client.post(public+"/rooms").json()["room_id"]
        self.assertTrue(all("notes" not in s for s in self.client.get(url).json()["manifest"]["slides"]))
        with ZipFile(io.BytesIO(self.other.get(public+"/public.pptx").content)) as z:
            self.assertFalse(any(name.startswith("ppt/notes") for name in z.namelist()))

    def test_old_or_damaged_size_index_falls_back_only_to_numbered_public_pages(self):
        import struct
        directory = database.PUBLIC/self.ident
        for n in (1,2):
            (directory/f"{n}.png").write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"+struct.pack(">II",800+n,600+n))
        (directory/"cover.webp").symlink_to(directory/"private.pptx")
        (directory/"3.webp").write_bytes(b"unapproved")
        with database.db() as c:
            self.assertFalse(database.save_public_sizes(c, self.ident, [(1,2)]))
            self.assertFalse(database.save_public_sizes(c, self.ident, [(None,2),(1,2)]))
        url = "/api/rooms/"+self.start(self.client)
        for blob in (None,b"short",bytes(16)):
            if blob is not None:
                with database.db() as c:
                    c.execute("INSERT OR REPLACE INTO publication_sizes VALUES(?,?)",(self.ident,blob))
            rooms.public_manifest.cache_clear()
            info=self.client.get(url).json()
            self.assertEqual(info["manifest"]["slides"],
                             [{"image":f"{n}.png","width":800+n,"height":600+n} for n in (1,2)])
            for name in ("cover.webp","3.webp","3.png","private.pptx"):
                self.assertEqual(self.client.get(info["asset_base"]+name).status_code,404)

    def test_display_credential_and_pairing(self):
        room = self.start(self.client)
        url = "/api/rooms/"+room
        info = self.client.get(url).json()
        self.assertEqual(info["role"],"display")
        self.assertNotIn("deck_id",info)
        self.assertEqual(info["title"],"测试")
        self.assertEqual([s["image"] for s in info["manifest"]["slides"]],["1.png","2.png"])
        self.assertEqual(self.client.get(info["asset_base"]+"1.png").content,b"reviewed page 1")
        for path in ("3.png","private.pptx","manifest.json"):
            self.assertEqual(self.client.get(info["asset_base"]+path).status_code,404)
        self.other.cookies.set(database.COOKIE,"author")
        self.assertEqual(self.other.get(url).status_code,403)
        self.assertEqual(self.other.get(info["asset_base"]+"1.png").status_code,403)
        self.assertEqual(self.other.post(url+"/invite").status_code,403)
        self.other.cookies.clear()
        invite = self.client.post(url+"/invite").json()["url"].split("/")[-1]
        _,pin=asyncio.run(rooms.begin_pairing(invite))
        verify="/api/join/"+invite+"/verify"
        self.assertEqual(self.other.post(verify,json={"code":"wrong"}).status_code,403)
        self.assertEqual(self.other.post(verify,json={"code":pin}).status_code,200)
        self.assertEqual(self.other.post(verify,json={"code":pin}).status_code,410)
        self.assertEqual(self.other.get(url).json()["role"],"remote")
        self.assertEqual(self.other.post(url+"/invite").status_code,403)
        self.assertEqual(self.client.post(url+"/disconnect").status_code,200)
        self.assertEqual(self.other.get(url).status_code,403)

    def test_remote_bootstrap_contains_only_reviewed_public_content(self):
        writer = rooms.ProgressWriter(database.DATA/"platform.db")
        self.addCleanup(writer.close)
        with patch.object(rooms,"progress_writer",writer):
            room = self.start(self.client)
            url = "/api/rooms/"+room
            invite = self.client.post(url+"/invite").json()["url"].split("/")[-1]
            _,pin = asyncio.run(rooms.begin_pairing(invite))
            reply = self.other.post("/api/join/"+invite+"/verify",json={"code":pin})
            self.assertTrue(reply.json()["socket_config"])
            expected = self.other.get(url).json()
            base = rooms.BASE.replace("https:", "wss:").replace("http:", "ws:")
            with self.other.websocket_connect(base+"/ws/"+room+"?role=remote&bootstrap=1",
                                              headers={"Origin":rooms.BASE}) as ws:
                config = ws.receive_json()["config"]
            self.assertEqual(config["manifest"],expected["manifest"])
            self.assertEqual(config["publication_id"],self.ident)
            self.assertNotIn("deck_id",config)
            self.assertNotIn("private",json.dumps(config))
            self.assertNotIn("notes",json.dumps(config["manifest"]))
            self.assertIsNone(writer.conn)
            self.assertIsNone(writer.last_pairing)

    def test_isolation_and_forced_discard(self):
        self.other.cookies.set(database.COOKIE,"reader")
        for browser, command in ((self.client,{"type":"end","save":True}),
                                 (self.other,{"type":"restore","state":{"ended":True}})):
            room = self.start(browser)
            url = "/api/rooms/"+room
            display = rooms.digest(browser.cookies[rooms.DISPLAY_COOKIE])
            rooms.mutation(room,{"type":"set","id":"public-navigation","patch":{"page":1}},2,"display",display)
            self.assertEqual(browser.get(url).json()["state"]["page"],1)
            second=self.start(browser)
            self.assertEqual(browser.get("/api/rooms/"+second).json()["state"]["page"],0)
            self.assertEqual(browser.get(url+"/export.pdf").status_code,404)
            self.assertEqual(browser.get("/archive/"+room).status_code,404)
            browser.post(url+"/invite")
            end = rooms.mutation(room,{"id":"force-record",**command},2,"display",display)
            self.assertTrue(end["discarded"])
            self.assertEqual(browser.get(url).status_code,404)
            with rooms.room_connection(room) as c:
                for table in ("invites","room_ops"):
                    self.assertIsNone(c.execute(f"SELECT 1 FROM {table} WHERE room=?",(room,)).fetchone())
            with database.db() as c:
                for table in ("rooms","invites","room_ops"):
                    self.assertIsNone(c.execute(f"SELECT 1 FROM {table}").fetchone())

    def test_withdrawal_author_disabled_and_expiry(self):
        room=self.start(self.client)
        url="/api/rooms/"+room
        code=self.client.post(url+"/invite").json()["url"].split("/")[-1]
        self.other.cookies.set(database.COOKIE,"author")
        for change in ("UPDATE publications SET state='removed'", "UPDATE publications SET state='pending'",
                       "UPDATE publications SET state='approved'; UPDATE users SET disabled=1 WHERE id=1"):
            with database.db() as c:
                c.executescript(change)
            self.assertEqual(self.client.get(url).status_code,404)
            self.assertEqual(self.client.post(self.api+"/rooms").status_code,404)
            if "disabled=1" in change:
                self.assertEqual(self.other.get(self.download).status_code,401)
                self.other.cookies.set(database.COOKIE,"reader")
            self.assertEqual(self.other.get(self.download).status_code,404)
            self.assertEqual(self.other.post("/api/join/"+code+"/begin").status_code,410)
        with database.db() as c:
            c.execute("UPDATE users SET disabled=0")
        with rooms.room_connection(room) as c:
            c.execute("UPDATE rooms SET seen=0")
        self.assertEqual(self.client.get(url).status_code,404)
        rooms.sweep_public_rooms()
        with rooms.room_connection(room) as c:
            self.assertIsNone(c.execute("SELECT 1 FROM rooms").fetchone())
