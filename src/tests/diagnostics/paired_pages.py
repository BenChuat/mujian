"""Synthetic paired presentation checks, run inside either converter image."""
import json
import os
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw


def fixture(root):
    from pptx import Presentation
    slides = Presentation()
    for i in range(1, 5):
        slide = slides.slides.add_slide(slides.slide_layouts[0])
        slide.shapes.title.text = "Slide %d" % i
        slide.notes_slide.notes_text_frame.text = "Notes for slide %d" % i
        if i == 2:
            slide._element.set("show", "0")
    slides.save(root / "talk.pptx")
    for name, order in [("all", [1, 2, 3, 4]), ("visible", [1, 3, 4]), ("bad", [1, 3])]:
        pages = []
        for i in order:
            frame = Image.new("RGB", (640, 360), (50*i, 120, 90))
            ImageDraw.Draw(frame).text((50, 100), "PDF slide %d" % i, fill="white")
            pages.append(frame)
        pages[0].save(root / (name + ".pdf"), save_all=True, append_images=pages[1:])


def check(root, name, order):
    from renderer import convert as cv
    from worker import validate_output
    job = root / name
    job.mkdir()
    shutil.copyfile(root / "talk.pptx", job / "source.pptx")
    shutil.copyfile(root / (name + ".pdf"), job / "source.pdf")
    with patch.object(cv, "office", side_effect=AssertionError("Unexpected Office conversion")):
        cv.convert(job, "pptx")
    out = job / "output"
    validate_output(out)
    doc = json.loads((out / "manifest.json").read_text())
    assert doc["paired"] and doc["dynamic"] is None and doc["poster_only"]
    assert [s["notes"] for s in doc["slides"]] == ["Notes for slide %d" % n for n in order]
    assert [s["title"] for s in doc["slides"] if not s["hidden"]] == ["Slide 1", "Slide 3", "Slide 4"]
    for pos, slide in enumerate(doc["slides"]):
        assert slide["steps"] == slide["media"] == 0 and slide["staticOnly"]
        with Image.open(out / slide["image"]) as image:
            assert abs(image.getpixel((20, 20))[0] - 50 * order[pos]) < 5


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        if os.environ.get("PAIR_FIXTURE"):
            for name in ("talk.pptx", "visible.pdf", "all.pdf", "bad.pdf"):
                shutil.copyfile(Path(os.environ["PAIR_FIXTURE"])/name, root/name)
        else:
            fixture(root)
        check(root, "all", [1, 2, 3, 4])
        check(root, "visible", [1, 3, 4])
        try:
            check(root, "bad", [])
        except ValueError as exc:
            assert "PDF 有 2 页" in str(exc) and "可见 3 页" in str(exc)
        else:
            raise AssertionError("Mismatched pair accepted")
        print("paired PDF pixels, hidden pages, notes and mismatch checks passed")
