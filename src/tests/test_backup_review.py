from contextlib import closing
import errno
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from deploy import backup as snapshots


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        top = Path(self.temp.name)
        self.data, self.dest = top/"data", top/"backups"
        self.data.mkdir()
        self.today = date(2026, 12, 2)
        self.final = self.dest/self.today.isoformat()
        with closing(sqlite3.connect(self.data/"platform.db")) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE decks(id TEXT,ext TEXT,status TEXT);
                CREATE TABLE publications(id TEXT,pages INTEGER);
                CREATE TABLE rooms(id TEXT,state TEXT);
                CREATE TABLE upload_reservations(size INTEGER);
                INSERT INTO decks VALUES('legacy','pdf','ready'),('building','pptx','processing');
                INSERT INTO publications VALUES('p',1);
                INSERT INTO rooms VALUES('r','{"ink":{"0":[{"points":[[0,1]]}]},"timing":{"pages":{"0":2345},"since":null,"version":2}}');
                INSERT INTO upload_reservations VALUES(10);
            """)
        for name in ("decks/legacy/original.pdf", "decks/legacy/render/slides/1.png",
                     "decks/building/original.pptx", "decks/building/.rendering/partial",
                     "public/p/1.png", "public/p/cover.webp"):
            path = self.data/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())
        # Earlier static manifests have slide references but no files array.
        (self.data/"decks/legacy/render/manifest.json").write_text(
            json.dumps({"slides":[{"image":"slides/1.png"}]}))

    def test_paired_backup_validates_companion_on_capture_and_restore(self):
        from standalone.snapshot import check
        with closing(sqlite3.connect(self.data/"platform.db")) as db, db:
            db.executescript("""
                CREATE TABLE deck_preferences(deck_id TEXT,pdf_bytes INTEGER);
                INSERT INTO deck_preferences VALUES('building',6);
            """)
        pdf = Path("decks/building/original.pdf")
        with self.assertRaises(FileNotFoundError):
            snapshots.backup(self.data,self.dest,self.today)
        (self.data/pdf).write_bytes(b"%PDF")
        with self.assertRaisesRegex(RuntimeError, "size mismatch"):
            snapshots.backup(self.data,self.dest,self.today)
        (self.data/pdf).write_bytes(b"%PDF-1")
        snapshots.backup(self.data,self.dest,self.today)
        check(self.final)
        self.assertEqual((self.final/pdf).read_bytes(), b"%PDF-1")
        (self.final/pdf).unlink()
        with self.assertRaisesRegex(RuntimeError, "companion"):
            check(self.final)

    def test_restore_and_allow_concurrent_writer(self):
        link = snapshots.link_asset
        def first_link(*args):
            if not getattr(first_link,"wrote",False):
                first_link.wrote=True
                with closing(sqlite3.connect(self.data/"platform.db",timeout=.2)) as db, db:
                    db.execute("UPDATE rooms SET state='later' WHERE id='r'")
            return link(*args)
        with patch.object(snapshots,"link_asset",first_link):
            snapshots.backup(self.data,self.dest,self.today)
        with closing(sqlite3.connect(self.final/"platform.db")) as db, db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0],"ok")
            restored=json.loads(db.execute("SELECT state FROM rooms").fetchone()[0])
            self.assertIn("ink",restored)
            self.assertEqual(restored["timing"],{"pages":{"0":2345},"since":None,"version":2})
            self.assertEqual(db.execute("SELECT status FROM decks WHERE id='building'").fetchone()[0],"queued")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM upload_reservations").fetchone()[0],0)
        self.assertFalse((self.final/"decks/building/.rendering").exists())
        for filename in ("decks/legacy/render/slides/1.png","public/p/1.png","public/p/cover.webp"):
            self.assertTrue(os.path.samefile(self.final/filename,self.data/filename))

    def test_public_thumbnails_are_optional_and_bounded(self):
        with closing(sqlite3.connect(self.data/"platform.db")) as db, db:
            db.execute("UPDATE publications SET pages=3")
        for filename in ("2.png","3.png","2.webp","4.webp"):
            (self.data/"public/p"/filename).write_bytes(filename.encode())
        snapshots.backup(self.data,self.dest,self.today)
        self.assertEqual((self.final/"public/p/2.webp").read_bytes(),b"2.webp")
        self.assertFalse((self.final/"public/p/4.webp").exists())

    def test_concurrent_deletion_retakes_snapshot(self):
        link = snapshots.link_asset
        def remove(*args):
            if (self.data/"decks/legacy").exists():
                with closing(sqlite3.connect(self.data/"platform.db")) as db, db:
                    db.execute("DELETE FROM decks WHERE id='legacy'")
                    db.execute("DELETE FROM publications")
                shutil.rmtree(self.data/"decks/legacy")
                shutil.rmtree(self.data/"public/p")
            return link(*args)
        with patch.object(snapshots,"link_asset",remove):
            snapshots.backup(self.data,self.dest,self.today)
        with closing(sqlite3.connect(self.final/"platform.db")) as db, db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM publications").fetchone()[0],0)
        self.assertFalse((self.final/"decks/legacy").exists())

    def test_missing_required_asset_does_not_replace_prior_snapshot(self):
        prior=self.dest/"2026-12-01"
        prior.mkdir(parents=True)
        (self.data/"decks/legacy/render/slides/1.png").unlink()
        with self.assertRaises(FileNotFoundError):
            snapshots.backup(self.data,self.dest,self.today)
        self.assertTrue(prior.is_dir())
        self.assertFalse(self.final.exists())
        self.assertFalse(list(self.dest.glob(".building-*")))

    def test_rejects_symbolic_links(self):
        image = self.data/"decks/legacy/render/slides/1.png"
        image.unlink()
        image.symlink_to(self.data/"platform.db")
        with self.assertRaises(ValueError):
            snapshots.backup(self.data,self.dest,self.today)
        self.assertFalse(self.final.exists())

    def test_separate_mounts_copy_once_and_reuse_only_unchanged_assets(self):
        link=os.link
        def across_mounts(src,dst,**kw):
            if self.data in Path(src).parents:
                raise OSError(errno.EXDEV,"Cross-device link")
            return link(src,dst,**kw)
        filename="decks/legacy/original.pdf"
        with patch.object(os,"link",across_mounts):
            first=snapshots.backup(self.data,self.dest,self.today)
            self.assertGreater(first["copied_bytes"],0)
            self.assertFalse(os.path.samefile(self.data/filename,self.final/filename))
            second=snapshots.backup(self.data,self.dest,self.today+timedelta(days=14))
            self.assertEqual(second["copied_bytes"],0)
            self.assertTrue(os.path.samefile(self.final/filename,self.dest/"2026-12-16"/filename))
            source=self.data/filename
            updated=source.with_suffix(".new")
            updated.write_bytes(b"x"*source.stat().st_size)
            updated.replace(source)
            latest=snapshots.backup(self.data,self.dest,self.today+timedelta(days=15))
            self.assertEqual(latest["copied_bytes"],source.stat().st_size)
            self.assertEqual((self.final/filename).read_text(),filename)
            self.assertEqual((self.dest/"2026-12-17"/filename).read_bytes(),source.read_bytes())

    def test_daily_status_and_retention_only_after_success(self):
        for n in range(9):
            snapshots.backup(self.data,self.dest,self.today+timedelta(days=n))
        self.assertEqual(len(snapshots.completed(self.dest)),7)
        self.assertFalse(self.final.exists())
        (self.dest/"pre-profile").mkdir()
        with patch.object(snapshots,"backup",side_effect=OSError(errno.ENOSPC,"No space")):
            with self.assertRaises(OSError):
                snapshots.run_daily(self.data,self.dest)
        self.assertFalse(json.loads((self.data/".backup-status.json").read_text())["ok"])
        self.assertEqual(len(snapshots.completed(self.dest)),7)
        snapshots.run_daily(self.data,self.dest)
        self.assertTrue(json.loads((self.data/".backup-status.json").read_text())["ok"])
        self.assertTrue((self.dest/"pre-profile").is_dir())

    def test_copy_fallback_rejects_symlinks_and_access_failures(self):
        image=self.data/"decks/legacy/render/slides/1.png"
        image.unlink()
        image.symlink_to(self.data/"platform.db")
        with patch.object(os,"link",side_effect=OSError(errno.EXDEV,"Cross-device link")):
            with self.assertRaises(ValueError):
                snapshots.backup(self.data,self.dest,self.today)
        with patch.object(os,"link",side_effect=PermissionError(errno.EACCES,"Permission denied")):
            with self.assertRaises(PermissionError):
                snapshots.backup(self.data,self.dest,self.today)
        self.assertFalse(self.final.exists())


if __name__ == "__main__":
    unittest.main()
