"""Convert a single presentation inside a networkless container with a private job spool."""
import json
import math
import os
import posixpath
import shutil
import subprocess
import tempfile
import zipfile
import zlib
from contextlib import closing, contextmanager
from pathlib import Path, PurePosixPath

import pypdfium2 as pdfium
import pypdfium2.raw as pdfraw
from lxml import etree
from PIL import Image

MAX_SOURCE = 250_000_000
MAX_PAGES = 600
MAX_EXPANDED = 1_200_000_000
MAX_OUTPUT = 1_500_000_000
MAX_XML = 20_000_000
MAX_PARTS = 16000
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
NS = {"p": P, "a": A, "r": REL, "mc": MC, "m": M}
ALTERNATE = "{%s}AlternateContent" % MC


def xml(archive, name):
    entry = archive.getinfo(name)
    if entry.file_size > MAX_XML:
        raise ValueError("幻灯片 XML 太大")
    data = archive.read(entry)
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    root = etree.fromstring(data, parser)
    if root.getroottree().docinfo.doctype:
        raise ValueError("文件内包含此平台不处理的 XML 文档类型")
    return root


def parts(archive):
    entries = archive.infolist()
    names = {entry.filename for entry in entries}
    if len(entries) != len(names) or len(entries) > MAX_PARTS or sum(x.file_size for x in entries) > MAX_EXPANDED:
        raise ValueError("文件解包超过限制或含有重复条目")
    for item in entries:
        path = PurePosixPath(item.filename)
        if (path.is_absolute() or ".." in path.parts or "\\" in item.filename or
                item.flag_bits & 1 or item.file_size > MAX_SOURCE or
                (item.file_size > 10_000_000 and item.file_size > 500 * max(1, item.compress_size))):
            raise ValueError("文件包含不支持的压缩条目")
    return names


def relationships(archive, path, names):
    parent, leaf = posixpath.split(path)
    location = posixpath.join(parent, "_rels", leaf + ".rels")
    if location not in names:
        return {}
    result = {}
    for node in xml(archive, location):
        if not isinstance(node.tag, str):
            continue
        target = node.get("Target", "")
        external = node.get("TargetMode", "").lower() == "external"
        normalized = posixpath.normpath(posixpath.join(parent, target)).lstrip("/")
        result[node.get("Id")] = (node.get("Type", "").rsplit("/", 1)[-1], normalized, external)
    return result


def equation_previews(slide, rels, names):
    """Select only complete, embedded PowerPoint snapshots of Office Math shapes."""
    previews = {}
    for index, block in enumerate(slide.iter(ALTERNATE)):
        if block.getparent() is None or block.getparent().tag not in {"{%s}spTree" % P, "{%s}grpSp" % P}:
            continue
        choice = block.find("mc:Choice", NS)
        fallback = block.find("mc:Fallback", NS)
        if (choice is None or len(choice) != 1 or choice[0].tag != "{%s}sp" % P
                or choice[0].find("p:txBody//m:oMath", NS) is None
                or fallback is None or len(fallback) != 1):
            continue
        shape = fallback[0]
        if shape.tag == "{%s}sp" % P:
            blip = shape.find("p:spPr/a:blipFill/a:blip", NS)
        elif shape.tag == "{%s}pic" % P:
            blip = shape.find("p:blipFill/a:blip", NS)
        else:
            continue
        if blip is None or blip.get("{%s}link" % REL):
            continue
        rid = blip.get("{%s}embed" % REL)
        if not rid or rid not in rels:
            continue
        kind, target, external = rels[rid]
        if kind != "image" or external or target not in names:
            continue
        original = choice[0].find("p:nvSpPr/p:cNvPr", NS)
        if original is not None and original.get("id") and shape.find("*/p:cNvPr", NS) is not None:
            # Store only the ordinal and animation target, never the parsed slide.
            previews[index] = original.get("id")
    return previews


