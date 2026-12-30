"""Stream a picture presentation with optional reviewed PowerPoint speaker notes."""
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

P = "http://schemas.openxmlformats.org/presentationml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS = f'xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{R}"'
MIME = "application/vnd.openxmlformats-officedocument.presentationml."
GROUP = ('<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
         '<p:grpSpPr/>')
MAP = ('<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" '
       'accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" '
       'accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>')
INHERIT = '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'


def relationships(*items):
    links = ''.join(f'<Relationship Id="rId{i}" Type="{R}/{kind}" Target="{path}"/>'
                    for i, (kind, path) in enumerate(items, 1))
    return ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + links + '</Relationships>')


def theme():
    colors = dict(dk1="000000", lt1="FFFFFF", dk2="172820", lt2="F7F6F2",
                  accent1="174B3C", accent2="D8EE96", accent3="396789", accent4="BA6B42",
                  accent5="945379", accent6="60996A", hlink="175DAD", folHlink="784C95")
    palette = ''.join(f'<a:{k}><a:srgbClr val="{v}"/></a:{k}>' for k,v in colors.items())
    fonts = '<a:latin typeface="Arial"/><a:ea typeface=""/><a:cs typeface=""/>'
    fill = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    lines = ''.join(f'<a:ln w="{w}">{fill}</a:ln>' for w in (9525,25400,38100))
    effects = '<a:effectStyle><a:effectLst/></a:effectStyle>' * 3
    return f"""<a:theme xmlns:a="{A}" name="Public"><a:themeElements>
      <a:clrScheme name="Public">{palette}</a:clrScheme>
      <a:fontScheme name="Public"><a:majorFont>{fonts}</a:majorFont><a:minorFont>{fonts}</a:minorFont></a:fontScheme>
      <a:fmtScheme name="Public"><a:fillStyleLst>{fill*3}</a:fillStyleLst><a:lnStyleLst>{lines}</a:lnStyleLst>
      <a:effectStyleLst>{effects}</a:effectStyleLst><a:bgFillStyleLst>{fill*3}</a:bgFillStyleLst></a:fmtScheme>
    </a:themeElements></a:theme>"""


def slide_xml(n, size, canvas):
    w, h = size
    cx, cy = canvas
    ratio = min(cx/w, cy/h)
    x, y = round(w*ratio), round(h*ratio)
    return f"""<p:sld {NS}><p:cSld><p:spTree>{GROUP}
      <p:pic><p:nvPicPr><p:cNvPr id="2" name="Page {n}"/><p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr>
      <p:blipFill><a:blip r:embed="rId2"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>
      <p:spPr><a:xfrm><a:off x="{(cx-x)//2}" y="{(cy-y)//2}"/><a:ext cx="{x}" cy="{y}"/></a:xfrm>
      <a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>
    </p:spTree></p:cSld>{INHERIT}</p:sld>"""


def notes_shapes(text=""):
    # The notes page has a slide preview above a native, editable body placeholder.
    paragraphs = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        paragraphs.append(f'<a:p><a:r><a:t>{escape(line)}</a:t></a:r></a:p>' if line else '<a:p/>')
    return f"""<p:cSld><p:spTree>{GROUP}
      <p:sp><p:nvSpPr><p:cNvPr id="2" name="Slide"/><p:cNvSpPr/>
        <p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr>
        <p:spPr><a:xfrm><a:off x="457200" y="457200"/><a:ext cx="5943600" cy="3657600"/></a:xfrm></p:spPr>
      </p:sp>
      <p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes"/><p:cNvSpPr/>
        <p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>
        <p:spPr><a:xfrm><a:off x="457200" y="4572000"/><a:ext cx="5943600" cy="4114800"/></a:xfrm></p:spPr>
        <p:txBody><a:bodyPr/><a:lstStyle/>{''.join(paragraphs)}</p:txBody>
      </p:sp></p:spTree></p:cSld>"""


