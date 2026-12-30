"""The queue's transient claim may skip a WAL sync and must restore durability."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import worker


class QueueClaim(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.enterContext(closing(sqlite3.connect(self.data/"platform.db")))
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        with self.db:
            self.db.execute("""CREATE TABLE decks(id TEXT PRIMARY KEY, ext TEXT, status TEXT,
                error TEXT, updated_at INTEGER, created_at INTEGER)""")
            self.db.execute("INSERT INTO decks VALUES('fixture','pdf','queued','old error',0,0)")

    def status(self):
        return self.db.execute("SELECT status FROM decks WHERE id='fixture'").fetchone()[0]

    def test_claim_and_noop_restore_connection_durability(self):
        modes = []
        self.db.create_function("record_sync", 0, lambda: modes.append(self.db.execute("PRAGMA synchronous").fetchone()[0]))
        self.db.execute("""CREATE TRIGGER observe AFTER UPDATE OF status ON decks
            BEGIN SELECT record_sync(); END""")
        self.assertTrue(worker.claim_deck(self.db, "fixture"))
        self.assertFalse(worker.claim_deck(self.db, "fixture"))
        self.assertEqual(self.status(),"processing")
        self.assertEqual(self.db.execute("PRAGMA synchronous").fetchone()[0],2)
        with self.db:
            self.db.execute("UPDATE decks SET status='ready' WHERE id='fixture'")
        self.assertEqual(modes,[1,2])

    def test_failed_claim_rolls_back_and_restores_original_setting(self):
        self.db.execute("PRAGMA synchronous=EXTRA")
        self.db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON decks
            BEGIN SELECT RAISE(ABORT,'test claim failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            worker.claim_deck(self.db,"fixture")
        self.assertEqual(self.status(),"queued")
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.db.execute("PRAGMA synchronous").fetchone()[0],3)

    def test_broker_restart_picks_up_an_interrupted_claim(self):
        self.assertTrue(worker.claim_deck(self.db,"fixture"))
        class Received(Exception):
            pass
        def check_retry(db, ident, ext):
            self.assertEqual((ident,ext),("fixture","pdf"))
            self.assertEqual(self.status(),"queued")
            self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0],2)
            raise Received()
        with patch.object(worker,"DATA",self.data), patch.object(worker,"render",check_retry),self.assertRaises(Received):
            worker.queue_loop()
