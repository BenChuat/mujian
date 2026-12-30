"""Profile migration, onboarding, thumbnail ownership and credential changes."""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import struct
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
import zlib

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import app
import catalog
import database
import profiles


class ProfileTestCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        for key,path in (("DATA",self.root),("DECKS",self.root/"decks"),("PUBLIC",self.root/"public")):
            self.enterContext(patch.object(database, key, path))
        self.enterContext(patch.dict(os.environ, {"ADMIN_EMAIL":"","SMTP_HOST":"isolated.invalid"}))


class LegacyProfiles(ProfileTestCase):
    def test_one_time_migration_and_unique_defaults_for_all_inserts(self):
        with closing(sqlite3.connect(self.root/"platform.db")) as conn, conn:
            conn.executescript("""
                CREATE TABLE users(id INTEGER PRIMARY KEY,email TEXT UNIQUE NOT NULL COLLATE NOCASE,
                    password TEXT NOT NULL,role TEXT NOT NULL DEFAULT 'user',verified INTEGER NOT NULL DEFAULT 0,
                    disabled INTEGER NOT NULL DEFAULT 0,quota INTEGER NOT NULL,created_at INTEGER NOT NULL);
                CREATE TABLE login_audit(id INTEGER PRIMARY KEY,email TEXT,ok INTEGER,ip TEXT,region TEXT,at INTEGER);
                CREATE TABLE web_sessions(token TEXT PRIMARY KEY,user_id INTEGER,expires INTEGER);
            """)
            for uid in range(1,5):
                conn.execute("INSERT INTO users(id,email,password,verified,quota,created_at) VALUES(?,?,'legacy',1,100,0)",
                             (uid,f"visitor{uid}@example.invalid"))
            conn.execute("INSERT INTO login_audit VALUES(1,'VISITOR1@EXAMPLE.INVALID',1,'','',0)")
            conn.execute("INSERT INTO login_audit VALUES(2,'visitor3@example.invalid',0,'','',0)")
            conn.executemany("INSERT INTO web_sessions VALUES(?,?,?)", [("active",2,time.time()+180),
                ("expired",3,1),("setup:pending",4,time.time()+180)])
        database.init_db()
        with database.db() as conn:
            rows=conn.execute("SELECT username,username_key,profile_completed FROM users ORDER BY id").fetchall()
            self.assertEqual([x["profile_completed"] for x in rows],[1,1,0,0])
            self.assertEqual([x["username"] for x in rows],[f"演讲者{i}" for i in range(1,5)])
            conn.execute("UPDATE users SET username='演讲者77',username_key='演讲者77' WHERE id=1")
            conn.execute("UPDATE users SET username='演讲者77-1',username_key='演讲者77-1' WHERE id=2")
            conn.execute("INSERT INTO users(id,email,password,quota,created_at) VALUES(77,'new@example.invalid','',10,0)")
            self.assertEqual(database.ensure_user_profile(conn,77),"演讲者77-2")
            conn.execute("INSERT INTO web_sessions VALUES('active-new',77,?)",(time.time()+300,))
        database.init_db()
        with database.db() as conn:
            self.assertEqual(tuple(conn.execute("SELECT username_key,profile_completed FROM users WHERE id=77").fetchone()),
                             ("演讲者77-2",0))

    def test_unicode_keys_and_invalid_login_identifiers(self):
        self.assertEqual(database.normalize_username(" Ｓｔｒａße " ),("Straße","strasse"))
        self.assertEqual(database.normalize_username("讲师_01")[1],"讲师_01")
        for bad in ("a","x"*33,"a＠b.co","a/b","<a>","a b","a\u200db","..."):
            with self.subTest(bad=bad), self.assertRaises(HTTPException):
                database.normalize_username(bad)


