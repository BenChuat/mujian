"""Exercise conversion and ink export exclusively on synthetic, local PDF pages."""
import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import pypdfium2 as pdfium
import pypdfium2.raw as raw
from reportlab.pdfgen.canvas import Canvas
from renderer.convert import convert
from renderer.export import build_ink_pdf
from worker import validate_output


def run(root):
    source = root / "source.pdf"
    doc = Canvas(str(source), pagesize=(800, 450), invariant=1)
    for index in range(11):
        doc.setPageSize((800, 450) if index != 10 else (450, 800))
        doc.setFillColorRGB(.12, .30, .27)
        doc.rect(0, 0, 380, 40, stroke=0, fill=1)
        doc.drawString(20, 50, f"Public fixture {index+1}")
        doc.showPage()
    doc.save()
    convert(root, "pdf")
    root = root / "output"
    validate_output(root)
    manifest = root / "manifest.json"
    info = json.loads(manifest.read_text())
    slides = info["slides"]
    assert len(slides) == 11 and (slides[0]["width"], slides[0]["height"]) == (1920, 1080)
    assert (slides[10]["width"], slides[10]["height"]) == (1080, 1920)
    slides[1]["hidden"] = True
    manifest.write_text(json.dumps(info))
    out = root / "annotated.pdf"
    build_ink_pdf(root, {
        "2": [{"width": .018, "color": "#fa1020", "points": [[.15, .22], [.85, .22]]}],
        "10": [{"width": .04, "color": "#153afd", "points": [[.4, .7]]}],
    }, out)
    with pdfium.PdfDocument(out) as copy:
        assert len(copy) == 10
        for num, xy, color in ((1, (.4, .22), 0), (9, (.4, .7), 2)):
            with closing(copy[num]) as page:
                assert any(page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH]))
                with closing(page.render(rev_byteorder=True)) as bitmap, bitmap.to_pil() as image:
                    pixel = image.getpixel((int(image.width*xy[0]), int(image.height*xy[1])))
                    assert pixel[color] > 232 and pixel[1] < 75, pixel
    print("PDFium 11 pages, landscape + portrait, 10 visible, vector line + dot at original coordinates OK")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        run(Path(folder))
