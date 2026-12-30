"""First-boot and instance boundaries. No production mounts or external services."""
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import app
import catalog
import database
import siteinfo
from standalone import launch, manage


class SelfHostTest(unittest.TestCase):
    def setUp(self):
        self.root = root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        conf = root / ".mujian"
        self.enterContext(patch.multiple(launch, ROOT=root, CONF=conf, SITE=conf/"site.json", TOKEN=conf/"install-code"))
        for mod in (catalog, database):
            self.enterContext(patch.multiple(mod, DATA=root, DECKS=root/"decks", PUBLIC=root/"public"))
        self.enterContext(patch.dict(os.environ, {"SMTP_HOST":"", "ADMIN_EMAIL":"", "ADMIN_USERNAME":"admin"}))
        launch.prepare()
        self.settings = dict(name="实验室",url="https://Slides.Example.org:443/",email="admin@example.org",
                             siteGB=100,userGB=2, password="initial test password",
                             signup=False,mail=False,gallery=False,code=launch.TOKEN.read_text().strip())
        self.finished = False
        self.client = TestClient(launch.setup_app(lambda: setattr(self, "finished", True)),
                                 base_url="http://127.0.0.1:18280")
        self.addCleanup(self.client.close)

    def submit(self, **kwargs):
        return self.client.post("/setup", json={**self.settings, **kwargs}, headers={"Origin":"http://127.0.0.1:18280"})

    def test_claim_requires_local_secret_and_same_origin(self):
        self.assertEqual(self.client.get("/healthz").json()["status"],"setup")
        self.assertNotIn(self.settings["code"],self.client.get("/").text)
        self.assertEqual(self.client.post("/setup",json=self.settings,headers={"Origin":"https://foreign.example"}).status_code,403)
        for changes in ({"code":"x"}, {"siteGB":0}, {"userGB":101}, {"mail":False,"signup":True},
                        {"password":"short"},{"url":"https://evil.example@other.example"},{"url":"http://public.example"},
                        {"url":"https://example.org/a"},{"url":"https://example.org?foo=1"}):
            self.assertEqual(self.submit(**changes).status_code,422,changes)
        self.assertFalse(self.finished)
        self.assertFalse(launch.SITE.exists())

    def test_first_setup_persists_once_and_restart_keeps_credentials(self):
        result = self.submit()
        self.assertEqual(result.json(), {"url":"https://slides.example.org"})
        self.assertTrue(self.finished)
        self.assertFalse(launch.TOKEN.exists())
        launch.prepare()
        self.assertFalse(launch.TOKEN.exists())
        self.assertEqual(self.submit(password="another password").status_code,422)
        self.assertNotIn(self.settings["password"],launch.SITE.read_text())
        launch.activate("web")
        self.assertEqual(os.environ["MUJIAN_GALLERY"],"0")
        database.init_db()
        with database.db() as conn:
            users = conn.execute("SELECT * FROM users").fetchall()
        self.assertEqual(len(users),1)
        self.assertEqual(users[0]["quota"],2_000_000_000)
        self.assertTrue(database.password_ok(self.settings["password"],users[0]["password"]))
        self.assertFalse(database.password_ok("another password",users[0]["password"]))

    def test_configure_after_install_without_resetting_accounts_or_routing_old_secrets(self):
        self.submit().raise_for_status()
        initial = manage.summary()
        with self.assertRaises(ValueError):
            manage.configure({"signup":True})
        self.assertEqual(manage.summary(), initial)
        mail = {"mail":True, "smtpHost":"mail.example.org", "smtpFrom":"team@example.org", "signup":True}
        configured = manage.configure(mail, "test mail credential")
        self.assertNotIn("test mail credential",str(configured))
        with self.assertRaises(ValueError):
            manage.configure({"smtpHost":"other.example.org"})
        self.assertEqual(manage.summary(),configured)
        changed = manage.configure({"name":"示例站", "url":"https://team.example.org", "gallery":True, "userGB":3})
        self.assertEqual(changed["name"],"示例站")
        self.assertEqual(changed["url"],"https://team.example.org")
        self.assertEqual((launch.CONF/"smtp-password").read_text(),"test mail credential")
        self.assertTrue(changed["gallery"])
        self.assertFalse(manage.configure({"mail":False})["signup"])
        self.assertEqual((launch.CONF/"smtp-password").read_text(),"")
        self.assertFalse(launch.TOKEN.exists())
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT quota FROM users").fetchone()[0], 2_000_000_000)

    def test_adopt_existing_admin_without_overwriting_it(self):
        database.init_db(initial_admin=("kept@example.org", "keep my password", 500))
        self.assertTrue(self.client.get("/setup/status").json()["existing"])
        self.submit().raise_for_status()
        with database.db() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT email FROM users")], ["kept@example.org"])

    def test_mail_secret_never_exposed(self):
        secret = "synthetic smtp secret"
        self.submit(mail=True,signup=True,smtpHost="smtp.example.org",smtpUser="operator",
                    smtpSecurity="starttls",smtpPort=587,smtpFrom="operator@example.org",
                    smtpPassword=secret).raise_for_status()
        self.assertNotIn(secret, launch.SITE.read_text())
        launch.activate("web")
        self.assertEqual(database.secret_setting("SMTP_PASSWORD"),secret)
        self.assertTrue(siteinfo.describe()["capabilities"]["registration"])
        self.assertNotIn(secret,str(siteinfo.describe()))
        self.assertNotIn("operator",str(siteinfo.describe()))

    def test_closed_instance_keeps_receiver_and_blocks_gallery_shortcuts(self):
        self.submit().raise_for_status()
        launch.activate("web")
        appclient = TestClient(app,base_url=catalog.BASE)
        self.addCleanup(appclient.close)
        manifest = appclient.get("/api/instance").json()
        self.assertFalse(manifest["capabilities"]["gallery"])
        self.assertFalse(manifest["capabilities"]["registration"])
        self.assertEqual(manifest["origin"],catalog.BASE)
        self.assertEqual(appclient.post("/api/auth/register",json={}).status_code,403)
        self.assertEqual(appclient.get("/register").status_code,403)
        self.assertNotIn('href="/register"',appclient.get("/login").text)
        self.assertIn('href="/tv"',appclient.get("/gallery").text)
        self.assertNotIn('id="works"',appclient.get("/gallery").text)
        for url in ("/gallery/abc","/gallery/abc/cover","/api/gallery/abc/public.pptx","/api/practice/public/abc"):
            self.assertEqual(appclient.get(url).status_code,404)
        self.assertEqual(appclient.post("/api/gallery/abc/rooms").status_code,404)
        self.assertEqual(appclient.get("/api/cast/list?source=public").json()["items"],[])
        self.assertIn("benchuat",appclient.get("/about").text)
        self.assertEqual(appclient.get("/about/license").status_code,200)
        self.assertEqual(appclient.get("/about/secret").status_code,404)