def apply_equation_previews(slide, previews):
    # Indices refer to the unmodified tree. Some slides contain other kinds of
    # AlternateContent as well, which must stay in their original positions.
    for index, block in enumerate(list(slide.iter(ALTERNATE))):
        if index in previews:
            shape = block.find("mc:Fallback", NS)[0]
            shape.find("*/p:cNvPr", NS).set("id", previews[index])
            block.getparent().replace(block, shape)


def motion_in(part):
    # Automatic sequences can have zero clicks. Check namespaces used by both
    # Impress and PowerPoint, including alternate-content branches.
    return any(part.find(".//{*}"+name) is not None for name in
               ("timing","transition","audio","video","media","anim","animMotion","sndAc"))


def still_layouts(archive, names):
    # Master/layout timings can be inherited. Unknown or unusually large
    # layouts retain the full player, without blocking normal conversion.
    limit = MAX_XML
    try:
        for name in names:
            if not (name.startswith(("ppt/slideLayouts/","ppt/slideMasters/")) and name.endswith(".xml")):
                continue
            limit -= archive.getinfo(name).file_size
            if limit < 0 or motion_in(xml(archive,name)):
                return False
    except (OSError,RuntimeError,ValueError,etree.LxmlError,zipfile.BadZipFile,KeyError,zlib.error):
        return False
    return True


def still_images(archive, names):
    # Animated pictures can be ordinary image relationships with no timing
    # information. Leave GIF, WebP, SVG and unknown formats to the full player.
    budget = MAX_XML
    try:
        for name in names:
            if not name.lower().startswith("ppt/media/") or name.endswith("/"):
                continue
            suffix = Path(name).suffix.lower()
            if suffix in {".jpg",".jpeg",".bmp",".emf",".wmf"}:
                continue
            if suffix != ".png" or budget <= 0:
                return False
            # APNG's animation control block precedes the first data chunk.
            # Read bounded headers only, without decoding the pixels.
            with archive.open(name) as stream:
                if stream.read(8) != b"\x89PNG\r\n\x1a\n":
                    return False
                for _ in range(128):
                    header = stream.read(8)
                    if len(header) != 8 or header[4:] == b"acTL":
                        return False
                    if header[4:] == b"IDAT":
                        break
                    skip = int.from_bytes(header[:4],"big") + 4
                    if stream.tell() + skip > 65536 or len(stream.read(skip)) != skip:
                        return False
                else:
                    return False
                budget -= max(4096,stream.tell())
    except (OSError,RuntimeError,ValueError,zipfile.BadZipFile,KeyError,zlib.error):
        return False
    return True


