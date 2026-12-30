"""Run inside the web image with python -m unittest discover -s tests -p catalog_covers.py."""
import json
import os
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from starlette.requests import Request

import catalog
import database


def visitor(token=None):
    headers = [] if token is None else [(b"cookie", (database.COOKIE + "=" + token).encode())]
    return Request({"type": "http", "method": "GET", "path": "/", "query_string": b"",
                    "scheme": "http", "server": ("localhost", 80), "headers": headers})


class CatalogCoverTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        for module in (catalog, database):
            for key, value in {"DATA":root, "DECKS":root/"decks", "PUBLIC":root/"public"}.items():
                stack.enter_context(patch.object(module, key, value))
        stack.enter_context(patch.dict(os.environ, {"ADMIN_EMAIL":""}))
        database.init_db()
        self.ident = "1" * 32
        self.dir = database.DECKS/self.ident/"render"
        (self.dir/"thumbs").mkdir(parents=True)
        self.slides = [{"image":"1.png", "thumb":"thumbs/1.webp", "hidden":True, "notes":"hidden research"},
                       {"image":"2.png", "thumb":"thumbs/2.webp", "hidden":False, "notes":"private rehearsal"}]
        for n in (1, 2):
            (self.dir/f"{n}.png").write_bytes(f"flattened slide {n}".encode())
            (self.dir/"thumbs"/f"{n}.webp").write_bytes(f"thumbnail {n}".encode())
        self.update_manifest()
        with database.db() as conn:
            for uid, token in ((1,"owner"), (2,"other")):
                conn.execute("INSERT INTO users(id,email,password,verified,quota,created_at) VALUES(?,?,'unused',1,1000000,1)",
                             (uid,f"member{uid}@example.test"))
                conn.execute("INSERT INTO web_sessions VALUES(?,?,?)",
                             (database.digest(token),uid,int(time.time())+600))
            conn.execute("INSERT INTO decks(id,owner_id,title,size,ext,status,created_at,updated_at) VALUES(?,1,'demo',20,'pdf','ready',1,1)",
                         (self.ident,))

    def update_manifest(self):
        (self.dir/"manifest.json").write_text(json.dumps({"slides":self.slides}))

    def assert_status(self, code, action):
        with self.assertRaises(HTTPException) as error:
            action()
        self.assertEqual(error.exception.status_code, code)

    def test_authorized_cover_and_old_manifest(self):
        self.assert_status(401, lambda:catalog.private_cover(visitor(),self.ident))
        self.assert_status(404, lambda:catalog.private_cover(visitor("other"),self.ident))
        response = catalog.private_cover(visitor("owner"),self.ident)
        self.assertEqual(Path(response.path),self.dir/"thumbs"/"2.webp")
        self.slides[1].pop("thumb")
        self.update_manifest()
        self.assertEqual(Path(catalog.private_cover(visitor("owner"),self.ident).path),self.dir/"2.png")

    def test_public_snapshot_excludes_hidden_content_and_is_revoked(self):
        catalog.publish(visitor("owner"),self.ident)
        with database.db() as conn:
            pub = conn.execute("SELECT id FROM publications").fetchone()[0]
        self.assert_status(404, lambda:catalog.public_cover(visitor(),pub))
        with database.db() as conn:
            conn.execute("UPDATE publications SET state='approved' WHERE id=?",(pub,))
        public = database.PUBLIC/pub
        self.assertEqual({p.name for p in public.iterdir()},{"1.png","cover.webp"})
        self.assertEqual((public/"1.png").read_bytes(),(self.dir/"2.png").read_bytes())
        self.assertEqual((public/"cover.webp").read_bytes(),(self.dir/"thumbs"/"2.webp").read_bytes())
        self.assertEqual(catalog.public_cover(visitor(),pub).media_type,"image/webp")
        self.assert_status(404, lambda:catalog.gallery_image(visitor(),pub,2))
        (public/"cover.webp").unlink()
        self.assertEqual(Path(catalog.public_cover(visitor(),pub).path),public/"1.png")
        catalog.withdraw(visitor("owner"),self.ident)
        self.assert_status(404, lambda:catalog.public_cover(visitor(),pub))

    def test_public_sizes_use_only_approved_png_headers_and_backfill_once(self):
        from deploy import backfill_previews
        import struct
        self.enterContext(patch.object(backfill_previews,"PUBLIC",database.PUBLIC))
        catalog.publish(visitor("owner"),self.ident)
        with database.db() as conn:
            pub = conn.execute("SELECT id FROM publications").fetchone()[0]
        def index(apply):
            return backfill_previews.dimensions(pub,self.ident,1,apply)
        self.assertIsNone(index(True))
        image = database.PUBLIC/pub/"1.png"
        with database.db() as conn:
            conn.execute("UPDATE publications SET state='approved' WHERE id=?",(pub,))
        self.assertIsNone(index(True))
        image.unlink()
        image.symlink_to(self.dir/"1.png")
        self.assertIsNone(index(True))
        image.unlink()
        image.write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"+struct.pack(">II",480,960))
        with patch.object(backfill_previews,"read_manifest",side_effect=AssertionError("read private data")):
            self.assertEqual(index(False),1)
            with database.db() as conn:
                self.assertIsNone(database.public_sizes(conn,pub,1))
            self.assertEqual(index(True),1)
            self.assertIsNone(index(True))
        with database.db() as conn:
            self.assertEqual(database.public_sizes(conn,pub,1),[(480,960)])
            self.assertEqual(conn.execute("SELECT length(sizes) FROM publication_sizes").fetchone()[0],8)

    def test_thumbnail_backfill_only_links_the_reviewed_visible_snapshot(self):
        from deploy import backfill_previews
        self.enterContext(patch.object(backfill_previews,"PUBLIC",database.PUBLIC))
        self.slides.append({"image":"3.png","thumb":"thumbs/3.webp","hidden":False})
        (self.dir/"3.png").write_bytes(b"third")
        (self.dir/"thumbs"/"3.webp").write_bytes(b"third thumbnail")
        self.update_manifest()
        catalog.publish(visitor("owner"),self.ident)
        with database.db() as conn:
            pub = conn.execute("SELECT id FROM publications").fetchone()[0]
        public = database.PUBLIC/pub
        target = public/"2.webp"
        target.unlink()
        def run(apply):
            return backfill_previews.previews(pub,self.ident,2,apply)
        self.assertIsNone(run(True))  # pending review
        with database.db() as conn:
            conn.execute("UPDATE publications SET state='approved' WHERE id=?",(pub,))
        self.assertEqual(run(False),1)
        self.assertFalse(target.exists())
        self.assertEqual(run(True),1)
        self.assertTrue(target.samefile(self.dir/"thumbs"/"3.webp"))
        self.assertEqual(run(True),0)
        target.unlink()
        # Even a byte-identical replacement is no longer the reviewed render.
        image = public/"2.png"
        image.unlink()
        image.write_bytes(b"third")
        self.assertIsNone(run(True))
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