class ProfileEndpoints(ProfileTestCase):
    def setUp(self):
        super().setUp()
        async def quiet():
            await asyncio.Event().wait()
        self.enterContext(patch.object(catalog,"maintenance_loop",quiet))
        self.client=self.enterContext(TestClient(app,base_url=catalog.BASE))
        self.old="fixture old password"
        with database.db() as conn:
            self.uid=conn.execute("INSERT INTO users(email,password,verified,quota,created_at) VALUES(?,?,1,1000,0)",
                                  ("owner@example.invalid",database.password_hash(self.old))).lastrowid
            self.other=conn.execute("INSERT INTO users(email,password,verified,quota,created_at) VALUES(?,?,1,1000,0)",
                                   ("second@example.invalid",database.password_hash(self.old))).lastrowid
            self.add_session(conn,self.uid,"first-setup",True)
            self.add_session(conn,self.other,"second-session")

    @staticmethod
    def add_session(conn, uid, raw, setup=False):
        conn.execute("INSERT INTO web_sessions VALUES(?,?,?)",(("setup:" if setup else "")+database.digest(raw),uid,int(time.time())+3600))

    def submit_setup(self, name="讲师01"):
        self.client.cookies.set(database.SETUP_COOKIE,"first-setup")
        result=self.client.post("/api/profile",json={"username":name,"next":"/library?q=demo"})
        self.assertEqual(result.status_code,200,result.text)
        return result

    def ask_password_code(self):
        res = self.client.post("/api/profile/password/code",json={"email":"other@example.invalid"})
        self.assertEqual(res.status_code,200,res.text)
        with database.db() as conn:
            row = conn.execute("SELECT * FROM mail_outbox WHERE user_id=? AND purpose='password-change-code'",
                               (self.uid,)).fetchone()
        self.assertEqual(row["recipient"],"owner@example.invalid")
        return row["token"]

    def test_onboarding_atomically_exchanges_session_and_protects_avatar(self):
        self.client.cookies.set(database.SETUP_COOKIE,"first-setup")
        self.assertEqual(self.client.get("/api/profile/avatar").status_code,200)
        self.assertEqual(self.client.post("/api/profile/password/code",json={}).status_code,401)
        self.assertEqual(self.client.post("/api/profile/password",json={"code":"000000",
                         "new_password":"fixture replacement"}).status_code,401)
        result=self.submit_setup()
        self.assertEqual(result.json()["redirect"],"/library?q=demo")
        self.assertEqual(result.json()["username"],"讲师01")
        self.assertTrue(result.cookies.get(database.COOKIE))
        stale_link=self.client.get("/profile/setup?next=/library%3Fq%3Ddemo",follow_redirects=False)
        self.assertEqual((stale_link.status_code,stale_link.headers.get("location")), (302,"/library?q=demo"))
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM web_sessions WHERE token GLOB 'setup:*' AND user_id=?",(self.uid,)).fetchone()[0],0)
            self.assertEqual(conn.execute("SELECT profile_completed FROM users WHERE id=?",(self.uid,)).fetchone()[0],1)
        self.client.cookies.clear()
        self.client.cookies.set(database.SETUP_COOKIE,"first-setup")
        self.assertEqual(self.client.post("/api/profile",json={"username":"再次使用"}).status_code,401)
        self.assertEqual(self.client.get("/api/profile/avatar").status_code,401)

    def test_concurrent_names_have_one_winner_and_keep_the_loser_setup_token(self):
        with database.db() as conn:
            self.add_session(conn,self.other,"second-setup",True)
        def choose(raw,name):
            try:
                return profiles._save((None,"setup:"+database.digest(raw)),{"username":name}).status_code
            except HTTPException as exc:
                return exc.status_code
        with ThreadPoolExecutor(2) as pool:
            a=pool.submit(choose,"first-setup","Ｓｔｒａße")
            b=pool.submit(choose,"second-setup","STRASSE")
            self.assertEqual(sorted([a.result(),b.result()]),[200,409])
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM users WHERE username_key='strasse'").fetchone()[0],1)
            self.assertEqual(conn.execute("SELECT count(*) FROM web_sessions WHERE token GLOB 'setup:*'").fetchone()[0],1)

    def test_bounded_rgba_upload_private_thumbnail_and_restore(self):
        self.submit_setup()
        pixel=b"\xc3\x54\x41\xff"
        raw=pixel*(128*128)
        data={"format":"rgba8","width":128,"height":128,"data":base64.b64encode(raw).decode()}
        res=self.client.post("/api/profile",json={"username":"头像账号","avatar":data})
        self.assertEqual(res.status_code,200,res.text)
        self.assertTrue(res.json()["avatar_custom"])
        for size, path in ((128,res.json()["avatar_url"]),(48,"/api/profile/avatar?size=small")):
            result=self.client.get(path)
            self.assertEqual(result.headers["content-type"],"image/png")
            self.assertEqual(struct.unpack(">II",result.content[16:24]),(size,size))
            length=struct.unpack(">I",result.content[33:37])[0]
            self.assertEqual(zlib.decompress(result.content[41:41+length]),(b"\0"+pixel*size)*size)
        etag=result.headers["etag"]
        self.assertEqual(self.client.get("/api/profile/avatar?size=small",headers={"If-None-Match":etag}).status_code,304)
        self.assertTrue(self.client.post("/api/profile",json={"username":"修改昵称"}).json()["avatar_custom"])
        for damaged in ({"width":1}, {**data,"data":data["data"][:-4]}, "data:image/svg+xml;base64,AA=="):
            self.assertEqual(self.client.post("/api/profile",json={"username":"修改昵称","avatar":damaged}).status_code,422)
        self.assertEqual(self.client.post("/api/profile",content=b" "*100000).status_code,413)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/profile/avatar?size=small",headers={"If-None-Match":etag}).status_code,401)
        self.client.cookies.set(database.COOKIE,"second-session")
        self.assertEqual(self.client.get(f"/api/profile/avatar?user_id={self.uid}").headers["content-type"],"image/svg+xml")
        with database.db() as conn:
            self.add_session(conn,self.uid,"owner-session")
        self.client.cookies.set(database.COOKIE,"owner-session")
        self.assertFalse(self.client.post("/api/profile",json={"username":"修改昵称","avatar":None}).json()["avatar_custom"])
        self.assertIn("修",self.client.get("/api/profile/avatar").text)

    def test_password_change_revokes_other_sessions_and_sensitive_links(self):
        with database.db() as conn:
            self.add_session(conn,self.uid,"current")
            self.add_session(conn,self.uid,"other-device")
            for purpose in ("verify","reset","change-email"):
                conn.execute("INSERT INTO email_tokens VALUES(?,?,?,?)",(purpose,self.uid,purpose,int(time.time())+300))
                conn.execute("INSERT INTO mail_outbox(user_id,recipient,purpose,token,next_at) VALUES(?,'none@example.invalid',?,?,0)",
                             (self.uid,purpose,purpose))
            conn.execute("INSERT INTO email_change_targets VALUES('change-email','next@example.invalid')")
        self.client.cookies.set(database.COOKIE,"current")
        code = self.ask_password_code()
        payload={"current_password":self.old,"new_password":"different fixture password"}
        self.assertEqual(self.client.post("/api/profile/password",json=payload).status_code,422)
        del payload["current_password"]
        payload["code"]=code
        self.assertEqual(self.client.post("/api/profile/password",json=payload).json(),{"ok":True})
        self.assertEqual(self.client.post("/api/profile/password",json=payload).status_code,403)
        with database.db() as conn:
            self.assertEqual([r[0] for r in conn.execute("SELECT token FROM web_sessions WHERE user_id=?",(self.uid,))],
                             [database.digest("current")])
            self.assertTrue(database.password_ok(payload["new_password"],conn.execute(
                "SELECT password FROM users WHERE id=?",(self.uid,)).fetchone()[0]))
            self.assertEqual([r[0] for r in conn.execute("SELECT purpose FROM email_tokens")],["verify"])
            self.assertEqual([r[0] for r in conn.execute("SELECT purpose FROM mail_outbox")],["verify"])
            self.assertFalse(conn.execute("SELECT 1 FROM email_change_targets").fetchone())

    def test_concurrent_password_replacement_cannot_overwrite_new_credentials(self):
        with database.db() as conn:
            self.add_session(conn,self.uid,"current")
        self.client.cookies.set(database.COOKIE,"current")
        digits = self.ask_password_code()
        externally_set=database.password_hash("another fixture password")
        def competing(new):
            with database.db() as conn:
                conn.execute("UPDATE users SET password=? WHERE id=?", (externally_set,self.uid))
            return database.password_hash(new)
        with patch.object(profiles,"password_hash",competing):
            res=self.client.post("/api/profile/password",json={"code":digits,"new_password":"fixture attempted password"})
        self.assertEqual(res.status_code,409,res.text)
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT password FROM users WHERE id=?",(self.uid,)).fetchone()[0],externally_set)

    def test_password_code_is_scoped_to_mail_purpose_and_requesting_session(self):
        with database.db() as conn:
            self.add_session(conn,self.uid,"current")
            self.add_session(conn,self.uid,"same-owner-other-device")
        self.client.cookies.set(database.COOKIE,"current")
        email = "owner@example.invalid"
        with patch.object(database.secrets,"randbelow",return_value=1):
            digits = self.ask_password_code()
            self.client.post("/api/auth/login-code/request",json={"email":email}).raise_for_status()
        with database.db() as conn:
            sign_in = conn.execute("SELECT token FROM mail_outbox WHERE purpose='login-code'").fetchone()[0]
        self.assertEqual(digits,"000001")
        self.assertNotEqual(digits,sign_in)
        self.assertEqual(self.client.post("/api/auth/login-code",json={"email":email,"code":digits}).status_code,401)
        def confirm(code):
            return self.client.post("/api/profile/password",json={"code":code,"new_password":"replacement secret"}).status_code
        self.assertEqual(confirm(sign_in),403)
        for raw in ("second-session","same-owner-other-device"):
            self.client.cookies.set(database.COOKIE,raw)
            self.assertEqual(confirm(digits),403)
        with database.db() as conn:
            row=conn.execute("SELECT attempts FROM password_change_codes WHERE user_id=?",(self.uid,)).fetchone()
            self.assertEqual(row["attempts"],1)
        self.client.cookies.set(database.COOKIE,"current")
        self.assertEqual(confirm(digits),200)
        with database.db() as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM login_codes").fetchone())

    def test_password_code_cooldown_resend_expiry_and_attempt_limit(self):
        self.submit_setup()
        clock = [int(time.time())]
        with patch.object(catalog,"now",side_effect=lambda:clock[0]):
            first = self.ask_password_code()
            clock[0] += 59
            cooldown = self.client.post("/api/profile/password/code",json={})
            self.assertEqual((cooldown.status_code,cooldown.headers["Retry-After"]),(429,"1"))
            clock[0] += 1
            second = self.ask_password_code()
            self.assertNotEqual(first,second)
            def confirm(code):
                return self.client.post("/api/profile/password",json={"code":code,"new_password":"replacement secret"}).status_code
            for _ in range(5):
                self.assertEqual(confirm(first),403)
            self.assertEqual(confirm(second),403)
            with database.db() as conn:
                self.assertFalse(conn.execute("SELECT 1 FROM mail_outbox WHERE purpose='password-change-code'").fetchone())
            clock[0] += 60
            third = self.ask_password_code()
            clock[0] += 600
            self.assertEqual(confirm(third),403)

    def test_email_change_logout_and_public_recovery_invalidate_password_codes(self):
        with database.db() as conn:
            self.add_session(conn,self.uid,"current")
        self.client.cookies.set(database.COOKIE,"current")
        self.ask_password_code()
        with database.db() as conn:
            conn.execute("UPDATE users SET email='temporary@example.invalid' WHERE id=?", (self.uid,))
            conn.execute("UPDATE users SET email='owner@example.invalid' WHERE id=?", (self.uid,))
            self.assertFalse(conn.execute("SELECT 1 FROM password_change_codes").fetchone())
            self.assertFalse(conn.execute("SELECT 1 FROM mail_outbox WHERE purpose='password-change-code'").fetchone())
        with patch.object(catalog,"now",return_value=int(time.time())+61):
            self.ask_password_code()
            self.client.post("/api/auth/logout").raise_for_status()
        with database.db() as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM password_change_codes").fetchone())
            self.add_session(conn,self.uid,"replacement")
        self.client.cookies.set(database.COOKIE,"replacement")
        with patch.object(catalog,"now",return_value=int(time.time())+122):
            digits = self.ask_password_code()
            self.client.post("/api/auth/forgot-password",json={"email":"owner@example.invalid"}).raise_for_status()
            with database.db() as conn:
                link=conn.execute("SELECT token FROM mail_outbox WHERE purpose='reset'").fetchone()[0]
            self.client.post("/api/auth/reset",json={"token":link,"password":"recovered-password-fixture"}).raise_for_status()
            res=self.client.post("/api/profile/password",json={"code":digits,"new_password":"replacement secret"})
            self.assertEqual(res.status_code,401)
        with database.db() as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM password_change_codes").fetchone())
            self.assertFalse(conn.execute("SELECT 1 FROM mail_outbox WHERE purpose='password-change-code'").fetchone())

    def test_concurrent_code_redemption_updates_password_once(self):
        with database.db() as conn:
            self.add_session(conn,self.uid,"current")
        self.client.cookies.set(database.COOKIE,"current")
        code = self.ask_password_code()
        options = ["concurrent attempt one","concurrent attempt two"]
        def change(password):
            try:
                profiles._change_password((database.digest("current"),None),{"code":code,"new_password":password})
                return 200
            except HTTPException as exc:
                return exc.status_code
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(change,options))
        self.assertEqual(results.count(200),1)
        self.assertIn(next(r for r in results if r!=200),(403,409))
        with database.db() as conn:
            saved = conn.execute("SELECT password FROM users WHERE id=?",(self.uid,)).fetchone()[0]
            self.assertTrue(database.password_ok(options[results.index(200)], saved))

    def test_revocation_failure_rolls_back_password_and_code_consumption(self):
        with database.db() as conn:
            self.add_session(conn,self.uid,"current")
            self.add_session(conn,self.uid,"other-device")
        self.client.cookies.set(database.COOKIE,"current")
        values = {"code":self.ask_password_code(),"new_password":"replacement secret"}
        credentials = (database.digest("current"),None)
        with database.db() as conn:
            conn.execute("""CREATE TRIGGER simulated_failure BEFORE DELETE ON web_sessions
                            BEGIN SELECT RAISE(ABORT,'simulated failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            profiles._change_password(credentials,values)
        with database.db() as conn:
            saved = conn.execute("SELECT password FROM users WHERE id=?",(self.uid,)).fetchone()[0]
            self.assertTrue(database.password_ok(self.old,saved))
            self.assertTrue(conn.execute("SELECT 1 FROM password_change_codes WHERE user_id=?",(self.uid,)).fetchone())
            self.assertTrue(conn.execute("SELECT 1 FROM web_sessions WHERE token=?",(database.digest("other-device"),)).fetchone())
            conn.execute("DROP TRIGGER simulated_failure")
        self.assertEqual(profiles._change_password(credentials,values),{"ok":True})

    def test_avatar_save_cannot_switch_accounts_after_concurrent_logout(self):
        with database.db() as conn:
            self.add_session(conn,self.uid,"current")
            self.add_session(conn,self.other,"other-setup",True)
        def revoke(_):
            with database.db() as conn:
                conn.execute("DELETE FROM web_sessions WHERE token=?", (database.digest("current"),))
            return (b"fixture",b"fixture","fixture")
        with patch.object(profiles,"_encode_avatar",revoke), self.assertRaises(HTTPException) as denied:
            profiles._save((database.digest("current"),"setup:"+database.digest("other-setup")),
                           {"username":"请勿覆盖","avatar":{}})
        self.assertEqual(denied.exception.status_code,401)
        with database.db() as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM users WHERE username='请勿覆盖'").fetchone())