def metadata(archive_path):
    with zipfile.ZipFile(archive_path) as archive:
        names = parts(archive)
        doc = xml(archive, "ppt/presentation.xml")
        if doc.tag != "{%s}presentation" % P:
            raise ValueError("演示文稿 XML 格式不受支持")
        relations = relationships(archive, "ppt/presentation.xml", names)
        links = doc.findall("p:sldIdLst/p:sldId", NS)
        if not 1 <= len(links) <= MAX_PAGES:
            raise ValueError("页数需在 1 至 600 页之间")
        slides = []
        still = still_layouts(archive,names)
        for number, link in enumerate(links, 1):
            kind, slide_path, external = relations[link.get("{%s}id" % REL)]
            if kind != "slide" or external:
                raise ValueError("幻灯片引用无效")
            slide = xml(archive, slide_path)
            rels = relationships(archive, slide_path, names)
            note_paragraphs = []
            for kind, note_path, external in rels.values():
                if kind != "notesSlide" or external:
                    continue
                notes = xml(archive, note_path)
                for shape in notes.findall(".//p:sp", NS):
                    holder = shape.find("p:nvSpPr/p:nvPr/p:ph", NS)
                    if holder is not None and holder.get("type") == "body":
                        for para in shape.findall("p:txBody/a:p", NS):
                            note_paragraphs.append("".join(para.itertext()).strip() if not len(para) else "".join(
                                ("\n" if child.tag == "{%s}br" % A else child.text or "")
                                for child in para.iter() if child.tag in ("{%s}t" % A, "{%s}br" % A)))
            title = ""
            for shape in slide.findall(".//p:sp", NS):
                placeholder = shape.find("p:nvSpPr/p:nvPr/p:ph", NS)
                if placeholder is not None and placeholder.get("type") in {"title","ctrTitle"}:
                    title = " ".join(text.text or "" for text in shape.findall(".//a:t", NS)).strip()
                    break
            warnings = []
            static_only = False
            media = []
            for kind, target, external in rels.values():
                if kind in {"media","audio","video"}:
                    if external:
                        static_only = True
                        warnings.append("使用外链影音，此页改用静态画面")
                    elif target not in media:
                        media.append(target)
                        if Path(target).suffix.lower() not in {".mp4",".m4a",".mp3",".wav",".ogg",".webm",".aac",".m4v",".oga",".opus"}:
                            static_only = True
                            warnings.append("影音格式兼容性有限，此页使用静态画面")
                elif kind in {"oleObject","control","model3d"}:
                    static_only = True
                    warnings.append("嵌入对象使用静态画面")
            if slide.find(".//p:timing", NS) is not None:
                timing = slide.findall(".//p:timing//p:cTn", NS)
                steps = sum(node.get("nodeType") == "clickEffect" for node in timing)
                if not steps:
                    steps = sum(node.get("evt") in {"onClick","onNext"} for node in slide.findall(".//p:timing//p:cond", NS))
            else:
                steps = 0
            if still and (steps or media or static_only or motion_in(slide)):
                still = False
            slides.append({"image": f"slides/{number}.png", "hidden": slide.get("show","1").lower() in {"0","false","off"},
                           "notes": "\n".join(note_paragraphs).strip(), "title": title or f"第 {number} 页",
                           "steps": min(steps, 1000), "warnings": list(dict.fromkeys(warnings)), "staticOnly": static_only,
                           "media": len(media), "_part": slide_path, "_equations": equation_previews(slide, rels, names)})
        return slides, still and still_images(archive,names)


def office(source, outdir, kind, job):
    outdir.mkdir(exist_ok=True)
    # Each invocation gets a fresh profile on the converter's bounded tmpfs.
    # The large working files and outputs continue to use the job volume.
    with tempfile.TemporaryDirectory(prefix="mujian-office-") as directory:
        return _run_office(source, outdir, kind, job, Path(directory))


def _run_office(source, outdir, kind, job, home):
    profile = home / "office-profile"
    profile.mkdir(exist_ok=True)
    user = profile / "user"
    user.mkdir(exist_ok=True)
    registry = ('<?xml version="1.0" encoding="UTF-8"?><oor:items xmlns:oor="http://openoffice.org/2001/registry">'
                '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
                '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>'
                '<item oor:path="/org.openoffice.Office.Common/Filter/PDF/Export">'
                '<prop oor:name="ExportHiddenSlides" oor:op="fuse"><value>true</value></prop></item></oor:items>')
    (user / "registrymodifications.xcu").write_text(registry)
    # A JSON filter overrides LibreOffice's normal image-quality defaults.
    # Setting only ExportHiddenSlides in this private profile preserves them.
    conversion = "pdf:impress_pdf_Export" if kind == "pdf" else "pptx:Impress MS PowerPoint 2007 XML"
    process = subprocess.Popen(["soffice", "-env:UserInstallation=" + profile.as_uri(), "--headless", "--nologo",
                                "--nodefault", "--norestore", "--convert-to", conversion, "--outdir", str(outdir), str(source)],
                               cwd=job, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               env={"PATH":"/usr/local/bin:/usr/bin:/bin","HOME":str(home),"TMPDIR":str(job),
                                    "LANG":"C.UTF-8","SAL_USE_VCLPLUGIN":"svp"})
    try:
        code = process.wait(timeout=240)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    target = outdir / (source.stem + "." + kind)
    if code or not target.is_file() or target.stat().st_size > MAX_OUTPUT:
        raise ValueError("Office 转换失败，请检查文件或另存为 PPTX / PDF 后重试")
    return target


