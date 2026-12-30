"""The app, help pages and receiver are separate from protected PPT downloads."""
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import app
import catalog
import database


class PublicIntro(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.apk = root / "mujian-1.0.apk"
        self.apk.write_bytes(b"test package")
        self.enterContext(patch.object(catalog, "ANDROID_DIR", root))
        self.enterContext(patch.multiple(database, DATA=root, DECKS=root/"decks", PUBLIC=root/"public"))
        self.enterContext(patch.dict(os.environ, {"ADMIN_EMAIL": ""}))
        database.init_db()
        self.client = TestClient(app, base_url=catalog.BASE, follow_redirects=False)
        self.addCleanup(self.client.close)

    def test_home_exposes_both_devices_and_guide_before_works(self):
        self.assertEqual(self.client.get("/").headers["location"], "/gallery")
        response = self.client.get("/gallery")
        self.assertEqual(response.status_code, 200)
        home = response.text.split('<main id="main"', 1)[1].split('id="works"', 1)[0]
        for href in ("/tv", "/app", "/guide", "/mobile"):
            self.assertIn(f'href="{href}"', home)
        self.assertIn("8 位放映码", home)
        self.assertIn('data-public-url="' + catalog.BASE + '/app"', home)
        for path in ("/tv", "/mobile", "/guide", "/app"):
            self.assertEqual(self.client.get(path).status_code, 200)
        self.assertIsNone(self.client.cookies.get(database.COOKIE))

    def test_guide_explains_both_flows_without_creating_a_room(self):
        page = self.client.get("/guide").text
        for text in ("8 位放映码", "6 位配对码", "手机选稿", "电脑选稿",
                     'href="/gallery#works"', 'href="/tv"', 'href="/mobile"'):
            self.assertIn(text, page)
        self.assertNotIn("/api/rooms", page)
        self.assertNotIn("/api/cast/start", page)
        self.assertNotIn('class="welcome-grid"', self.client.get("/gallery?q=focus").text)
        self.assertNotIn('class="welcome-grid"', self.client.get("/gallery?p=2").text)

    def test_guide_practice_is_a_static_three_page_example(self):
        page = self.client.get("/guide").text
        self.assertIn('data-practice="demo"', page)
        self.assertIn('id="practice-view"', page)
        base = "/static/practice-demo/"
        slides = self.client.get(base+"forest.json").json()["pages"]
        self.assertEqual([slide["n"] for slide in slides], [1, 2, 3])
        for slide in slides:
            self.assertTrue(slide["notes"].strip())
            image = self.client.get(base+str(slide["n"])+".svg")
            self.assertEqual(image.status_code, 200)
            self.assertIn("image/svg+xml", image.headers["content-type"])
        self.assertIsNone(self.client.cookies.get(database.COOKIE))

    def test_public_code_uses_only_configured_page_and_apk_matches_digest(self):
        page = self.client.get("/app?note=not-for-a-phone").text
        self.assertIn('data-public-url="' + catalog.BASE + '/app"', page)
        self.assertNotIn("not-for-a-phone", page)
        self.assertIn('href="/android"', page)
        self.assertEqual(self.client.head("/android").status_code, 200)
        response = self.client.get("/android")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/vnd.android.package-archive")
        self.assertIn("Mujian-1.0.apk", response.headers["content-disposition"])
        self.assertEqual(response.content, self.apk.read_bytes())
        self.assertIn(sha256(response.content).hexdigest(), page)
        # Distribution can be republished without restarting the server.
        newer = self.apk.with_suffix(".new")
        newer.write_bytes(b"next package")
        newer.replace(self.apk)
        newer_data = self.apk.read_bytes()
        self.assertIn(sha256(newer_data).hexdigest(), self.client.get("/app").text)
        self.assertEqual(self.client.get("/android").content, newer_data)

    def test_android_version_pointer_is_public_consistent_and_atomic(self):
        legacy=self.client.get("/api/android/update").json()
        self.assertEqual(legacy["code"],10000)
        new=self.apk.with_name("mujian-1.1.0.apk")
        new.write_bytes(b"new signed build")
        manifest=new.with_name("mujian-android.json")
        package=dict(code=10100,version="1.1.0",size=new.stat().st_size,min_sdk=26,notes="更新说明",
                     sha256=sha256(new.read_bytes()).hexdigest())
        manifest.write_text(json.dumps(package))
        info=self.client.get("/api/android/update")
        self.assertEqual(info.json(),package)
        self.assertEqual(info.headers["cache-control"],"no-store")
        self.assertEqual(self.client.get("/android?code=10000").status_code,409)
        self.assertEqual(self.client.get("/android?code=10100").content,new.read_bytes())
        self.assertEqual(self.client.get("/android").content,new.read_bytes())
        self.assertIsNone(self.client.cookies.get(database.COOKIE))
        self.assertIn(package["sha256"],self.client.get("/app").text)
        manifest.write_text(json.dumps(dict(package,code=20000,version="2.0.0")))
        native=new.with_name("mujian-2.0.0.apk")
        native.write_bytes(new.read_bytes())
        try:
            page=self.client.get("/app").text
            self.assertIn("Android 原生界面",page)
            self.assertIn("我的 → 使用指南",page)
            self.assertNotIn("需要联网加载手机控制器",page)
        finally:
            native.unlink()
            manifest.write_text(json.dumps(package))
        self.assertIn('data-android-code="10100"',self.client.get("/mobile",headers={"User-Agent":"MujianApp/1.0"}).text)
        self.assertNotIn('data-android-code',self.client.get("/tv").text)
        for changes in (dict(code=True),dict(version="../1.1.0"),dict(min_sdk=1),dict(notes=0),
                        dict(size=32),dict(sha256="f"*64),dict(version="1.2.0")):
            manifest.write_text(json.dumps(dict(package,**changes)))
            self.assertEqual(self.client.get("/api/android/update").status_code,503,changes)
            self.assertEqual(self.client.get("/android").status_code,404)
        for malformed in ("null","bad JSON","[]"+" "*8193):
            manifest.write_text(malformed)
            self.assertEqual(self.client.get("/api/android/update").status_code,503)
        manifest.write_text(json.dumps(package))
        new.write_bytes(b"changed in place")
        self.assertEqual(self.client.get("/android").status_code,404)
        self.assertNotIn('href="/android"',self.client.get("/app").text)

    def test_web_fallback_if_package_is_missing_or_empty(self):
        self.apk.unlink()
        for case in ("missing", "empty"):
            if case == "empty":
                self.apk.touch()
            with self.subTest(case=case):
                self.assertEqual(self.client.get("/android").status_code, 404)
                for path in ("/gallery", "/app", "/guide"):
                    page = self.client.get(path)
                    self.assertEqual(page.status_code, 200)
                    self.assertIn('href="/mobile"', page.text)
                    self.assertNotIn('href="/android"', page.text)
                    self.assertNotIn("下载 Android", page.text)

    def test_native_returns_to_controller_and_ios_prioritizes_web(self):
        native = self.client.get("/app", headers={"User-Agent": "Android MujianApp/1.0"}).text
        self.assertIn('href="/mobile"', native)
        self.assertNotIn('href="/android"', native)
        ios = self.client.get("/app", headers={"User-Agent": "iPhone"}).text
        self.assertLess(ios.index('href="/mobile"'), ios.index('href="/android"'))
        self.assertIn("iPhone", ios)
