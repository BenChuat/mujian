"""Run with a disposable plain PPTX in the isolated conversion image."""
from pathlib import Path
import sys
import tempfile
from zipfile import ZipFile

from renderer.convert import metadata


def check(source):
    original, still = metadata(source)
    assert still and original, "Fixture must have ordinary slides without any effects"
    slide = original[0]["_part"]
    with tempfile.TemporaryDirectory() as folder, ZipFile(source) as normal:
        for name, tag, element in ((slide, "sld", '<p:timing/>'),
                                   (slide, "sld", '<p:transition><p:fade/></p:transition>'),
                                   ("ppt/slideMasters/slideMaster1.xml","sldMaster",'<p:timing/>'),
                                   ("ppt/slideLayouts/slideLayout1.xml","sldLayout",'<p:transition/>')):
            variant = Path(folder)/"variant.pptx"
            close = f"</p:{tag}>".encode()
            with ZipFile(variant, "w") as changed:
                for entry in normal.namelist():
                    data = normal.read(entry)
                    if entry == name:
                        assert close in data
                        data = data.replace(close, element.encode()+close)
                    changed.writestr(entry, data)
            slides, still = metadata(variant)
            assert not still and slides[0]["steps"] == 0, (name, element)
        for name, content in (("image.GIF",b"GIF89a"),("image.webp",b"RIFF"),
                              ("image.png",b"\x89PNG\r\n\x1a\n\x00\x00\x00\x08acTL"),
                              ("truncated.png",b"\x89PNG\r\n\x1a\n")):
            with ZipFile(variant, "w") as changed:
                for entry in normal.namelist():
                    changed.writestr(entry, normal.read(entry))
                changed.writestr("ppt/media/"+name,content)
            assert not metadata(variant)[1], name
    print("Static deck eligible. Timing, transition, master, layout and possible animated pictures retained the engine.")


if __name__=="__main__":
    check(Path(sys.argv[1]))