def safe_copy(archive_path, output, slides, reveal_hidden, *, use_previews=False):
    reveal = {page["_part"] for page in slides if reveal_hidden and page["hidden"]}
    previews = {page["_part"]: page["_equations"] for page in slides if use_previews and page.get("_equations")}
    # Most slide packages contain only internal relationships. Their approved
    # rendering copy is already byte-identical, including embedded media.
    with zipfile.ZipFile(archive_path) as archive:
        changed = set()
        for name in archive.namelist():
            if name.endswith(".rels") and any(n.get("TargetMode","").lower()=="external" for n in xml(archive,name)):
                changed.add(name)
    if not changed and not reveal and not previews:
        try:
            os.link(archive_path,output)
        except OSError:
            shutil.copyfile(archive_path,output)
        return
    with zipfile.ZipFile(archive_path) as archive, zipfile.ZipFile(output, "w", allowZip64=False) as out:
        for item in archive.infolist():
            if item.is_dir():
                continue
            name = item.filename
            data = None
            if name in reveal or name in previews:
                root = xml(archive, name)
                if name in reveal:
                    root.set("show", "1")
                if name in previews:
                    apply_equation_previews(root, previews[name])
                data = etree.tostring(root, encoding="utf-8", xml_declaration=True)
            elif name in changed:
                root = xml(archive, name)
                for node in list(root):
                    if node.get("TargetMode", "").lower() == "external":
                        root.remove(node)
                data = etree.tostring(root, encoding="utf-8", xml_declaration=True)
            if data is not None:
                out.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
            else:
                # Stream large embedded media without loading the whole file into memory.
                info = zipfile.ZipInfo(name)
                info.compress_type = item.compress_type
                with archive.open(item) as src, out.open(info, "w") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)


@contextmanager
def open_pdf(path):
    try:
        with pdfium.PdfDocument(path) as doc:
            if pdfraw.FPDF_GetSecurityHandlerRevision(doc) >= 0 or not 1 <= len(doc) <= MAX_PAGES:
                raise ValueError("无法打开 PDF，或文件已加密、超过 600 页")
            yield doc
    except pdfium.PdfiumError as exc:
        raise ValueError("无法读取 PDF，请检查文件是否受保护或已损坏") from exc


def render_page(doc, number, output, slide):
    # Keep only one native PDF bitmap alive. A PIL image may share its buffer.
    with closing(doc[number]) as page:
        size = page.get_size()
        if not all(math.isfinite(n) and n > 0.01 for n in size) or max(size) / min(size) > 50:
            raise ValueError("幻灯片比例不受支持")
        scale = min(1920 / max(size), 3.0)
        with closing(page.render(scale=scale, rev_byteorder=True, draw_annots=True)) as bitmap:
            with bitmap.to_pil() as image:
                slide.update(width=image.width, height=image.height, thumb=f"thumbs/{number+1}.webp")
                image.save(output / slide["image"], compress_level=3)
                image.thumbnail((320, 320), Image.Resampling.LANCZOS, reducing_gap=2.0)
                image.save(output / slide["thumb"], "WEBP", quality=78, method=3)


def paired_pages(slides, count):
    """PDF export may omit all hidden slides. Never guess any other mapping."""
    visible = [slide for slide in slides if not slide["hidden"]]
    if len(slides) != count:
        if len(visible) != count:
            raise ValueError(f"页数不一致：PDF 有 {count} 页，PPTX 共 {len(slides)} 页（可见 {len(visible)} 页）。请从同一版本按原顺序导出 PDF，每页一张幻灯片。")
        slides = visible
    for number, slide in enumerate(slides, 1):
        slide.update(image=f"slides/{number}.png", steps=0, media=0, staticOnly=True, warnings=[])
    return slides


