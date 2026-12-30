import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from renderer.usage import active_uploads, storage_totals
import worker


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.partial = self.data/".uploads"/"abc"
        self.partial.mkdir(parents=True)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE upload_reservations(id TEXT,size INTEGER,expires INTEGER)")
        self.db.executemany("INSERT INTO upload_reservations VALUES(?,?,?)",
                            [("abc",100,200),("notstarted",25,200),("expired",30,50)])

    def test_reserved_bytes_match_partial_files_for_upload_and_conversion(self):
        for written in (0,1,50,100):
            with self.subTest(written=written):
                (self.partial/"original.pptx").write_bytes(b"p"*written)
                reservations = active_uploads(self.db,50)
                self.assertEqual(storage_totals(self.data,reservations),(written,125-written))
                with patch.multiple(worker,DATA=self.data,SITE_LIMIT=130),patch.object(worker.time,"time",return_value=50):
                    self.assertTrue(worker.space_for(self.db,5))
                    self.assertFalse(worker.space_for(self.db,6))
                    with patch.object(worker.shutil,"disk_usage") as disk:
                        disk.return_value.free = 130-written
                        self.assertTrue(worker.space_for(self.db,5))
                        disk.return_value.free -= 1
                        self.assertFalse(worker.space_for(self.db,5))

    def test_unrelated_and_shared_files_do_not_release_upload_space(self):
        source = self.data/"1.png"
        source.write_bytes(b"page")
        os.link(source,self.data/"copy.png")
        (self.partial/"unrelated.bin").write_bytes(b"bin")
        (self.partial/"original.pdf").symlink_to(source)
        link = (self.partial/"original.pdf").lstat().st_size
        self.assertEqual(storage_totals(self.data,[("abc",12)]),(7+link,12))
        self.assertEqual(storage_totals(self.data),(7+link,0))
        self.assertEqual(storage_totals(self.data/"absent",[("abc",12)]),(0,12))
