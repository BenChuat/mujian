from pathlib import Path
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import app
import catalog
import database


class AccountLogin(unittest.TestCase):
    password = "a-test-password-of-our-own"

    @classmethod
    def setUpClass(cls):
        cls.password_hash = database.password_hash(cls.password)

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for module in (database, catalog):
            self.enterContext(patch.multiple(module, DATA=root, DECKS=root/"decks", PUBLIC=root/"public"))
        self.enterContext(patch.dict(os.environ, {"ADMIN_EMAIL":"", "SMTP_HOST":"offline.invalid"}))
        database.init_db()
        self.client = TestClient(app, base_url=catalog.BASE, follow_redirects=False)
        self.addCleanup(self.client.close)

    def add_account(self, email, complete=True):
        with database.db() as conn:
            uid = conn.execute("""INSERT INTO users(email,password,quota,created_at,verified,profile_completed)
                VALUES(?,?,100,0,1,?)""",(email,self.password_hash,int(complete))).lastrowid
            return conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

    def test_pending_login_only_grants_setup_and_preserves_internal_destination(self):
        user = self.add_account("new@example.invalid", complete=False)
        response = self.client.post("/api/auth/login", json={"email":user["email"],
                "password":self.password, "next":"/library?q=slides"})
        self.assertEqual(response.json()["redirect"], "/profile/setup?next=%2Flibrary%3Fq%3Dslides")
        self.assertNotIn(database.COOKIE, self.client.cookies)
        token = self.client.cookies[database.SETUP_COOKIE]
        self.assertEqual(self.client.get("/library").headers["location"], "/profile/setup")
        self.assertEqual(self.client.get("/admin",headers={"Accept":"text/html"}).headers["location"],
                         "/profile/setup")
        with database.db() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM web_sessions WHERE token=?", (database.digest(token),)).fetchone())
        self.assertEqual(self.client.post("/api/auth/logout").status_code,200)
        with database.db() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM web_sessions WHERE user_id=?", (user["id"],)).fetchone())

    def test_login_cannot_reissue_a_session_after_credentials_changed_while_hashing(self):
        user = self.add_account("race@example.invalid")
        def change_password_during_verification(*args):
            with database.db() as conn:
                conn.execute("UPDATE users SET password='replaced' WHERE id=?", (user["id"],))
            return True
        with patch.object(catalog, "password_ok", change_password_during_verification):
            response = self.client.post("/api/auth/login",json={"identifier":user["username"],"password":self.password})
        self.assertEqual(response.status_code, 401)
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM web_sessions").fetchone()[0], 0)

    def test_new_email_requires_confirmation_and_cannot_take_an_existing_address(self):
        user = self.add_account("old@example.invalid")
        self.client.post("/api/auth/login", json={"identifier":user["username"],"password":self.password}).raise_for_status()
        endpoint = "/api/profile/email"
        new_email = "changed@example.invalid"
        self.assertEqual(self.client.post(endpoint,json={"new_email":new_email,"current_password":"wrong"}).status_code,403)
        self.client.post(endpoint,json={"new_email":new_email,"current_password":self.password}).raise_for_status()
        with database.db() as conn:
            mail = conn.execute("SELECT recipient,token FROM mail_outbox WHERE purpose='change-email'").fetchone()
            self.assertEqual(mail["recipient"], new_email)
            self.assertEqual(conn.execute("SELECT email FROM users WHERE id=?", (user["id"],)).fetchone()[0],user["email"])
        self.assertEqual(self.client.post("/api/auth/reset",json={"token":mail["token"],"password":self.password}).status_code,400)
        self.add_account(new_email)
        self.assertEqual(self.client.post("/api/auth/verify",json={"token":mail["token"]}).status_code,409)
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT email FROM users WHERE id=?", (user["id"],)).fetchone()[0],user["email"])

    def test_password_recovery_revokes_unconfirmed_email_change(self):
        user = self.add_account("recover@example.invalid")
        self.client.post("/api/auth/login",json={"identifier":user["email"],"password":self.password}).raise_for_status()
        self.client.post("/api/profile/email",json={"new_email":"newer@example.invalid",
                         "current_password":self.password}).raise_for_status()
        self.client.post("/api/auth/forgot-password",json={"email":user["email"]}).raise_for_status()
        with database.db() as conn:
            tokens = dict(conn.execute("SELECT purpose,token FROM mail_outbox"))
        self.client.post("/api/auth/reset",json={"token":tokens["reset"],"password":"different-test-password"}).raise_for_status()
        self.assertEqual(self.client.post("/api/auth/verify",json={"token":tokens["change-email"]}).status_code,400)
        self.assertEqual(self.client.get("/profile").status_code,401)

    def test_redirect_remains_on_site(self):
        for target in ("//example.invalid", "/%2fexample.invalid", "/%5cexample.invalid", "/%0d", "/profile/setup?next=/profile/setup", "https://example.invalid"):
            with self.subTest(target=target):
                self.assertEqual(catalog.safe_next(target), "/library")
        self.assertEqual(catalog.safe_next("/history/deck?page=2#notes"), "/history/deck?page=2#notes")

    def test_unified_login_and_existing_session_follow_account_role(self):
        guest = self.client.get("/login")
        self.assertEqual(guest.status_code, 200)
        self.assertNotIn('href="/admin/login', guest.text)
        self.assertIn('action="/api/auth/login"', guest.text)
        self.assertIn('action="/api/auth/login-code"', guest.text)
        self.assertIn('href="/register"', guest.text)
        self.assertEqual(self.client.get("/").headers["location"], "/gallery")
        for role, home in (("admin", "/admin"), ("user", "/library")):
            with self.subTest(role=role):
                user = self.add_account(role+"@example.invalid")
                with database.db() as conn:
                    conn.execute("UPDATE users SET role=? WHERE id=?", (role,user["id"]))
                credentials = {"identifier":user["username"],"password":self.password}
                self.assertEqual(self.client.post("/api/auth/login",json=credentials).json()["redirect"], home)
                target = "/decks/ab12?view=slides#notes"
                self.assertEqual(self.client.post("/api/auth/login",json={**credentials,"next":target}).json()["redirect"],target)
                self.assertEqual(self.client.post("/api/auth/login",json={**credentials,"next":"/%2felsewhere.invalid"}).json()["redirect"],home)
                for target in (target, "/profile", "/library", "/library?q=slides"):
                    self.assertEqual(self.client.get("/login",params={"next":target}).headers["location"],target)
                self.assertEqual(self.client.get("/login").headers["location"], home)
                self.assertEqual(self.client.get("/").headers["location"], home)
                self.assertEqual(self.client.get("/login",params={"next":"https://elsewhere.invalid"}).headers["location"], home)
                self.assertEqual(self.client.get("/login",params={"next":"/admin/rooms"}).headers["location"],
                                 "/admin/rooms" if role=="admin" else "/library")
                if role=="admin":
                    self.assertEqual(self.client.get("/admin/login",params={"next":"/profile"}).headers["location"],"/admin")
                    self.assertEqual(self.client.post("/api/auth/admin-login",json={**credentials,"next":"/profile"}).json()["redirect"],"/admin")
                self.client.post("/api/auth/logout").raise_for_status()

    def test_first_admin_login_keeps_setup_gate_and_its_dashboard_destination(self):
        user = self.add_account("new-admin@example.invalid",complete=False)
        with database.db() as conn:
            conn.execute("UPDATE users SET role='admin' WHERE id=?", (user["id"],))
        credentials = {"identifier":user["email"],"password":self.password}
        setup = "/profile/setup?next=%2Fadmin"
        self.assertEqual(self.client.post("/api/auth/login",json=credentials).json()["redirect"],setup)
        self.assertNotIn(database.COOKIE,self.client.cookies)
        self.assertEqual(self.client.get("/login").headers["location"],setup)
        self.assertEqual(self.client.get("/").headers["location"],setup)
        form = self.client.get(setup)
        self.assertIn('value="/admin"',form.text)
        saved = self.client.post("/api/profile",json={"username":user["username"],"next":"/admin"})
        self.assertEqual(saved.json()["redirect"], "/admin")
        self.assertIn(database.COOKIE,self.client.cookies)

    def test_configured_bootstrap_and_native_admin_logout(self):
        settings = {"ADMIN_EMAIL":"office@example.invalid", "ADMIN_USERNAME":"admin",
                    "ADMIN_PASSWORD":"fixture123", "ADMIN_PASSWORD_FILE":""}
        with patch.dict(os.environ, settings):
            database.init_db()
            with patch.dict(os.environ, {"ADMIN_PASSWORD":"unused-on-restart"}):
                database.init_db()
        self.assertEqual(self.client.get("/admin", headers={"Accept":"text/html"}).headers["location"],
                         "/login?next=%2Fadmin")
        response = self.client.post("/api/auth/admin-login",
                                    json={"identifier":"admin","password":settings["ADMIN_PASSWORD"]})
        self.assertEqual(response.json()["redirect"],"/admin")
        cookie = self.client.cookies[database.COOKIE]
        navigation = {"origin":"null","sec-fetch-site":"same-origin","sec-fetch-mode":"navigate"}
        for headers in ({"origin":"null"}, dict(navigation, **{"sec-fetch-site":"cross-site"}),
                        dict(navigation, **{"sec-fetch-mode":"cors"})):
            self.assertEqual(self.client.post("/logout",headers=headers).status_code,403)
        self.assertEqual(self.client.post("/api/auth/logout",headers=navigation).status_code,403)
        result = self.client.post("/logout",headers=navigation)
        self.assertEqual(result.status_code,303)
        self.assertEqual(result.headers["location"],"/login")
        self.assertNotIn(database.COOKIE, self.client.cookies)
        with database.db() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM web_sessions WHERE token=?",
                                            (database.digest(cookie),)).fetchone())
