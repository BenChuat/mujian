"""Admin-only avatar inspection, scoped searches and moderation."""
import asyncio
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import app
import catalog
import database


class AdminUsers(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(database, DATA=root, DECKS=root/"decks", PUBLIC=root/"public"))
        self.enterContext(patch.dict(os.environ, {"ADMIN_EMAIL":""}))
        database.init_db()
        self.client = TestClient(app,base_url=catalog.BASE,follow_redirects=False)
        self.addCleanup(self.client.close)
        self.api = "/api/admin/users/2/avatar?v=first"
        self.url = "/admin?section=users"
        with database.db() as c:
            for uid, name in enumerate(("admin","Alice","blocked","unverified"),1):
                c.execute("""INSERT INTO users(id,username,username_key,email,password,verified,disabled,role,quota,created_at)
                    VALUES(?,?,?,?,'unused',?,?,?,1000000000,100)""",
                    (uid,name,name.casefold(),name.lower()+"@example.invalid",uid!=4,uid==3,"admin" if uid==1 else "user"))
                c.execute("INSERT INTO web_sessions VALUES(?,?,?)",(database.digest(name),uid,int(time.time())+300))
            c.execute("INSERT INTO user_avatars VALUES(2,?,?,?)",(b"picture",b"thumbnail","first"))
            c.executemany("INSERT INTO login_audit(email,ok,ip,region,at) VALUES('alice@example.invalid',?,'',?,?)",
                          [(1,"旧账号",90),(1,"江苏",150),(0,"失败记录",160)])
            c.execute("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                         VALUES('doc',2,'demo','pptx',12000000,'ready',150,150)""")

    def login(self, name="admin"):
        self.client.cookies.set(database.COOKIE,name)

    def test_admin_and_deck_writes_never_use_the_socket_event_loop(self):
        self.login()
        def checked_db():
            with self.assertRaises(RuntimeError):
                asyncio.get_running_loop()
            return database.db()
        with database.db() as c:
            c.execute("INSERT INTO publications(id,deck_id,title,state,pages,created_at) VALUES('demo','doc','Title','pending',1,0)")
        with patch.object(catalog,"db",checked_db),patch.object(catalog,"password_hash",return_value="unused"):
            for url, values in (
                    ("/api/admin/users",{"email":"other@example.invalid","password":"test-pass-123"}),
                    ("/api/admin/users/2",{"quota_gb":2}),
                    ("/api/admin/review/demo",{"action":"approve"})):
                self.assertEqual(self.client.post(url,json=values).status_code,200)
            self.login("Alice")
            self.assertEqual(self.client.post("/api/decks/doc/rename",json={"title":"New"}).status_code,200)

    def test_malformed_edits(self):
        self.login()
        self.assertEqual(self.client.post("/api/admin/users/2",json={"disabled":[]}).status_code,422)
        self.assertEqual(self.client.post("/api/admin/review/abc",json={"action":{}}).status_code,422)
        self.assertEqual(self.client.post("/api/admin/users/2",content=b"x"*16400).status_code,413)

    def test_access_and_revisions(self):
        for status in (401,403):
            self.assertEqual(self.client.get(self.url).status_code,status)
            self.assertEqual(self.client.get(self.api).status_code,status)
            self.assertEqual(self.client.delete(self.api).status_code,status)
            self.login("Alice")
        self.login()
        for suffix,content in (("",b"picture"),("&size=small",b"thumbnail")):
            response=self.client.get(self.api+suffix)
            self.assertEqual(response.content,content)
            self.assertEqual(response.headers["content-type"],"image/png")
            self.assertIn("no-store",response.headers["cache-control"])
        self.assertEqual(self.client.get(self.api+"&size=huge").status_code,422)
        self.assertEqual(self.client.delete(self.api,headers={"Origin":"https://elsewhere.invalid"}).status_code,403)
        with database.db() as c:
            c.execute("UPDATE user_avatars SET revision='new' WHERE user_id=2")
        self.assertEqual(self.client.get(self.api).status_code,404)
        self.assertEqual(self.client.delete(self.api).status_code,409)
        new=self.api.replace("first","new")
        self.assertEqual(self.client.get(new).content,b"picture")
        self.assertTrue(self.client.delete(new).json()["refresh"])
        self.assertEqual(self.client.get(new).status_code,404)
        self.login("Alice")
        self.assertIn("image/svg+xml",self.client.get("/api/profile/avatar").headers["content-type"])
        with database.db() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM decks WHERE owner_id=2").fetchone()[0],1)

    def test_scoped_filters_and_usage(self):
        self.login()
        for group,uid in (("custom",2),("disabled",3),("pending",4)):
            res=self.client.get(self.url+"&users_filter="+group)
            self.assertEqual(res.status_code,200)
            self.assertEqual(res.text.count('class="user-entry"'),1)
            self.assertIn(f'data-uid="{uid}"',res.text)
        html=self.client.get(self.url+"&users_q=ＡＬＩＣＥ&users_filter=custom").text
        for text in ("江苏","12.0 MB","avatar?v=first&amp;size=small"):
            self.assertIn(text,html)
        for text in ("旧账号","失败记录","blocked@example.invalid"):
            self.assertNotIn(text,html)
        self.assertIn("没有符合搜索条件的用户",self.client.get(self.url+"&users_filter=pending&users_q=alice").text)
        with database.db() as c:
            c.executemany("INSERT INTO users(email,password,verified,quota,created_at) VALUES(?,'unused',1,0,1)",
                          [(f"new{i}@example.invalid",) for i in range(51)])
        html=self.client.get(self.url+"&users_q=new&users_view=avatars&users_page=99").text
        self.assertEqual(html.count('class="user-entry"'),1)
        self.assertIn("第 2 / 2 页",html)
        self.assertIn("users_q=new&amp;users_view=avatars&amp;users_page=1",html)

    def test_disabled_account_can_still_be_reviewed_and_admin_is_protected(self):
        self.login()
        self.assertEqual(self.client.post("/api/admin/users/2",json={"disabled":True}).status_code,200)
        self.assertEqual(self.client.get(self.api).status_code,200)
        self.assertEqual(self.client.post("/api/admin/users/1",json={"disabled":True}).status_code,409)
        self.assertEqual(self.client.delete("/api/admin/users/1").status_code,409)
