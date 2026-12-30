"""Check one-page status polling against an isolated library and real session cookies."""
import os
import secrets
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import catalog
import database


class DeckStatuses(unittest.TestCase):
    def setUp(self):
        data = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(database, DATA=data, DECKS=data/"decks", PUBLIC=data/"public"))
        self.enterContext(patch.dict(os.environ, {"ADMIN_EMAIL":""}))
        database.init_db()
        token = secrets.token_urlsafe()
        with database.db() as conn:
            conn.executemany("""INSERT INTO users(id,email,password,role,verified,quota,created_at)
                VALUES(?,?,'x',?,1,1000,1)""",
                [(1,"owner@example.invalid","admin"),(2,"other@example.invalid","user")])
            conn.execute("INSERT INTO web_sessions VALUES(?,1,?)",(database.digest(token),int(time.time())+3600))
            conn.executemany("""INSERT INTO decks(id,owner_id,title,ext,size,status,created_at,updated_at)
                VALUES(?,?,'Private title','pdf',1,?,1,1)""",
                [("Old_Deck-2",1,"processing"),("a"*32,1,"queued"),("历史编号",1,"failed"),
                 ("ready-deck",1,"ready"),("other-private",2,"ready")])
        app = FastAPI()
        app.include_router(catalog.router)
        self.client = self.enterContext(TestClient(app))
        self.client.cookies.set(database.COOKIE,token)

    def poll(self, ids):
        return self.client.get("/api/decks/status",params={"ids":",".join(ids)})

    def test_mixed_owners_and_legacy_ids(self):
        ids = ["Old_Deck-2","other-private","missing","a"*32,"历史编号","ready-deck","Old_Deck-2"]
        response = self.poll(ids)
        self.assertEqual(response.status_code,200)
        self.assertIn("no-store",response.headers["cache-control"])
        self.assertEqual(response.json(), {"decks":[
            {"id":"Old_Deck-2","status":"processing","label":"转换中"},
            {"id":"a"*32,"status":"queued","label":"待转换"},
            {"id":"历史编号","status":"failed","label":"转换失败"},
            {"id":"ready-deck","status":"ready","label":"可放映"},
        ]})
        self.assertEqual(self.poll(["other-private"]).json(),self.poll(["missing"]).json())
        self.assertEqual(self.client.get("/api/decks/Old_Deck-2/status").json(),{"status":"processing","label":"转换中"})
        self.assertEqual(self.client.get("/api/decks/other-private/status").status_code,404)

    def test_page_limit_and_authentication(self):
        ids = ["ready-deck"] + [f"unknown-{n}" for n in range(1,catalog.PAGE_SIZE)]
        self.assertEqual(self.poll(ids).json()["decks"],[{"id":"ready-deck","status":"ready","label":"可放映"}])
        self.assertEqual(self.poll(ids+["ready-deck"]).status_code,422)
        self.assertEqual(self.poll(["x"*129]).status_code,422)
        self.assertEqual(self.poll(["ready-deck",""]).status_code,422)
        self.assertEqual(self.poll([]).json(),{"decks":[]})
        self.client.cookies.clear()
        for ids in ([],["ready-deck"],["x"*129]):
            with self.subTest(ids=ids):
                self.assertEqual(self.poll(ids).status_code,401)


if __name__ == "__main__":
    unittest.main()
