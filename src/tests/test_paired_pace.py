"""Regression coverage for a dual source version, saved baselines and room privacy."""
import json
import secrets
import unittest

import database
import rooms
import test_cast


class PairedPace(unittest.TestCase):
    setUp = test_cast.Mobile.setUp
    fixture = test_cast.Mobile.fixture

    def upload(self, main=b"PK\x03\x04test", pdf=b"%PDF-1", temporary=False, filename="math.pptx", **kw):
        params = dict(filename=filename, size=len(main)+len(pdf), pdf_size=len(pdf))
        params.update(kw)
        return self.client.post(("/api/cast/temp" if temporary else "/api/decks")+"/paired",
                                params=params, headers=self.owner, content=main+pdf)

    def test_pair_owner_and_temporary(self):
        result = self.upload()
        self.assertEqual(result.status_code, 200, result.text)
        deck = result.json()["id"]
        folder = database.DECKS / deck
        self.assertEqual((folder/"original.pptx").read_bytes(), b"PK\x03\x04test")
        self.assertEqual((folder/"original.pdf").read_bytes(), b"%PDF-1")
        url = "/api/decks/" + deck + "/companion"
        self.assertEqual(self.client.get(url, headers=self.owner).content, b"%PDF-1")
        self.assertNotEqual(self.client.get(url, headers=self.guest).status_code, 200)
        self.assertNotEqual(self.client.get("/api/decks/"+self.deck+"/companion", headers=self.owner).status_code, 200)
        self.assertEqual(self.upload(replaces=self.deck).status_code, 413)
        temp = self.upload(temporary=True).json()["id"]
        self.assertEqual((self.root/".cast"/temp/"original.pdf").read_bytes(), b"%PDF-1")
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT size FROM decks WHERE id=?", (deck,)).fetchone()[0], 14)
            self.assertEqual(conn.execute("SELECT size FROM cast_uploads WHERE id=?", (temp,)).fetchone()[0], 14)
            self.assertFalse(conn.execute("SELECT * FROM upload_reservations").fetchall())
            self.assertEqual(conn.execute("SELECT pdf_bytes FROM deck_preferences WHERE deck_id=?", (deck,)).fetchone()[0], 6)

    def test_pair_validation_is_atomic(self):
        for kw in (dict(main=b"bad"), dict(pdf=b"bad"), dict(pdf_size=0), dict(pdf_size=50),
                   dict(pdf_size=7), dict(size=15), dict(filename="old.ppt"), dict(size=250000001)):
            self.assertIn(self.upload(**kw).status_code, (400, 422))
        with database.db() as conn:
            self.assertFalse(conn.execute("SELECT * FROM upload_reservations").fetchall())
            self.assertEqual(conn.execute("SELECT count(*) FROM decks").fetchone()[0], 1)
        self.assertFalse(list((self.root/".uploads").glob("*")))

    @property
    def url(self):
        return "/api/practice/library/" + self.deck + "/pace"

    def make_room(self, ident, pages, *, live=False, user=1):
        state = dict(rooms.initial(), timing={"pages": pages, "since": None}, ended=not live,
                     ink={"secret": "NEVER INCLUDE"})
        with database.db() as conn:
            conn.execute("""INSERT INTO rooms(id,deck_id,owner_id,created,ended,state,remote)
                         VALUES(?,?,?,unixepoch(),?,?,?)""",
                         (ident, self.deck, user, None if live else 50, json.dumps(state), database.digest("remote-token")))

    def save(self, **payload):
        return self.client.post(self.url, headers=self.owner, json=payload)

    def test_visible_indices_and_private_reference(self):
        self.make_room("practice_one", {"0": 2511, "1": 55555})
        self.make_room("two", {"0": 1830, "2": 6400})
        self.make_room("live", {"0": 5555}, live=True)
        with database.db() as conn:
            conn.execute("INSERT INTO deck_preferences(deck_id,pdf_bytes) VALUES(?, 42)", (self.deck,))
        self.assertEqual(self.save(baseline="practice_one", adopt=True).json()["targets"], [3000,3000])
        result = self.client.get(self.url+"?current=two", headers=self.owner)
        self.assertIn("no-store", result.headers["cache-control"])
        self.assertNotIn("NEVER INCLUDE", result.text)
        data = result.json()
        self.assertEqual(data["numbers"], [1,3])
        self.assertEqual(data["current"]["times"], [1830,6400])
        self.assertEqual(data["reference"]["times"], [2511,None])
        self.assertEqual([r["id"] for r in data["options"]], ["practice_one"])
        self.assertEqual(self.save(targets=[7000,10000]).json()["baseline"], "practice_one")
        path = "/api/rooms/live/pace"
        remote = {"cookie":"ppt_remote_live=remote-token"}
        self.assertEqual(self.client.get(path, headers=remote).json(), {"targets":[7000,10000]})
        config = self.client.get("/api/rooms/live", headers=remote).json()
        self.assertEqual(config["pace"], [7000,10000])
        self.assertNotIn("baseline", config)
        self.assertNotIn("pace", self.client.get("/api/rooms/live", headers=self.owner).json())
        self.assertEqual(self.client.get(path, headers=self.guest).status_code, 403)
        self.assertEqual(self.client.get(self.url, headers=remote).status_code, 401)
        self.assertEqual(self.save(targets=[]).json(), {"targets":[], "baseline":"practice_one"})
        self.assertEqual(self.save(baseline="").json(), {"targets":[], "baseline":""})
        with database.db() as conn:
            self.assertEqual(conn.execute("SELECT pdf_bytes FROM deck_preferences").fetchone()[0], 42)
            conn.execute("DELETE FROM decks WHERE id=?", (self.deck,))
            self.assertFalse(conn.execute("SELECT * FROM deck_preferences").fetchall())

    def test_reject_foreign_unfinished_or_invalid(self):
        self.make_room("live", {"0": 3}, live=True)
        self.make_room("empty", {})
        with database.db() as conn:
            conn.execute("""INSERT INTO users(id,email,password,verified,profile_completed,quota,created_at)
                VALUES(2,'other@example.invalid','x',1,1,1024,unixepoch())""")
            token = secrets.token_urlsafe(24)
            conn.execute("INSERT INTO web_sessions VALUES(?,2,unixepoch()+3600)", (database.digest(token),))
        self.make_room("other", {"0": 65432}, user=2)
        self.assertNotEqual(self.client.get(self.url, headers={"cookie":database.COOKIE+"="+token}).status_code, 200)
        self.assertEqual(self.client.get(self.url+"?compare=other",headers=self.owner).status_code, 404)
        for ref in ("other", "live", "empty", None, ["other"]):
            self.assertIn(self.save(baseline=ref).status_code, (404,422))
        for targets in ([0, 1000], [3000], [True, 1000], [1000,1001], [1000,86400000], {}, "bad"):
            self.assertEqual(self.save(targets=targets).status_code, 422)
        self.assertEqual(self.client.get(self.url+"?history=1", headers=self.owner).json()["options"], [])


if __name__ == "__main__":
    unittest.main()