def convert(job, ext):
    source = job / ("source." + ext)
    paired = ext == "pptx" and (job / "source.pdf").is_file()
    extra = (job / "source.pdf").stat().st_size if paired else 0
    if not 0 < source.stat().st_size <= MAX_SOURCE - extra:
        raise ValueError("文件大小超过限制")
    output = job / "output"
    output.mkdir()
    (output / "slides").mkdir()
    (output / "thumbs").mkdir()
    slides = None
    dynamic = None
    still = False
    if ext in {"ppt","pptx"}:
        normalize = ext == "ppt"
        if ext == "pptx":
            with zipfile.ZipFile(source) as archive:
                parts(archive)
                root = xml(archive, "ppt/presentation.xml")
                normalize = root.tag == "{http://purl.oclc.org/ooxml/presentationml/main}presentation"
        deck = office(source, job / "normal", "pptx", job) if normalize else source
        slides, still = metadata(deck)
        if not any(not p["hidden"] for p in slides):
            raise ValueError("全部页面已隐藏，请保留至少一页可放映的幻灯片")
        if paired:
            pdf = job / "source.pdf"
            still = True
        else:
            office_source = output / "deck.pptx"
            safe_copy(deck, office_source, slides, False, use_previews=not still)
            if still and any(page["_equations"] for page in slides):
                # Still decks use the slide images for playback. Keep their approved
                # deck eligible for deduplication and edit just the temporary input.
                office_source = job / "equations.pptx"
                safe_copy(output / "deck.pptx", office_source, slides, False, use_previews=True)
            pdf = office(office_source, job / "pdf", "pdf", job)
            if any(p["hidden"] for p in slides):
                with open_pdf(pdf) as check:
                    missing_hidden_pages = len(check)!=len(slides)
                if missing_hidden_pages:
                    # Older Office builds may ignore the export option. Preserve
                    # page numbering for notes and ink even on these installations.
                    safe_copy(office_source,job/"visible.pptx",slides,True)
                    pdf=office(job/"visible.pptx",job/"pdf","pdf",job)
            dynamic = "deck.pptx"
    elif ext == "pdf":
        pdf = source
    else:
        raise ValueError("不支持的文件格式")
    with open_pdf(pdf) as doc:
        if paired:
            slides = paired_pages(slides, len(doc))
        if slides is not None and len(slides) != len(doc):
            raise ValueError("转换后页面与原稿不一致，请另存为 PPTX 或 PDF")
        if slides is None:
            slides = [{"image":f"slides/{i+1}.png","title":f"第 {i+1} 页","hidden":False,"notes":"",
                       "steps":0,"warnings":[],"staticOnly":True,"media":0} for i in range(len(doc))]
        used = (output / dynamic).stat().st_size if dynamic else 0
        files = [dynamic] if dynamic else []
        for number, slide in enumerate(slides):
            render_page(doc, number, output, slide)
            slide.pop("_part", None)
            slide.pop("_equations", None)
            files.extend((slide["image"], slide["thumb"]))
            used += (output/slide["image"]).stat().st_size+(output/slide["thumb"]).stat().st_size
            if used > MAX_OUTPUT:
                raise ValueError("此文件生成的放映素材超过限制")
    manifest = {"version":1, "dynamic":dynamic, "poster_only":still, "slides":slides, "files":files,
                "width":slides[0]["width"],"height":slides[0]["height"],
                "total_bytes":used, "file_sizes":{name:(output/name).stat().st_size for name in files}}
    if paired:
        manifest["paired"] = True
    (output/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,separators=(",",":")),encoding="utf-8")
