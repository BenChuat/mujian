"""End-to-end API, authorization, ownership and per-application isolation."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import secrets
import struct
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import zlib

from fastapi.testclient import TestClient
import catalog
import database
import rooms
from app import app
from bridge import live, maintenance, store
from sdk.python.mujian_client import Mujian, MujianError


def png(rgb):
    def part(tag,blob):
        return struct.pack(">I",len(blob))+tag+blob+struct.pack(">I",zlib.crc32(tag+blob))
    return b"\x89PNG\r\n\x1a\n"+part(b"IHDR",struct.pack(">IIBBBBB",16,9,8,2,0,0,0))+part(
        b"IDAT",zlib.compress((b"\0"+rgb*16)*9))+part(b"IEND",b"")


class Integration(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.root=root
        for module in (database,catalog):
            self.enterContext(patch.multiple(module,DATA=root,DECKS=root/"decks",PUBLIC=root/"public"))
        self.enterContext(patch.object(rooms,"DATA",root))
        self.enterContext(patch.dict(os.environ,{"ADMIN_EMAIL":"","SMTP_HOST":""}))
        database.init_db()
        rooms.init_rooms()
        store.init()
        self.screen=TestClient(app,base_url=rooms.BASE)
        self.remote=TestClient(app,base_url=rooms.BASE)
        self.admin=TestClient(app,base_url=rooms.BASE)
        self.personal=TestClient(app,base_url=rooms.BASE)
        with database.db() as c:
            for i,actor in enumerate((self.admin,self.personal),1):
                c.execute("""INSERT INTO users(id,username,username_key,email,password,verified,role,quota,profile_completed,created_at)
                        VALUES(?,?,?,?,'',1,?,1000000,1,unixepoch())""",
                        (i,"u"+str(i),"u"+str(i),f"test{i}@example.invalid","admin" if i==1 else "user"))
                raw=secrets.token_urlsafe(32)
                c.execute("INSERT INTO web_sessions VALUES(?,?,?)",(database.digest(raw),i,int(time.time())+600))
                actor.cookies.set(database.COOKIE,raw)
        self.sdk=self.register("paper.example")
        self.slides=[]
        for i,color in enumerate([b"\xff\xaa\x22",b"\x00\xa8\xee"]):
            path=root/f"{i}.png"
            path.write_bytes(png(color))
            self.slides.append(dict(path=path,title=f"Slide {i}",notes="private manuscript"))
        self.src=root/"slides.pptx"
        self.src.write_bytes(b"PK\x03\x04private test file")
        self.params=dict(external_id="abc:1",version="r1",slides=self.slides,source=self.src,owner="alice",title="组会汇报")
        self.addCleanup(self.shutdown)

    @staticmethod
    def shutdown():
        with live._lock:
            if live._store:
                live._store.close()
                live._store=None

    def register(self,host):
        result=self.admin.post("/api/admin/integrations",json={"name":host,"origin":"https://"+host})
        self.assertEqual(result.status_code,200,result.text)
        data=result.json()
        sdk=Mujian(rooms.BASE,data["id"],data["secret"],"https://"+host,transport=self.admin._transport)
        self.addCleanup(sdk.close)
        sdk.key=data["id"]
        return sdk

    def authorize(self,subject):
        url,state,verifier=self.sdk.authorize(subject)
        page=self.personal.get(url)
        self.assertEqual(page.status_code,200,page.text[:300])
        nonce=re.search(r'data-consent="([^"]+)"',page.text)[1]
        url=self.personal.post("/connect/authorize",json={"allow":True,"nonce":nonce}).json()["url"]
        result=parse_qs(urlsplit(url).fragment)
        self.assertEqual(result["state"][0],state)
        return result["code"][0],verifier

    def bind(self,subject):
        self.sdk.exchange(subject,*self.authorize(subject))

    def redeem(self,url):
        return self.screen.post("/connect/redeem",json={"ticket":urlsplit(url).fragment})

    def start(self,subject="alice",**kwargs):
        doc=self.sdk.prepare(**self.params,include_original=subject=="alice")
        self.assertEqual(doc["status"],"ready")
        launch=self.sdk.launch(doc["id"],subject,**kwargs)
        res=self.redeem(launch["url"])
        self.assertEqual(res.status_code,200,res.text)
        self.assertEqual(self.redeem(launch["url"]).status_code,410)
        return res.json()["path"].split("/")[-1]

    def command(self,room,kind,**values):
        return rooms.mutation(room,dict(id=secrets.token_urlsafe(12),type=kind,**values),2,"display",
                        rooms.digest(self.screen.cookies.get(rooms.display_cookie(room))))

    def options(self,room):
        return self.screen.get(f"/api/rooms/{room}/save-options").json()

    def save(self,room):
        self.command(room,"timer",action="start")
        self.command(room,"ink",page=0,stroke={"id":"line-12345","width":.004,"color":"#ab0123","points":[[.4,.5],[.5,.6]]})
        self.command(room,"set",patch={"page":1})
        return self.command(room,"end",save=True,proof=self.options(room)["proof"])

    def test_admin_only_api_key_and_isolation(self):
        self.assertEqual(self.personal.post("/api/admin/integrations",json={}).status_code,403)
        self.assertEqual(self.personal.get(store.API+"/usage").status_code,401)
        self.assertIn("paper.example",self.admin.get("/admin?section=integrations").text)
        other=self.register("other.example")
        doc=self.sdk.prepare(**self.params)
        with self.assertRaises(MujianError):
            other.launch(doc["id"],"alice")
        self.assertEqual(other.usage()["documents"],0)
        self.assertEqual(self.sdk.usage()["documents"],1)
        self.admin.post(f"/api/admin/integrations/{self.sdk.key}/rotate",json={}).raise_for_status()
        with self.assertRaises(MujianError):
            self.sdk.usage()

    def test_guest_temporary_and_private_media(self):
        room=self.start()
        self.assertTrue(room.startswith("ext_"))
        self.assertFalse(self.options(room)["linked"])
        result=self.screen.get("/api/rooms/"+room)
        self.assertEqual(result.status_code,200)
        self.assertIn("private manuscript",result.text)
        self.assertNotIn("original.pptx",result.text)
        for name in ["deck.pptx","original.pptx","manifest.json","input.json"]:
            self.assertEqual(self.screen.get("/assets/"+room+"/"+name).status_code,404)
        self.assertEqual(self.remote.get("/assets/"+room+"/slides/1.png").status_code,403)
        with self.assertRaises(ValueError):
            self.command(room,"end",save=True)
        self.command(room,"end",save=False)
        self.assertEqual(self.screen.get("/api/rooms/"+room).status_code,404)
        with database.db() as c:
            for table in ["rooms","decks","integration_records"]:
                self.assertFalse(c.execute(f"SELECT 1 FROM {table}").fetchone())

    def test_pkce_single_use_and_no_silent_link(self):
        code,verifier=self.authorize("alice")
        self.assertFalse(self.sdk.binding("alice")["linked"])
        for subject,key in (("alice","0"*45),("bob",verifier)):
            with self.assertRaises(MujianError):
                self.sdk.exchange(subject,code,key)
        self.sdk.exchange("alice",code,verifier)
        with self.assertRaises(MujianError):
            self.sdk.exchange("alice",code,verifier)
        self.assertEqual(self.sdk.binding("alice")["username"],"u2")
        room=self.start()
        proof=self.options(room)["proof"]
        self.sdk.unlink("alice")
        with self.assertRaises(ValueError):
            self.command(room,"end",save=True,proof=proof)

    def test_owner_import_and_dedupe(self):
        self.bind("alice")
        for n in (1,2):
            room=self.start()
            options=self.options(room)
            self.assertTrue(options["own"])
            self.assertEqual(options["size"],self.src.stat().st_size if n==1 else 0)
            record=self.save(room)
            target=record["archive_path"]
            self.assertTrue(target.startswith("/archive/"))
            self.assertEqual(self.personal.get(target).status_code,200)
            with database.db() as c:
                self.assertEqual(c.execute("SELECT count(*) FROM rooms").fetchone()[0],n)
                self.assertEqual(c.execute("SELECT count(*) FROM decks").fetchone()[0],1)
                copy=c.execute("SELECT * FROM decks").fetchone()
                self.assertEqual(copy["size"],self.src.stat().st_size)
        self.sdk.revoke(external_id="abc:1")
        maintenance.cleanup()
        self.assertEqual(self.personal.get(target).status_code,200)
        self.assertEqual((database.DECKS/copy["id"]/"original.pptx").read_bytes(),self.src.read_bytes())

    def test_reference_only_requires_reauthorization(self):
        self.bind("bob")
        room=self.start("bob")
        self.assertFalse(self.options(room)["own"])
        target=self.save(room)["archive_path"]
        self.assertTrue(target.startswith("/connections/records/"))
        self.assertIn("第 1 页",self.personal.get(target).text)
        self.assertNotIn("未讲",self.personal.get(target).text)
        self.assertNotIn("private manuscript",self.personal.get(target).text)
        self.assertNotEqual(self.personal.get(target+"/slides/1").status_code,200)
        self.assertEqual(self.admin.get(target).status_code,404)
        self.assertIn("组会汇报",self.personal.get("/connections").text)
        with database.db() as c:
            self.assertFalse(c.execute("SELECT 1 FROM decks").fetchone())
            row=c.execute("SELECT * FROM integration_records").fetchone()
            self.assertEqual(set(json.loads(row["state"])),{"ink","timing"})
            self.assertNotIn("private manuscript",str(dict(row)))
        code=urlsplit(self.personal.post(target+"/review").json()["url"]).fragment
        with self.assertRaises(MujianError):
            self.sdk.review(code,"alice")
        self.assertEqual(self.sdk.review(code,"bob")["external_id"],"abc:1")
        self.slides[0]["notes"]="new manuscript"
        doc=self.sdk.prepare(**{**self.params,"version":"r2"},include_original=False)
        launch=self.sdk.launch(doc["id"],"bob",review=code)
        result=self.personal.post("/connect/redeem",json={"ticket":urlsplit(launch["url"]).fragment})
        self.assertEqual(result.status_code,200,result.text)
        self.assertIn("new manuscript",self.personal.get(result.json()["path"]).text)
        self.assertEqual(self.personal.get(target+"/slides/1").status_code,200)
        self.sdk.unlink("bob")
        self.assertEqual(self.personal.get(target+"/slides/1").status_code,410)
        self.assertEqual(self.personal.post(target+"/review").status_code,403)
        self.assertEqual(self.personal.post(target+"/delete").status_code,200)
        self.assertEqual(self.personal.get(target).status_code,404)

    def test_pairing_hidden_notes_revoke(self):
        room=self.start("bob",notes=False)
        invite=self.screen.post(f"/api/rooms/{room}/invite").json()["url"].split("/")[-1]
        self.assertTrue(invite.startswith("ext_"))
        res=self.remote.post(f"/api/join/{invite}/begin",json={})
        self.assertEqual(res.status_code,200,res.text)
        with live.connection() as c:
            pin=c.execute("SELECT pin FROM invites WHERE room=?",(room,)).fetchone()[0]
        self.assertEqual(self.remote.post(f"/api/join/{invite}/verify",json={"code":pin}).status_code,200)
        data=self.remote.get("/api/rooms/"+room).json()
        self.assertEqual(data["role"],"remote")
        self.assertNotIn("notes",data["manifest"]["slides"][0])
        self.assertNotIn("bind",data["integration"])
        self.assertEqual(self.remote.get(f"/api/rooms/{room}/save-options").status_code,403)
        self.sdk.revoke(subject="bob")
        self.assertEqual(self.remote.get("/api/rooms/"+room).status_code,404)

    def test_quota_and_version_conflicts(self):
        with self.assertRaises(MujianError):
            self.sdk.prepare(**{**self.params,"version":"v2","slides":[{"path":self.src}]})
        self.bind("alice")
        room=self.start()
        with database.db() as c:
            c.execute("UPDATE users SET quota=0 WHERE id=2")
        with self.assertRaisesRegex(ValueError,"空间不足"):
            self.save(room)
        self.assertEqual(self.screen.get("/api/rooms/"+room).status_code,200)
        with self.assertRaises(MujianError):
            self.sdk.prepare(**{**self.params,"title":"mutated"})
        self.assertEqual(self.admin.post(f"/api/admin/integrations/{self.sdk.key}/disable",json={}).status_code,200)
        self.assertEqual(self.screen.get("/api/rooms/"+room).status_code,404)

    def test_blocked_import_does_not_block_another_room_or_survive_revocation(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from bridge import records
        self.bind("alice")
        first=self.start()
        other=self.start("bob")
        proof=self.options(first)["proof"]
        entered,release=Event(),Event()
        copy=records.stage_copy
        def hold(*args):
            entered.set()
            if not release.wait(8):
                raise TimeoutError()
            return copy(*args)
        with patch.object(records,"stage_copy",hold), ThreadPoolExecutor(3) as pool:
            pending=pool.submit(self.command,first,"end",save=True,proof=proof)
            self.assertTrue(entered.wait(3))
            try:
                turn=pool.submit(self.command,other,"set",patch={"page":1})
                self.assertEqual(turn.result(timeout=2)["page"],1)
                self.assertEqual(self.screen.get(f"/api/rooms/{first}/save-options").status_code,409)
                self.sdk.revoke(subject="alice")
            finally:
                release.set()
            with self.assertRaisesRegex(ValueError,"撤销"):
                pending.result(timeout=3)
        with database.db() as c:
            self.assertFalse(c.execute("SELECT 1 FROM decks").fetchone())
        self.assertEqual(list(database.DECKS.iterdir()),[])

    def test_limits_and_expired_tickets(self):
        self.admin.post(f"/api/admin/integrations/{self.sdk.key}/settings",json={
            "name":"Paper","quota_mb":1,"max_rooms":1,"max_jobs":0}).raise_for_status()
        room=self.start()
        doc=self.sdk.prepare(**self.params)
        second=self.sdk.launch(doc["id"],"bob")
        self.assertEqual(self.redeem(second["url"]).status_code,429)
        self.assertEqual(self.redeem(second["url"]).status_code,410)
        self.command(room,"end",save=False)
        old=self.sdk.launch(doc["id"],"alice")
        with live.connection() as c:
            c.execute("UPDATE launches SET expires=0")
        self.assertEqual(self.redeem(old["url"]).status_code,410)
        with self.assertRaises(MujianError) as denial:
            self.sdk.prepare(**{**self.params,"version":"raw","slides":[]})
        self.assertEqual(denial.exception.status,429)
        with self.assertRaises(MujianError):
            self.sdk.launch(doc["id"],"alice",return_path="//unexpected.example")
        maintenance.cleanup()
        with database.db() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM integration_tokens").fetchone()[0],0)

    def test_openers_are_one_use_without_persistent_writes(self):
        from concurrent.futures import ThreadPoolExecutor
        doc=self.sdk.prepare(**self.params)
        calls=maintenance.Calls()
        with database.db() as site, patch.object(app.state,"integration_calls",calls,create=True):
            before=site.execute("PRAGMA data_version").fetchone()[0]
            url=self.sdk.launch(doc["id"],"bob")["url"]
            with ThreadPoolExecutor(4) as pool:
                results=list(pool.map(lambda _: self.redeem(url).status_code,range(4)))
            self.assertEqual(sorted(results),[200,410,410,410])
            self.assertEqual(site.execute("PRAGMA data_version").fetchone()[0],before)
            calls.flush()
            self.assertEqual(store.usage(site,self.sdk.key)["presentations"],1)
        new=self.sdk.launch(doc["id"],"bob")["url"]
        self.shutdown()
        self.assertEqual(self.redeem(new).status_code,410)

    def test_revoke_and_rotation_invalidate_pending_openers(self):
        doc=self.sdk.prepare(**self.params)
        alice=self.sdk.launch(doc["id"],"alice")["url"]
        bob=self.sdk.launch(doc["id"],"bob")["url"]
        self.sdk.revoke(subject="alice")
        self.assertEqual(self.redeem(alice).status_code,410)
        self.assertEqual(self.redeem(bob).status_code,200)
        revoked=self.sdk.launch(doc["id"],"bob")["url"]
        self.admin.post(f"/api/admin/integrations/{self.sdk.key}/rotate",json={}).raise_for_status()
        self.assertEqual(self.redeem(revoked).status_code,410)
        self.assertEqual(live.count(self.sdk.key),1)

    def test_slides_only_owner_zip_and_original_unavailable(self):
        import zipfile
        self.bind("alice")
        self.params.pop("source")
        room=self.start()
        self.assertGreater(self.options(room)["size"],0)
        self.save(room)
        with database.db() as c:
            deck=c.execute("SELECT * FROM decks").fetchone()
        self.assertEqual(deck["ext"],"zip")
        with zipfile.ZipFile(database.DECKS/deck["id"]/"original.zip") as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.read("slides/1.png"),self.slides[0]["path"].read_bytes())
            self.assertIn(b"private manuscript",archive.read("manifest.json"))

    def test_reference_geometry_must_match(self):
        self.bind("bob")
        target=self.save(self.start("bob"))["archive_path"]
        raw=urlsplit(self.personal.post(target+"/review").json()["url"]).fragment
        revised=self.sdk.prepare(**{**self.params,"version":"reordered","slides":self.slides[::-1]})
        opened=self.sdk.launch(revised["id"],"bob",review=raw)
        res=self.redeem(opened["url"])
        self.assertEqual(res.status_code,409)
        self.assertEqual(self.personal.get(target+"/slides/1").status_code,410)

    def test_callback_declined_and_request_bound_to_account(self):
        url,state,_=self.sdk.authorize("alice")
        response=self.personal.get(url)
        nonce=re.search(r'data-consent="([^"]+)"',response.text)[1]
        self.assertEqual(self.admin.post("/connect/authorize",json={"nonce":nonce,"allow":True}).status_code,403)
        result=self.personal.post("/connect/authorize",json={"nonce":nonce,"allow":False}).json()["url"]
        self.assertFalse(urlsplit(result).query)
        self.assertEqual(parse_qs(urlsplit(result).fragment),{"state":[state],"error":["access_denied"]})
        self.assertFalse(self.sdk.binding("alice")["linked"])

    def test_sdk_archive_and_openapi_are_in_sync(self):
        import io
        import zipfile
        from bridge.api import router
        path="/api/admin/integrations/sdk.zip"
        self.assertEqual(self.personal.get(path).status_code,403)
        raw=self.admin.get(path).content
        self.assertEqual(raw,self.admin.get(path).content)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            self.assertEqual(len(archive.namelist()),13)
            for name in ("LICENSE", "NOTICE"):
                self.assertEqual(archive.read("mujian-sdk-v1/" + name),
                                 archive.read("mujian-sdk-v1/python/" + name))
            for name in ("js/mujian.js", "python/mujian_client.py", "openapi.json", "python/pyproject.toml"):
                self.assertIn(b"benchuat", archive.read("mujian-sdk-v1/" + name))
                self.assertIn(b"https://ppt.benchuat.cn:9696/", archive.read("mujian-sdk-v1/" + name))
            for name in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md"):
                self.assertIn(b"benchuat",archive.read("mujian-sdk-v1/"+name))
            spec=json.loads(archive.read("mujian-sdk-v1/openapi.json"))
            self.assertIsNone(archive.testzip())
            self.assertFalse(any(n.endswith((".env",".pyc")) for n in archive.namelist()))
        root=spec["servers"][0]["url"]
        self.assertEqual({(r.path,m) for r in router.routes for m in r.methods},
                         {(root+p,m.upper()) for p,v in spec["paths"].items() for m in v})

    def test_snapshot_preserves_personal_data_and_removes_credentials(self):
        from standalone.snapshot import export,restore
        from io import BytesIO
        import sqlite3
        from contextlib import closing
        self.bind("alice")
        self.save(self.start())
        admin_code=self.sdk.authorize("bob")
        self.assertTrue(admin_code)
        target=Path(self.enterContext(TemporaryDirectory()))
        with database.db() as db:
            room=db.execute("SELECT id,owner_id FROM rooms LIMIT 1").fetchone()
            db.execute("INSERT INTO cast_devices VALUES(?,?,?,?,?)",("synthetic-device",room[1],"synthetic","Sample",1))
            db.execute("UPDATE rooms SET remote='synthetic-remote'")
            db.execute("INSERT INTO invites(hash,room,expires,pin) VALUES(?,?,?,?)",("test-invite",room[0],2000000000,"654321"))
        stream=BytesIO()
        export(self.root,stream)
        stream.seek(0)
        restore(target,stream)
        with self.assertRaisesRegex(RuntimeError,"empty"):
            restore(target,stream)
        with closing(sqlite3.connect(target/"platform.db")) as c:
            for table in ("integration_links","decks","integration_apps","integration_copies","rooms"):
                self.assertEqual(c.execute("SELECT count(*) FROM "+table).fetchone()[0],1,table)
            self.assertIsNone(c.execute("SELECT remote FROM rooms").fetchone()[0])
            for table in ("web_sessions","integration_documents","integration_tokens","invites","cast_devices"):
                self.assertEqual(c.execute("SELECT count(*) FROM "+table).fetchone()[0],0,table)
            ident=c.execute("SELECT id FROM decks").fetchone()[0]
            self.assertEqual((target/"decks"/ident/"original.pptx").read_bytes(),self.src.read_bytes())

    def test_clean_interrupted_stream_and_flush_counters(self):
        doc=self.sdk.prepare(**self.params)
        here=store.cache_root()/doc["id"]
        interrupted=here/".batch-0123456789abcdef"
        interrupted.mkdir()
        orphan=store.cache_root()/secrets.token_urlsafe(18)
        orphan.mkdir()
        maintenance.recover()
        self.assertTrue((here/"render/manifest.json").is_file())
        self.assertFalse(interrupted.exists())
        self.assertFalse(orphan.exists())
        calls=maintenance.Calls()
        calls.record(self.sdk.key,"prepare_document",200)
        calls.record(self.sdk.key,"assets",409)
        calls.flush()
        calls.flush()
        with database.db() as c:
            usage=store.usage(c,self.sdk.key)
        self.assertEqual((usage["calls"],usage["errors"]),(2,1))

    def test_simultaneous_sdk_openers_upload_one_copy(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        entered,release=threading.Event(),threading.Event()
        original=self.sdk._prepare
        counter=threading.Barrier(10)
        def slow(*args):
            entered.set()
            release.wait(4)
            return original(*args)
        def prepare():
            counter.wait(5)
            return self.sdk.prepare(**self.params)
        with patch.object(self.sdk,"_prepare",side_effect=slow) as stage, ThreadPoolExecutor(10) as pool:
            pending=[pool.submit(prepare) for _ in range(10)]
            self.assertTrue(entered.wait(5))
            time.sleep(.15)
            release.set()
            self.assertEqual(len({f.result(timeout=8)["id"] for f in pending}),1)
            self.assertEqual(stage.call_count,1)
        self.assertEqual(self.sdk.usage()["documents"],1)
