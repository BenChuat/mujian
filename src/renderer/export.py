"""Export flattened, visible slides with vectors in the original slide coordinate system."""
import json
import math
import re
from pathlib import Path
from renderer.wakeup import notify

def _paint(canvas, strokes, width, height):
    canvas.setLineCap(1)
    canvas.setLineJoin(1)
    for stroke in strokes:
        color = stroke.get("color", "")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            continue
        points = [(min(1, max(0, x))*width, (1-min(1, max(0, y)))*height)
                  for x, y in stroke["points"] if math.isfinite(x) and math.isfinite(y)]
        if not points:
            continue
        thickness = max(.2, min(.1, stroke["width"])*width)
        rgb = [int(color[i:i+2], 16)/255 for i in (1, 3, 5)]
        if all(pt == points[0] for pt in points):
            canvas.setFillColorRGB(*rgb)
            canvas.circle(*points[0], thickness/2, stroke=0, fill=1)
        else:
            path = canvas.beginPath()
            path.moveTo(*points[0])
            for point in points[1:]:
                path.lineTo(*point)
            canvas.setStrokeColorRGB(*rgb)
            canvas.setLineWidth(thickness)
            canvas.drawPath(path, stroke=1, fill=0)


def build_ink_pdf(render_dir, ink_by_page, target_path):
    # Renderer-only imports keep the web and queue images free of PDF libraries.
    from io import BytesIO
    import pypdfium2 as pdfium
    from reportlab import rl_config
    from reportlab.pdfgen.canvas import Canvas

    folder = Path(render_dir)
    slides = json.loads((folder / "manifest.json").read_text())["slides"]
    rl_config.useA85 = 0
    with pdfium.PdfDocument.new() as result:
        for index, slide in enumerate(slides):
            if slide.get("hidden"):
                continue
            # Emit one page at a time so ReportLab never retains a second copy of
            # the entire presentation. Page numbers refer to the original deck.
            width, height = (float(slide[key]) * .75 for key in ("width", "height"))
            with BytesIO() as chunk:
                page = Canvas(chunk, pagesize=(width, height), pageCompression=1, invariant=1)
                page.drawImage(str(folder / slide["image"]), 0, 0, width=width, height=height)
                _paint(page, ink_by_page.get(str(index), []), width, height)
                page.showPage()
                page.save()
                chunk.seek(0)
                with pdfium.PdfDocument(chunk) as document:
                    result.import_pages(document)
        if len(result) == 0:
            raise ValueError("没有可导出的页面")
        result.save(Path(target_path))


class ExportUnavailable(Exception):
    pass


def cleanup_export(path):
    import shutil
    folder = Path(path).parent
    if folder.parent.name == ".pdf-exports" and re.fullmatch("[0-9a-f]{32}",folder.name):
        shutil.rmtree(folder,ignore_errors=True)


def queue_ink_pdf(render_dir, ink_by_page):
    """Wait for a bounded background export. The caller disposes the result after sending it."""
    import fcntl
    import os
    import time
    import uuid
    data = Path(os.getenv("DATA_DIR", "/data")).resolve()
    deck = Path(render_dir).resolve().parent
    if deck.parent != data/"decks" or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}",deck.name):
        raise ExportUnavailable("无法读取该演示文稿")
    root = data/".pdf-exports"
    root.mkdir(exist_ok=True)
    directory = root/uuid.uuid4().hex
    result = directory/"result.pdf"
    deadline = time.time()+150
    payload = json.dumps({"deck":deck.name,"deadline":deadline,"ink":ink_by_page},separators=(",",":"))
    if len(payload)>16_000_000:
        raise ExportUnavailable("批注数据过大，无法导出")
    with (root/".admission").open("a+b") as guard:
        fcntl.flock(guard,fcntl.LOCK_EX)
        if sum(p.is_dir() for p in root.iterdir())>=12:
            raise ExportUnavailable("导出队列已满，请稍后重试")
        directory.mkdir()
    try:
        draft=directory/".request"
        draft.write_text(payload,encoding="utf-8")
        draft.rename(directory/"request.json")
        notify(data/".queue-wake")
        while time.time()<deadline:
            if result.is_file():
                return result
            if (directory/"error.txt").is_file():
                raise ExportUnavailable((directory/"error.txt").read_text(encoding="utf-8")[:160])
            time.sleep(.4)
        raise ExportUnavailable("后台仍在处理其他文稿，请稍后重试导出")
    except BaseException:
        cleanup_export(result)
        raise
