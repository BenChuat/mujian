"""Portable package, import ownership and replay checks against real HTTP routes and SQLite."""
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import time
from tempfile import TemporaryDirectory
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient

import catalog
import database
import offline_catalog as portable
import rooms


class PortableArchive(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.decks = self.root/"decks"
        self.enterContext(patch.multiple(database, DATA=self.root, DECKS=self.decks, PUBLIC=self.root/"public"))
        self.enterContext(patch.multiple(catalog, DATA=self.root, DECKS=self.decks))
        self.enterContext(patch.object(rooms,"DATA",self.root))
        self.template = self.root/"runtime.zip"
        self.enterContext(patch.dict(os.environ, {"ADMIN_EMAIL":"", "PPT_WINDOWS_PACKAGES":"1", "PPT_WINDOWS_BASE_ZIP":str(self.template)}))
        with ZipFile(self.template,"w",ZIP_DEFLATED) as archive:
            archive.writestr("幕间放映.exe",b"fixture bootstrap")
            archive.writestr("runtime/python.exe",secrets.token_bytes(2 * portable.CHUNK + 13))
        # Limit the fixture program to two static entries; the streamed response
        # still exercises the same stored and precompressed runtime members.
        self.enterContext(patch.object(portable,"PLAYER_FILES",("static/show.html","static/player.js")))
        database.init_db()
        rooms.init_rooms()
        self.token=secrets.token_urlsafe(20)
        with database.db() as conn:
            conn.executemany("""INSERT INTO users(id,email,password,verified,quota,profile_completed,created_at)
                                VALUES(?,?,'unused',1,1000000000,1,0)""",
                             [(1,"one@example.invalid"), (2,"two@example.invalid")])
            conn.execute("INSERT INTO web_sessions VALUES(?,1,?)",(database.digest(self.token),int(time.time())+3600))
            conn.executemany("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                                VALUES(?,?,?,'pdf',100,?,0,0)""",
                             [("first",1,"组会课件","ready"),("pending",1,"转换中","queued"),
                              ("other",2,"另一个账号","ready")])
        self.folder=self.decks/"first"/"render"
        self.folder.mkdir(parents=True)
        self.slide=secrets.token_bytes(portable.CHUNK+27)
        (self.folder/"s.png").write_bytes(self.slide)
        (self.folder/"unlisted.txt").write_text("must stay private")
        self.manifest=json.dumps({"slides":[{"image":"s.png","notes":"用作验收的讲稿"}],
                                  "files":["s.png"],"version":1,"width":16,"height":9},ensure_ascii=False).encode()
        (self.folder/"manifest.json").write_bytes(self.manifest)
        self.record={"format":"mujian-record","version":1,"deck_id":"first",
                     "manifest_sha256":hashlib.sha256(self.manifest).hexdigest(),
                     "session_id":secrets.token_hex(16),"created_at":1700000001,"ended_at":1700000020,
                     "state":{"page":0,"ended":True,"ink":{"0":[{"id":"saved-line","color":"#112233",
                             "width":.004,"points":[[.2,.3],[.4,.5]]}]},
                             "timing":{"pages":{"0":4000},"since":None,"version":7}}}
        app=FastAPI()
        app.include_router(portable.router)
        app.include_router(catalog.router)
        app.include_router(rooms.router)
        self.client=self.enterContext(TestClient(app))
        self.client.cookies.set(database.COOKIE,self.token)

    def download(self, ident="first"):
        return self.client.get("/api/decks/"+ident+"/offline-package")

    def upload(self, record=None):
        return self.client.post("/api/offline-records/import",json=self.record if record is None else record)

    def test_streamed_zip(self):
        response=self.download()
        self.assertEqual(response.status_code,200,response.text[:120] if response.status_code!=200 else "")
        self.assertIn("attachment",response.headers["content-disposition"])
        self.assertIn("no-store",response.headers["cache-control"])
        with ZipFile(io.BytesIO(response.content)) as exported, ZipFile(self.template) as template:
            self.assertIsNone(exported.testzip())
            for name in template.namelist():
                self.assertEqual(exported.read(name),template.read(name))
                self.assertEqual(exported.getinfo(name).compress_size,template.getinfo(name).compress_size)
            self.assertEqual(exported.read("render/manifest.json"),self.manifest)
            self.assertEqual(exported.read("render/s.png"),self.slide)
            self.assertNotIn("render/unlisted.txt",exported.namelist())
            self.assertNotIn("static/vendor/ppt-viewer.js",exported.namelist())
            self.assertEqual(json.loads(exported.read("deck.json")),{"format":"mujian-deck","version":1,
                "deck_id":"first","title":"组会课件","manifest_sha256":self.record["manifest_sha256"]})
        self.assertEqual(self.download("other").status_code,404)
        self.assertEqual(self.download("pending").status_code,409)
        (self.folder/"manifest.json").write_text(json.dumps({"slides":[{"image":"../original.pdf"}]}))
        self.assertEqual(self.download().status_code,409)
        self.client.cookies.clear()
        self.assertEqual(self.download().status_code,401)

    def test_import_and_replay(self):
        first=self.upload()
        self.assertEqual(first.status_code,200,first.text)
        link=first.json()["redirect"]
        self.assertFalse(first.json()["already_imported"])
        self.assertIn("4 秒",self.client.get(link).text)
        self.assertIn(link.replace("&","&amp;"), self.client.get("/history/first").text)
        repeat=self.upload().json()
        self.assertEqual(repeat,{"already_imported":True,"redirect":link})
        with database.db() as conn:
            row=conn.execute("SELECT state,ended,deck_id FROM rooms").fetchone()
            self.assertEqual(row["deck_id"],"first")
            self.assertEqual(row["ended"],self.record["ended_at"])
            self.assertEqual(json.loads(row["state"])["ink"],self.record["state"]["ink"])
            self.assertEqual(conn.execute("SELECT count(*) FROM rooms").fetchone()[0],1)
        self.record["state"]["ink"]={}
        self.assertEqual(self.upload().status_code,409)

    def test_concurrent_imports_create_one_room(self):
        with ThreadPoolExecutor(max_workers=6) as callers:
            responses=list(callers.map(lambda _:self.upload(),range(6)))
        self.assertTrue(all(r.status_code==200 for r in responses))
        receipts=[r.json() for r in responses]
        self.assertEqual(len({r["redirect"] for r in receipts}),1)
        self.assertEqual(sum(not r["already_imported"] for r in receipts),1)
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM rooms").fetchone()[0],1)

    def test_legacy_manifest_assets_and_path_safety(self):
        # Historical renderers did not always include the files list.
        name="旧版图.png"
        (self.folder/name).write_bytes(b"slide")
        (self.folder/"deck.pptx").write_bytes(b"dynamic")
        manifest=self.folder/"manifest.json"
        manifest.write_text(json.dumps({"slides":[{"image":name}],"dynamic":"deck.pptx"}))
        response=self.download()
        self.assertEqual(response.status_code,200)
        with ZipFile(io.BytesIO(response.content)) as package:
            for asset in ("render/"+name,"render/deck.pptx","static/vendor/ppt-viewer.js"):
                self.assertIn(asset,package.namelist())
        secret=self.root/"outside"
        secret.write_bytes(b"unrelated private file")
        (self.folder/"other.png").symlink_to(secret)
        manifest.write_text(json.dumps({"slides":[{"image":"other.png"}]}))
        self.assertEqual(self.download().status_code,409)
        manifest.unlink()
        manifest.symlink_to(secret)
        self.assertEqual(self.download().status_code,409)

    def test_import_validation_and_ownership(self):
        base=self.record
        for extra,status in (({"version":True},422),({"created_at":True},422),({"session_id":"../file"},422),
                             ({"deck_id":"other"},404),({"manifest_sha256":"a"*64},409),
                             ({"state":{**base["state"],"discarded":True}},422),
                             ({"state":{**base["state"],"page":1}},422),
                             ({"state":{**base["state"],"timing":{"pages":{"0":12345678},"since":None}}},422),
                             ({"state":{**base["state"],"ink":{"01":[]}}},422)):
            with self.subTest(extra=extra):
                self.assertEqual(self.upload({**base,**extra}).status_code,status)
        self.assertEqual(self.client.post("/api/offline-records/import",data={"file":"bad"}).status_code,415)
        denied=self.client.post("/api/offline-records/import",json=base,headers={"origin":"https://another.invalid"})
        self.assertEqual(denied.status_code,403)
        self.client.cookies.clear()
        self.assertEqual(self.upload().status_code,401)
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM rooms").fetchone()[0],0)

    def test_disabling_packages_blocks_download_even_when_template_is_installed(self):
        self.assertTrue(self.template.is_file())
        for value in ("0", "", "no"):
            with self.subTest(value=value), patch.dict(os.environ, {"PPT_WINDOWS_PACKAGES": value}):
                self.assertNotIn("/offline-package", self.client.get("/library").text)
                self.assertNotIn("/offline-package", self.client.get("/decks/first").text)
                self.assertEqual(self.download().status_code, 404)
        self.assertEqual(self.download().status_code, 200)

    def test_versioned_libraries_and_template_unavailable(self):
        html=self.client.get("/library").text
        self.assertIn('/api/decks/first/offline-package',html)
        self.assertIn('data-open="record-import"',html)
        self.assertIn('下载离线放映包',self.client.get("/decks/first").text)
        self.template.unlink()
        self.assertEqual(self.download().status_code,503)


if __name__=="__main__":
    unittest.main()