def presentation_bytes(output, directory, slides):
    pages = range(1, len(slides)+1)
    width, height = slides[0]["width"], slides[0]["height"]
    scale = 12192000 / max(width, height)
    # PowerPoint accepts slide dimensions between 1 and 56 inches.
    cx, cy = (max(914400, round(d*scale)) for d in (width, height))
    parts = {"presentation":"presentation.main", "slideMasters/slideMaster1":"slideMaster",
             "slideLayouts/slideLayout1":"slideLayout", **{f"slides/slide{n}":"slide" for n in pages}}
    notes_pages = {n for n, slide in enumerate(slides, 1) if slide.get("notes")}
    links = [("slideMaster", "slideMasters/slideMaster1.xml")]
    links.extend(("slide", f"slides/slide{n}.xml") for n in pages)
    notes_master = ""
    if notes_pages:
        parts["notesMasters/notesMaster1"] = "notesMaster"
        parts.update({f"notesSlides/notesSlide{n}":"notesSlide" for n in sorted(notes_pages)})
        links.append(("notesMaster", "notesMasters/notesMaster1.xml"))
        notes_master = f'<p:notesMasterIdLst><p:notesMasterId r:id="rId{len(links)}"/></p:notesMasterIdLst>'
    types = ''.join(f'<Override PartName="/ppt/{name}.xml" ContentType="{MIME}{kind}+xml"/>'
                    for name,kind in parts.items())
    slide_ids = ''.join(f'<p:sldId id="{255+n}" r:id="rId{n+1}"/>' for n in pages)
    blank = f'<p:cSld><p:spTree>{GROUP}</p:spTree></p:cSld>'
    with ZipFile(output, "w", compression=ZIP_DEFLATED, compresslevel=1) as z:
        z.writestr("[Content_Types].xml", f"""<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
          <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
          <Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>
          <Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>
          {types}</Types>""")
        z.writestr("_rels/.rels", relationships(("officeDocument","ppt/presentation.xml")))
        z.writestr("ppt/presentation.xml", f"""<p:presentation {NS}>
          <p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>
          {notes_master}<p:sldIdLst>{slide_ids}</p:sldIdLst><p:sldSz cx="{cx}" cy="{cy}"/>
          <p:notesSz cx="6858000" cy="9144000"/></p:presentation>""")
        z.writestr("ppt/_rels/presentation.xml.rels", relationships(*links))
        if notes_pages:
            z.writestr("ppt/notesMasters/notesMaster1.xml",
                       f'<p:notesMaster {NS}>{notes_shapes()}{MAP}<p:notesStyle/></p:notesMaster>')
            z.writestr("ppt/notesMasters/_rels/notesMaster1.xml.rels", relationships(("theme","../theme/theme1.xml")))
        z.writestr("ppt/theme/theme1.xml", theme())
        z.writestr("ppt/slideMasters/slideMaster1.xml", f"""<p:sldMaster {NS}>{blank}{MAP}
          <p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst></p:sldMaster>""")
        z.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", relationships(
            ("slideLayout","../slideLayouts/slideLayout1.xml"), ("theme","../theme/theme1.xml")))
        z.writestr("ppt/slideLayouts/slideLayout1.xml", f'<p:sldLayout {NS} type="blank">{blank}{INHERIT}</p:sldLayout>')
        z.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", relationships(
            ("slideMaster","../slideMasters/slideMaster1.xml")))
        for n, slide in enumerate(slides, 1):
            z.writestr(f"ppt/slides/slide{n}.xml", slide_xml(n, (slide["width"],slide["height"]), (cx,cy)))
            slide_links = [("slideLayout","../slideLayouts/slideLayout1.xml"), ("image",f"../media/{n}.png")]
            if n in notes_pages:
                slide_links.append(("notesSlide",f"../notesSlides/notesSlide{n}.xml"))
                z.writestr(f"ppt/notesSlides/notesSlide{n}.xml",
                           f'<p:notes {NS}>{notes_shapes(slide["notes"])}{INHERIT}</p:notes>')
                z.writestr(f"ppt/notesSlides/_rels/notesSlide{n}.xml.rels", relationships(
                    ("notesMaster","../notesMasters/notesMaster1.xml"), ("slide",f"../slides/slide{n}.xml")))
            z.writestr(f"ppt/slides/_rels/slide{n}.xml.rels", relationships(*slide_links))
            # PNGs are already compressed. Drain continuously even for a large single slide.
            entry = ZipInfo(f"ppt/media/{n}.png")
            entry.compress_type = ZIP_STORED
            with (directory/f"{n}.png").open("rb") as src, z.open(entry, "w") as dest:
                while block := src.read(512 * 1024):
                    dest.write(block)
                    yield b"".join(output.drain())
    yield b"".join(output.drain())
