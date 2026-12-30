"""Private per-page review for completed shows, including pre-timing archives."""
import json
import os
import secrets
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import database
import rooms


class ArchiveTimingTest(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        root = Path(stack.enter_context(TemporaryDirectory()))
        for field, value in {"DATA":root, "DECKS":root/"decks", "PUBLIC":root/"public"}.items():
            stack.enter_context(patch.object(database, field, value))
        stack.enter_context(patch.object(rooms, "DATA", root))
        stack.enter_context(patch.dict(os.environ, {"ADMIN_EMAIL":""}))
        database.init_db()
        rooms.init_rooms()
        self.deck = "private-deck"
        self.room = "ended-review-session"
        self.old = "legacy-review-session"
        self.live = "live-review-session"
        self.notes_marker = "保密讲稿"
        slides = []
        for number in range(1, 32):
            slides.append({"title":f"研究结果 {number}", "image":f"{number}.png", "width":640,
                           "height":360, "hidden":number in (2,10),
                           "notes":f"{self.notes_marker} {number}\n<script>研究</script>" if number != 3 else ""})
        folder = root/"decks"/self.deck/"render"
        folder.mkdir(parents=True)
        (folder/"manifest.json").write_text(json.dumps({"slides":slides}))
        self.owner = secrets.token_urlsafe(16)
        self.foreign = secrets.token_urlsafe(16)
        now = int(time.time())
        with database.db() as c:
            for uid, token, role in ((1,self.owner,"user"), (2,self.foreign,"admin")):
                c.execute("INSERT INTO users(id,email,password,role,quota,verified,created_at) VALUES(?,?,'x',?,10000,1,?)",
                          (uid,f"member{uid}@example.invalid",role,now))
                c.execute("INSERT INTO web_sessions VALUES(?,?,?)",(database.digest(token),uid,now+3600))
            c.execute("INSERT INTO decks(id,owner_id,title,status,size,ext,created_at,updated_at) VALUES(?,1,'课件','ready',42,'pdf',?,?)",
                      (self.deck,now,now))
            for rid, ended in ((self.room,now), (self.old,now-5), (self.live,None)):
                state = rooms.initial()
                state.pop("timing", None)
                state["ended"] = ended is not None
                state["ink"] = {"26":[{"id":"dot","color":"#5255ca","width":.005,"points":[[.4,.5]]}]}
                if rid == self.room:
                    # Stored values already include return visits. Hidden-page data from an
                    # older manifest must never enter totals or the page list.
                    state["timing"] = {"version":4,"since":None,"pages":{"0":92500,"2":0,"25":1,"26":33500,"1":900000}}
                c.execute("INSERT INTO rooms(id,deck_id,owner_id,created,ended,state,remote) VALUES(?,?,1,?,?,?,?)",
                          (rid,self.deck,now-300,ended,json.dumps(state),rooms.digest("test-remote")))
        app = FastAPI()
        app.include_router(rooms.router)
        self.client = self.enterContext(TestClient(app))
        self.client.cookies.set(database.COOKIE,self.owner)

    def test_total_statuses_pagination_and_versioned_notes(self):
        base = "/archive/"+self.room
        first = self.client.get(base+"?view=timing")
        self.assertEqual(first.status_code,200)
        self.assertIn("no-store",first.headers["cache-control"])
        self.assertEqual(first.text.count("累计排练用时（不含暂停）"),1)
        for value in ("2 分 06 秒","1 分 32 秒","不足 1 秒","0 秒","未讲"):
            self.assertIn(value,first.text)
        self.assertNotIn('id="p2"',first.text)
        self.assertNotIn('id="p10"',first.text)
        self.assertNotIn('id="p27"',first.text)
        self.assertNotIn(self.notes_marker,first.text)
        second = self.client.get(base+"?view=timing&page=2")
        self.assertIn('id="p27"',second.text)
        self.assertIn('href="'+base+'/notes/27?source=timing"',second.text)
        note = self.client.get(base+"/notes/27")
        self.assertIn("no-store",note.headers["cache-control"])
        self.assertIn(self.notes_marker+" 27", note.text)
        self.assertNotIn(self.notes_marker+" 26", note.text)
        self.assertIn("&lt;script&gt;研究&lt;/script&gt;",note.text)
        self.assertIn("view=timing&amp;page=2#p27",note.text)
        self.assertIn("view=all&amp;page=3#p27",note.text)
        first_note = self.client.get(base+"/notes/1")
        self.assertIn("notes/3?source=timing",first_note.text)
        self.assertNotIn("notes/2?",first_note.text)
        self.assertEqual(self.client.get(base+"/notes/2").status_code,404)
        self.assertEqual(self.client.get(base+"/notes/32").status_code,404)
        self.assertIn("此页没有填写演讲稿", self.client.get(base+"/notes/3").text)
        marked = self.client.get(base+"?view=marked")
        self.assertIn('notes/27?source=marked',marked.text)
        self.assertIn("<circle ",marked.text)
        self.assertIn("view=marked&amp;page=1#p27",self.client.get(base+"/notes/27?source=marked").text)

    def test_legacy_and_live_sessions(self):
        old_url="/archive/"+self.old
        text=self.client.get(old_url+"?view=timing").text
        self.assertIn("本场没有逐页用时记录",text)
        self.assertIn("未记录",text)
        self.assertNotIn(">未讲<",text)
        self.assertIn(self.notes_marker,self.client.get(old_url+"/notes/1").text)
        hist=self.client.get("/history/"+self.deck)
        self.assertIn(old_url+"?view=timing",hist.text)
        self.assertIn("/show/"+self.live,hist.text)
        for suffix in ("?view=timing","/notes/1"):
            self.assertEqual(self.client.get("/archive/"+self.live+suffix).status_code,409)
        self.assertEqual(self.client.get("/archive/"+self.live+"?view=marked").status_code,200)

    def test_remote_guest_and_other_admin_cannot_read(self):
        for actor, code in ((self.foreign,403), (None,401)):
            self.client.cookies.clear()
            if actor:
                self.client.cookies.set(database.COOKIE,actor)
            self.client.cookies.set("ppt_remote_"+self.room,"test-remote")
            for suffix in ("?view=timing", "/notes/27"):
                response = self.client.get("/archive/"+self.room+suffix)
                self.assertEqual(response.status_code, code)
                self.assertNotIn(self.notes_marker, response.text)
                self.assertNotIn("2 分 06 秒", response.text)


if __name__ == "__main__":
    unittest.main()
