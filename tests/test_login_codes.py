"""Scoped, single-use email codes, administrative login and precise outbox cleanup."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import app
import catalog
import database


class LoginCodes(unittest.TestCase):
    password = "isolated fixture password"
    request_path = "/api/auth/login-code/request"
    verify_path = "/api/auth/login-code"

    @classmethod
    def setUpClass(cls):
        cls.saved = database.password_hash(cls.password)

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for module in (database,catalog):
            self.enterContext(patch.multiple(module,DATA=root,DECKS=root/"decks",PUBLIC=root/"public"))
        self.enterContext(patch.dict(os.environ,{"SMTP_HOST":"isolated.invalid","ADMIN_EMAIL":""}))
        self.time = int(time.time())
        self.enterContext(patch.object(catalog,"now",side_effect=lambda:self.time))
        self.enterContext(patch.object(catalog,"locate",return_value="测试地区"))
        database.init_db()
        self.client = TestClient(app,base_url=catalog.BASE,follow_redirects=False)
        self.addCleanup(self.client.close)

    def user(self, email, *, role="user", verified=1, disabled=0, completed=1):
        with database.db() as conn:
            return conn.execute("""INSERT INTO users(email,password,role,verified,disabled,profile_completed,quota,created_at)
                VALUES(?,?,?,?,?,?,1024,0)""",(email,self.saved,role,verified,disabled,completed)).lastrowid

    def request_code(self, email, scope="user"):
        return self.client.post(self.request_path,json={"email":email,"scope":scope})

    def outbox(self, uid, scope="user"):
        with database.db() as conn:
            return conn.execute("""SELECT m.* FROM mail_outbox m JOIN login_codes k ON k.nonce=m.login_challenge
                               WHERE k.user_id=? AND k.scope=?""",(uid,scope)).fetchone()

    def redeem(self, email, code, scope="user", **values):
        return self.client.post(self.verify_path,json={"email":email,"code":code,"scope":scope,**values})

    def test_neutral_requests_cooldown_resend_and_expiry(self):
        active="active@example.invalid"
        uid=self.user(active)
        self.user("pending@example.invalid",verified=0)
        self.user("disabled@example.invalid",disabled=1)
        good=self.request_code(active)
        self.assertEqual(good.status_code,200)
        original=self.outbox(uid)
        self.assertRegex(original["token"],r"^[0-9]{6}$")
        for email,scope in (("pending@example.invalid","user"),("disabled@example.invalid","user"),
                            ("unknown@example.invalid","user"),(active,"admin")):
            response=self.request_code(email,scope)
            self.assertEqual((response.status_code,response.json()),(200,good.json()))
        self.time+=59
        self.assertEqual(self.request_code(active).json(), good.json())
        self.assertEqual(self.outbox(uid)["login_challenge"], original["login_challenge"])
        self.time+=1
        self.request_code(active).raise_for_status()
        latest=self.outbox(uid)
        self.assertNotEqual(latest["token"], original["token"])
        with database.db() as conn:
            proof=conn.execute("SELECT proof,expires FROM login_codes WHERE user_id=?",(uid,)).fetchone()
            self.assertNotEqual(proof["proof"],latest["token"])
            self.assertEqual(proof["expires"],self.time+600)
            self.assertFalse(catalog.outbox_is_current(conn,original))
            self.assertTrue(catalog.outbox_is_current(conn,latest))
            self.assertEqual(conn.execute("SELECT count(*) FROM mail_outbox").fetchone()[0],1)
        self.assertEqual(self.redeem(active,original["token"]).status_code,401)
        self.time+=600
        self.assertEqual(self.redeem(active,latest["token"]).status_code,401)
        catalog.housekeeping()
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM login_codes").fetchone()[0],0)
            self.assertEqual(conn.execute("SELECT count(*) FROM mail_outbox").fetchone()[0],0)

    def test_admin_scope_cannot_be_borrowed_and_roles_are_enforced(self):
        address="admin@example.invalid"
        admin=self.user(address,role="admin")
        normal=self.user("member@example.invalid")
        self.assertEqual(self.client.get("/admin/login").status_code,200)
        self.request_code(address).raise_for_status()
        self.request_code(address,"admin").raise_for_status()
        personal=self.outbox(admin)["token"]
        special=self.outbox(admin,"admin")["token"]
        self.assertNotEqual(personal,special)
        self.assertEqual(self.redeem(address,personal,"admin").status_code,401)
        self.assertEqual(self.redeem(address,special,"admin",next="/profile").json()["redirect"],"/admin")
        self.assertEqual(self.client.get("/admin/login").headers["location"],"/admin")
        self.client.post("/api/auth/logout")
        self.assertEqual(self.redeem(address,personal).json()["redirect"],"/admin")
        self.client.post("/api/auth/logout")
        denied=self.client.post("/api/auth/admin-login",json={"identifier":"member@example.invalid","password":self.password})
        self.assertEqual(denied.status_code,401)
        with database.db() as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM web_sessions WHERE user_id=?",(normal,)).fetchone())
        self.client.post("/api/auth/login",json={"email":"member@example.invalid","password":self.password}).raise_for_status()
        self.assertEqual(self.client.get("/admin/login").status_code,403)
        self.assertEqual(self.client.get("/admin").status_code,403)
        self.client.post("/api/auth/logout")
        success=self.client.post("/api/auth/admin-login",json={"identifier":address,"password":self.password,"next":"/admin?section=audit"})
        self.assertEqual(success.json()["redirect"],"/admin?section=audit")

    def test_unified_code_continues_private_links_and_rejects_invalid_targets(self):
        for role, default in (("admin", "/admin"), ("user", "/library")):
            email = role + "@example.invalid"
            uid = self.user(email,role=role)
            for target, expected in (("/decks/ab12?view=slides#notes","/decks/ab12?view=slides#notes"),
                                     ("https://elsewhere.invalid", default), ("/login", default),
                                     ("/admin/rooms", "/admin/rooms" if role=="admin" else "/library")):
                with self.subTest(role=role,target=target):
                    self.request_code(email).raise_for_status()
                    result = self.redeem(email,self.outbox(uid)["token"],next=target)
                    self.assertEqual(result.json()["redirect"],expected)
                    self.time += 61

    def test_one_concurrent_delivery_and_redemption(self):
        email="fresh@example.invalid"
        uid=self.user(email,completed=0)
        jobs=4
        # Avoid starting app lifespan/SMTP when creating the independent test clients.
        def post_isolated(path, payload):
            client=TestClient(app,base_url=catalog.BASE,follow_redirects=False)
            try:
                return client.post(path,json=payload)
            finally:
                client.close()
        with ThreadPoolExecutor(jobs) as pool:
            sent=list(pool.map(lambda _:post_isolated(self.request_path,{"email":email}),range(jobs)))
        self.assertEqual([r.status_code for r in sent],[200]*jobs)
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM login_codes").fetchone()[0],1)
            self.assertEqual(conn.execute("SELECT count(*) FROM mail_outbox").fetchone()[0],1)
        digits=self.outbox(uid)["token"]
        body={"email":email,"code":digits,"next":"/library?q=demo"}
        with ThreadPoolExecutor(jobs) as pool:
            attempts=list(pool.map(lambda _:post_isolated(self.verify_path,body),range(jobs)))
        self.assertEqual(sorted(r.status_code for r in attempts),[200,401,401,401])
        winner=next(r for r in attempts if r.status_code==200)
        self.assertTrue(winner.cookies.get(database.SETUP_COOKIE))
        self.assertTrue(winner.json()["redirect"].startswith("/profile/setup?"))
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM web_sessions WHERE token GLOB 'setup:*'").fetchone()[0],1)
            self.assertEqual(conn.execute("SELECT count(*) FROM mail_outbox").fetchone()[0],0)
            audits=conn.execute("SELECT ok,email,region FROM login_audit").fetchall()
            self.assertEqual(sorted(r["ok"] for r in audits),[0,0,0,1])
            self.assertTrue(all((r["email"],r["region"])==(email,"测试地区") for r in audits))

    def test_attempt_limit_and_credential_changes_revoke_email(self):
        address="lock@example.invalid"
        uid=self.user(address)
        self.request_code(address)
        old=self.outbox(uid)
        wrong="000001" if old["token"]=="000000" else "000000"
        for _ in range(5):
            self.assertEqual(self.redeem(address,wrong).status_code,401)
        self.assertEqual(self.redeem(address,old["token"]).status_code,401)
        self.assertIsNone(self.outbox(uid))
        for column, value, original in (("password", "replaced", self.saved),("email","renamed@example.invalid",address),
                                        ("disabled",1,0),("role","admin","user"),("verified",0,1)):
            self.time+=61
            self.request_code(address).raise_for_status()
            pending=self.outbox(uid)
            with database.db() as conn:
                conn.execute(f"UPDATE users SET {column}=? WHERE id=?", (value,uid))
                conn.execute(f"UPDATE users SET {column}=? WHERE id=?", (original,uid))
                self.assertFalse(catalog.outbox_is_current(conn,pending))
            self.assertIsNone(self.outbox(uid))
            self.assertEqual(self.redeem(address,pending["token"]).status_code,401)

    def test_housekeeping_validates_exact_link_and_code(self):
        uid=self.user("queue@example.invalid")
        self.request_code("queue@example.invalid").raise_for_status()
        code=self.outbox(uid)
        with database.db() as conn:
            user=conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            catalog.issue_mail(conn,user,"reset")
            fresh=conn.execute("SELECT * FROM mail_outbox WHERE purpose='reset'").fetchone()
            conn.execute("INSERT INTO mail_outbox(user_id,recipient,purpose,token,next_at) VALUES(?,?,'reset','expired-link',0)",
                         (uid,user["email"]))
        catalog.housekeeping()
        with database.db() as conn:
            self.assertTrue(catalog.outbox_is_current(conn,code))
            self.assertTrue(catalog.outbox_is_current(conn,fresh))
            self.assertEqual(conn.execute("SELECT count(*) FROM mail_outbox").fetchone()[0],2)
            conn.execute("UPDATE mail_outbox SET token='broken' WHERE id=?",(code["id"],))
        catalog.housekeeping()
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM mail_outbox").fetchone()[0],1)

    def test_existing_outbox_migrates_without_losing_pending_reset(self):
        email = "legacy@example.invalid"
        uid = self.user(email)
        with database.db() as conn:
            user = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            catalog.issue_mail(conn, user, "reset")
            earlier = conn.execute("SELECT id,token FROM mail_outbox").fetchone()
            # Recreate the pre-code schema around an outstanding real reset message.
            conn.execute("DROP TRIGGER users_revoke_login_codes")
            conn.execute("DROP TABLE login_codes")
            conn.execute("DROP INDEX outbox_login_challenge")
            conn.execute("ALTER TABLE mail_outbox DROP COLUMN login_challenge")
        database.init_db()
        database.init_db()
        with patch.object(catalog.secrets, "randbelow", return_value=7):
            self.request_code(email).raise_for_status()
        self.assertEqual(self.outbox(uid)["token"], "000007")
        catalog.housekeeping()
        with database.db() as conn:
            reset = conn.execute("SELECT * FROM mail_outbox WHERE purpose='reset'").fetchone()
            self.assertEqual((reset["id"],reset["token"]), (earlier["id"],earlier["token"]))
            self.assertTrue(catalog.outbox_is_current(conn,reset))
        self.redeem(email,"000007").raise_for_status()

    def test_rate_limits_known_and_unknown_addresses_equally(self):
        address="known@example.invalid"
        self.user(address)
        for email in (address,"absent@example.invalid"):
            for _ in range(8):
                self.assertEqual(self.request_code(email).status_code,200)
            blocked=self.request_code(email)
            self.assertEqual(blocked.status_code,429)
            self.assertTrue(int(blocked.headers["Retry-After"])>0)
