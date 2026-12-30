"""Archived slide paths and geometry on the boundary to the isolated PDF converter."""
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from worker import stage_export_slides


def sample_png():
    def chunk(kind,content):
        return struct.pack(">I",len(content))+kind+content+struct.pack(">I",zlib.crc32(kind+content))
    header=struct.pack(">IIBBBBB",6,3,8,2,0,0,0)
    data=zlib.compress((bytes(1)+bytes([135,92,30])*6)*3)
    return b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",header)+chunk(b"IDAT",data)+chunk(b"IEND",b"")


class ExportCompatibility(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name)
        self.source=self.root/"render"
        self.destination=self.root/"input"
        (self.source/"stored slides").mkdir(parents=True)
        (self.destination/"slides").mkdir(parents=True)
        self.png=self.source/"stored slides"/"slide A.PNG"
        self.png.write_bytes(sample_png())

    def test_legacy_image_name_and_size(self):
        entries=[{"hidden":True},{"image":"stored slides/slide A.PNG"}]
        normalized=stage_export_slides(self.source,self.destination,entries)
        self.assertEqual(normalized[1],{"image":"slides/2.png","width":6,"height":3,"hidden":False})
        self.assertTrue(normalized[0]["hidden"])
        self.assertFalse((self.destination/"slides/1.png").exists())
        self.assertEqual((self.destination/"slides/2.png").read_bytes(),self.png.read_bytes())

    def test_rejects_non_png_and_outside_path(self):
        outside=self.root/"outside.png"
        outside.write_bytes(sample_png())
        (self.source/"escape.png").symlink_to(outside)
        (self.source/"invalid.png").write_text("not a PNG")
        for name in ("escape.png","../outside.png",str(outside),"invalid.png"):
            with self.subTest(name=name),self.assertRaises(ValueError):
                stage_export_slides(self.source,self.destination,[{"image":name}])


if __name__=="__main__":
    unittest.main()
