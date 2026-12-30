"""Synthetic Office Math regressions. Run in the NAS conversion image, offline."""
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import tempfile
from zipfile import ZipFile

from lxml import etree as ET
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from renderer import convert as cv
from worker import validate_output


def equation(slide, mode):
    box = tuple(map(Inches, (1, 1, 4, 1)))
    obj = slide.shapes.add_textbox(*box)
    shape = obj._element
    para = shape.find("p:txBody/a:p", cv.NS)
    para.append(ET.fromstring(f"""
        <a14:m xmlns:a14="http://schemas.microsoft.com/office/drawing/2010/main"
               xmlns:m="{cv.M}" xmlns:a="{cv.A}">
          <m:oMathPara><m:oMath><m:f>
            <m:num><m:r><a:rPr sz="2400"/><m:t>12</m:t></m:r></m:num>
            <m:den><m:r><a:rPr sz="2400"/><m:t>37</m:t></m:r></m:den>
          </m:f></m:oMath></m:oMathPara>
        </a14:m>"""))
    if mode == "raw":
        return
    if mode == "pic":
        slide.shapes.add_group_shape([obj])
    block = ET.Element(cv.ALTERNATE, nsmap={"mc": cv.MC, "a14": "http://schemas.microsoft.com/office/drawing/2010/main"})
    shape.getparent().replace(shape, block)
    ET.SubElement(block, "{%s}Choice" % cv.MC, Requires="a14").append(shape)
    fallback = ET.SubElement(block, "{%s}Fallback" % cv.MC)
    bitmap = io.BytesIO()
    # A distinctive swatch makes it unambiguous which branch the final PNG used.
    Image.new("RGB", (400, 100), (20, 150, 78)).save(bitmap, "PNG")
    pic = slide.shapes.add_picture(bitmap, *box)._element
    if mode == "pic":
        pic.find("p:nvPicPr/p:cNvPr", cv.NS).set("id", "987")
        fallback.append(pic)
    else:
        replacement = deepcopy(shape)
        replacement.remove(replacement.find("p:txBody", cv.NS))
        fill = pic.find("p:blipFill", cv.NS)
        fill.tag = "{%s}blipFill" % cv.A
        prop = replacement.find("p:spPr", cv.NS)
        existing = prop.find("a:noFill", cv.NS)
        if existing is not None:
            prop.remove(existing)
        prop.append(fill)
        fallback.append(replacement)
        pic.getparent().remove(pic)


def fixture(path, animate):
    prs = Presentation()
    for mode in ("sp", "pic", "raw", "plain"):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        if mode == "plain":
            text = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
            text.text = "Plain"
            if animate:
                text.text_frame.paragraphs[0].runs[0].hyperlink.address = "https://example.invalid/slide"
        else:
            equation(slide, mode)
    prs.slides[1]._element.set("show", "0")
    if animate:
        # An effect targeting the original (not the fallback picture's) id.
        prs.slides[1]._element.append(ET.fromstring(f"""
          <p:timing xmlns:p="{cv.P}"><p:tnLst><p:par><p:cTn id="1" nodeType="clickEffect">
          <p:childTnLst><p:animEffect transition="in" filter="fade"><p:cBhvr>
            <p:cTn id="2" dur="500"/><p:tgtEl><p:spTgt spid="2"/></p:tgtEl>
          </p:cBhvr></p:animEffect></p:childTnLst></p:cTn></p:par></p:tnLst></p:timing>"""))
    prs.save(path)


def check_selection(archive, name):
    names = cv.parts(archive)
    rels = cv.relationships(archive, name, names)
    slide = cv.xml(archive, name)
    block = slide.find(".//mc:AlternateContent", cv.NS)
    assert cv.equation_previews(slide, rels, names) == {0: "2"}
    blip = block.find(".//a:blip", cv.NS)
    rid = blip.get("{%s}embed" % cv.REL)
    kind, path, _ = rels[rid]
    for bad in ({}, {rid: (kind, path, True)}, {rid: (kind, "missing.png", False)}, {rid: ("media", path, False)}):
        assert not cv.equation_previews(slide, bad, names)
    blip.set("{%s}link" % cv.REL, "rIdOther")
    assert not cv.equation_previews(slide, rels, names)
    blip.attrib.pop("{%s}link" % cv.REL)
    other = deepcopy(block)
    other.find(".//m:oMath", cv.NS).tag = "{%s}notMath" % cv.M
    block.addprevious(other)
    previews = cv.equation_previews(slide, rels, names)
    assert previews == {1: "2"}
    cv.apply_equation_previews(slide, previews)
    assert list(slide.iter(cv.ALTERNATE)) == [other]

def check(folder, animate):
    source = folder / "source.pptx"
    fixture(source, animate)
    digest = hashlib.sha256(source.read_bytes()).digest()
    slides, still = cv.metadata(source)
    assert still != animate and slides[1]["hidden"]
    assert [s["_equations"] for s in slides] == [{0: "2"}, {0: "2"}, {}, {}]
    with ZipFile(source) as package:
        check_selection(package, slides[0]["_part"])
    cv.convert(folder, "pptx")
    assert hashlib.sha256(source.read_bytes()).digest() == digest
    output = folder / "output"
    validate_output(output)
    result = json.loads((output / "manifest.json").read_bytes())
    assert result["poster_only"] == still
    assert result["slides"][1]["steps"] == int(animate)
    assert all(not key.startswith("_") for s in result["slides"] for key in s)
    approved = output / "deck.pptx"
    if still:
        assert source.read_bytes() == approved.read_bytes()
    rendered = folder / "equations.pptx" if still else approved
    with ZipFile(rendered) as package, ZipFile(source) as original:
        for entry in package.namelist():
            if entry.endswith(".rels"):
                assert all(r.get("TargetMode") != "External" for r in cv.xml(package, entry))
        for page in slides[:2]:
            root = cv.xml(package, page["_part"])
            assert not list(root.iter(cv.ALTERNATE))
            with Image.open(output / page["image"]) as image:
                red, green, blue = image.getpixel((image.width // 4, image.height // 5))
                assert green > 120 and red < 45 and blue < 105
        second = cv.xml(package, slides[1]["_part"])
        assert second.get("show") == "0"
        assert second.find(".//p:pic/p:nvPicPr/p:cNvPr", cv.NS).get("id") == "2"
        if animate:
            assert second.find(".//p:spTgt", cv.NS).get("spid") == "2"
        for page in slides[2:]:
            assert package.read(page["_part"]) == original.read(page["_part"])
    with Image.open(output / slides[2]["image"]) as image:
        # No preview here. A worker without LibreOffice Math produces an empty page.
        ink = image.convert("L").point(lambda value: 255 if value < 125 else 0)
        assert ink.histogram()[255] > 250, "Missing native Office Math fraction"
    visible = folder / "retry.pptx"
    cv.safe_copy(rendered, visible, slides, True)
    with ZipFile(visible) as package:
        second = cv.xml(package, slides[1]["_part"])
        assert second.get("show") == "1" and second.find(".//p:pic", cv.NS) is not None
    print("Passed", "motion" if animate else "still", "with both preview encodings, hidden slide and raw Math")


if __name__ == "__main__":
    for motion in (False, True):
        with tempfile.TemporaryDirectory() as scratch:
            check(Path(scratch), motion)
