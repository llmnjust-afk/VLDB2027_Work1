#!/usr/bin/env python3
"""Create the editable Figure 2 slide and its matching vector PDF."""

import argparse
from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile


NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}
PACKAGE_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
PACKAGE_TYPES = "http://schemas.openxmlformats.org/package/2006/content-types"
CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.presentationml."
for prefix, uri in NS.items():
    ET.register_namespace(prefix, uri)

# Diagram coordinates and type sizes are PostScript points at publication size.
SIZE = (504, 201)
INK = "242827"
ACCENT = "236367"
CONTEXT = "636965"
RULE = "A5ABA9"
WHITE = "FFFFFF"
FONT = "Latin Modern Roman"


def xml(parent, tag, **attrs):
    prefix, name = tag.split(":")
    qualified = f"{{{NS[prefix]}}}{name}"
    if parent is None:
        return ET.Element(qualified, attrs)
    return ET.SubElement(parent, qualified, attrs)


def emu(points):
    return str(round(12700 * points))


def document(node):
    return ET.tostring(node, encoding="UTF-8", xml_declaration=True)


def transform(props, x, y, w, h, **attrs):
    xfrm = xml(props, "a:xfrm", **attrs)
    xml(xfrm, "a:off", x=emu(x), y=emu(y))
    xml(xfrm, "a:ext", cx=emu(w), cy=emu(h))
    return xfrm


def fill(parent, color):
    if color is None:
        xml(parent, "a:noFill")
    else:
        xml(xml(parent, "a:solidFill"), "a:srgbClr", val=color)


def shape_tree(parent):
    tree = xml(parent, "p:spTree")
    group = xml(tree, "p:nvGrpSpPr")
    xml(group, "p:cNvPr", id="1", name="")
    xml(group, "p:cNvGrpSpPr")
    xml(group, "p:nvPr")
    xfrm = transform(xml(tree, "p:grpSpPr"), 0, 0, 0, 0)
    xml(xfrm, "a:chOff", x="0", y="0")
    xml(xfrm, "a:chExt", cx="0", cy="0")
    return tree


class Slide:
    def __init__(self):
        self.root = xml(None, "p:sld")
        content = xml(self.root, "p:cSld", name="Batch maintenance")
        bg = xml(xml(content, "p:bg"), "p:bgPr")
        fill(bg, WHITE)
        xml(bg, "a:effectLst")
        self.tree = shape_tree(content)
        xml(xml(self.root, "p:clrMapOvr"), "a:masterClrMapping")
        self.next_id = 2

    def graphic(self, name, x, y, w, h, kind="sp", text_box=False, **orientation):
        shape = xml(self.tree, f"p:{kind}")
        if kind == "sp":
            nv = xml(shape, "p:nvSpPr")
            xml(nv, "p:cNvPr", id=str(self.next_id), name=name)
            xml(nv, "p:cNvSpPr", **({"txBox": "1"} if text_box else {}))
        else:
            nv = xml(shape, "p:nvCxnSpPr")
            xml(nv, "p:cNvPr", id=str(self.next_id), name=name)
            xml(nv, "p:cNvCxnSpPr")
        xml(nv, "p:nvPr")
        self.next_id += 1
        props = xml(shape, "p:spPr")
        transform(props, x, y, w, h, **orientation)
        return shape, props

    def vertex(self, name, cx, cy, radius):
        _, props = self.graphic(name, cx-radius, cy-radius, 2*radius, 2*radius)
        xml(xml(props, "a:prstGeom", prst="ellipse"), "a:avLst")
        fill(props, INK)
        fill(xml(props, "a:ln"), None)

    def line(self, name, start, end, *, color=INK, width=.7):
        x1, y1 = start
        x2, y2 = end
        _, props = self.graphic(name, min(x1,x2), min(y1,y2), abs(x2-x1), abs(y2-y1),
                                kind="cxnSp", flipH=str(int(x2<x1)), flipV=str(int(y2<y1)))
        xml(xml(props, "a:prstGeom", prst="line"), "a:avLst")
        fill(xml(props, "a:ln", w=emu(width), cap="flat"), color)

    def text(self, label, x, y, w, *, size=9, color=INK, bold=False, italic=False, align="l"):
        h = 1.5*size
        shape, props = self.graphic(label, x, y-h/2, w, h, text_box=True)
        xml(xml(props, "a:prstGeom", prst="rect"), "a:avLst")
        fill(props, None)
        fill(xml(props, "a:ln"), None)
        body = xml(shape, "p:txBody")
        xml(body, "a:bodyPr", wrap="none", anchor="ctr", lIns="0", tIns="0",
            rIns="0", bIns="0")
        xml(body, "a:lstStyle")
        paragraph = xml(body, "a:p")
        xml(paragraph, "a:pPr", algn=align)
        run = xml(paragraph, "a:r")
        style = xml(run, "a:rPr", lang="en-US", sz=str(round(size*100)),
                    b=str(int(bold)), i=str(int(italic)))
        fill(style, color)
        xml(style, "a:latin", typeface=FONT)
        xml(run, "a:t").text = label


TEX_GLYPHS = str.maketrans({
    "{": r"\{", "}": r"\}", "−": r"\ensuremath{-}", "′": r"\ensuremath{'}",
    "∪": r"\ensuremath{\cup}", "τ": r"\ensuremath{\tau}", "—": "---",
})


class VectorSlide:
    """Export the native slide drawing primitives to PDF at the same scale."""

    def __init__(self):
        self.commands = []

    def vertex(self, _name, cx, cy, radius):
        self.commands.append(rf"\fill[color=c{INK}] ({cx},{cy}) circle[radius={radius}bp];")

    def line(self, _name, start, end, *, color=INK, width=.7):
        x1, y1 = start
        x2, y2 = end
        self.commands.append(rf"\draw[draw=c{color},line width={width}bp,line cap=butt] "
                             rf"({x1},{y1}) -- ({x2},{y2});")

    def text(self, label, x, y, w, *, size=9, color=INK, bold=False, italic=False, align="l"):
        anchor = {"l": "west", "ctr": "center", "r": "east"}[align]
        position = {"l": x, "ctr": x+w/2, "r": x+w}[align]
        font = r"\fontsize{%sbp}{%sbp}\selectfont" % (size, size)
        if bold:
            font += r"\bfseries"
        if italic:
            font += r"\itshape"
        self.commands.append(rf"\node[inner sep=0pt,outer sep=0pt,anchor={anchor},"
                             rf"text=c{color},font={font}] at ({position},{y}) "
                             rf"{{\strut {label.translate(TEX_GLYPHS)}}};")

    def tex(self):
        w, h = SIZE
        lines = [r"\documentclass{standalone}", r"\usepackage[T1]{fontenc}",
                 r"\usepackage{lmodern,tikz}",
                 *(rf"\definecolor{{c{c}}}{{HTML}}{{{c}}}" for c in (INK,ACCENT,CONTEXT,RULE,WHITE)),
                 r"\begin{document}", r"\begin{tikzpicture}[x=1bp,y=-1bp]",
                 rf"\path[use as bounding box] (0,0) rectangle ({w},{h});",
                 r"\begin{pgfinterruptboundingbox}", *self.commands, r"\end{pgfinterruptboundingbox}",
                 r"\end{tikzpicture}", r"\end{document}"]
        return "\n".join(lines)+"\n"


def graph(slide, left, *, final):
    """Same vertex positions in both snapshots; split strokes mark the closure edge."""
    coordinates = {"x": (12,44), "w": (63,44), "u": (12,99),
                   "v": (95,99), "y": (133,74)}
    pos = {v: (left+x, y) for v,(x,y) in coordinates.items()}
    state = "Final" if final else "Old"
    def edge(pair, color, width):
        slide.line(f"{state} edge {pair}", pos[pair[0]], pos[pair[1]], color=color, width=width)
    edge("vy", CONTEXT, .8)
    edge("uw", ACCENT, 1.8)
    edge("vw", ACCENT, 1.8)
    if final:
        edge("wx", ACCENT, 1.8)
        edge("ux", ACCENT, 2.6)
        edge("ux", WHITE, .85)
        slide.text("+wx", left+21, 37, 31, size=8.4, italic=True, align="ctr")
    else:
        edge("ux", CONTEXT, .8)
        edge("uv", INK, 1.0)
        slide.line("Deleted edge mark", (left+52,102.3), (left+55,95.7), width=1.1)
        slide.text("−uv", left+42, 109, 25, size=8.4, italic=True, align="ctr")
    labels = {"x": (-10,-3), "w": (-4,-10), "u": (-10,4), "v": (-3,10), "y": (5,-3)}
    for name,(cx,cy) in pos.items():
        slide.vertex(f"{state} vertex {name}",cx,cy,2)
        dx,dy = labels[name]
        slide.text(name, cx+dx, cy+dy, 10, size=10, italic=True)


def draw_framework(s):
    s.text("(a)  Old graph G", 4, 8, 142, bold=True, size=10.1)
    s.text("(b)  Batch-end graph G′", 168, 8, 158, bold=True, size=10.1)
    s.text("(c)  Labels on live edges", 345, 8, 155, bold=True, size=10.1)
    graph(s, 6, final=False)
    graph(s, 172, final=True)
    s.text("Surviving mates of the deleted edge", 4, 126, 150, size=8.6)
    s.text("S = {uw, vw}", 4, 141, 150, italic=True, size=10.2, color=ACCENT)
    s.text("Seed set", 168, 126, 53, size=8.6)
    s.text("S ∪ {wx}", 221, 126, 115, italic=True, size=9.7, color=ACCENT)
    s.text("Closure", 168, 141, 53, size=8.6)
    s.text("R = {uw, vw, wx, ux}", 221, 141, 115, italic=True, size=9.7, color=ACCENT)

    # The count is obtained in the fused closure scan. Outside vy is never scanned.
    columns = [(342,29), (373,51), (427,32), (464,36)]
    for (x,w),heading in zip(columns, ("Edge", "Support in R", "Old τ", "New τ")):
        s.text(heading, x, 33, w, size=8.5, align="ctr")
    def rule(name, y, color=RULE):
        s.line(name, (346,y), (500,y), width=.55, color=color)
    rule("Header rule", 41, INK)
    data = [("uw","1","3","3"), ("vw","0","3","2"),
            ("wx","1","—","3"), ("ux","1","2","3"), ("vy","—","2","2")]
    for y,row in zip((51,65,79,93,113), data):
        outside = row[0] == "vy"
        for j,((x,w),value) in enumerate(zip(columns,row)):
            s.text(value, x, y, w, size=9.5, align="ctr", italic=(j==0),
                   color=CONTEXT if outside else (ACCENT if j==0 else INK))
    rule("Separate unchanged outside label", 102)
    s.text("Reuse the label of vy outside R.", 346, 126, 154, size=8.6)
    s.text("The bucket residual is empty.", 346, 141, 154, size=8.6)
    s.line("Execution divider", (4,159), (500,159), width=.48, color=RULE)
    s.text("Parallel-capable", 4, 172, 75, size=8.8, bold=True)
    s.text("Collect old mates. In G′, discover R, count support and build XOR signatures in one pass.",
           86, 172, 414, size=8.8)
    s.text("Serial work", 4, 189, 75, size=8.8, bold=True)
    s.text("Reduce the batch and apply net edits. Label low-support edges, then bucket-peel any residual.",
           86, 189, 414, size=8.8)


def make_slide():
    slide = Slide()
    draw_framework(slide)
    return slide.root


def relationships(*links):
    root = ET.Element("Relationships", xmlns=PACKAGE_REL)
    for i, (kind, target) in enumerate(links, 1):
        ET.SubElement(root, "Relationship", Id=f"rId{i}", Type=f"{NS['r']}/{kind}", Target=target)
    return document(root)


def presentation_parts():
    r_id = f"{{{NS['r']}}}id"
    presentation = xml(None, "p:presentation")
    xml(xml(presentation, "p:sldMasterIdLst"), "p:sldMasterId",
        id="2147483648", **{r_id: "rId1"})
    xml(xml(presentation, "p:sldIdLst"), "p:sldId", id="256", **{r_id: "rId2"})
    xml(presentation, "p:sldSz", cx=emu(SIZE[0]), cy=emu(SIZE[1]), type="custom")
    xml(presentation, "p:notesSz", cx=emu(540), cy=emu(720))

    master = xml(None, "p:sldMaster")
    shape_tree(xml(master, "p:cSld", name="Figure 2"))
    xml(master, "p:clrMap", bg1="lt1", tx1="dk1", bg2="lt2", tx2="dk2",
        accent1="accent1", accent2="accent2", accent3="accent3", accent4="accent4",
        accent5="accent5", accent6="accent6", hlink="hlink", folHlink="folHlink")
    xml(xml(master, "p:sldLayoutIdLst"), "p:sldLayoutId",
        id="2147483649", **{r_id: "rId1"})
    xml(master, "p:txStyles")

    layout = xml(None, "p:sldLayout", type="blank", preserve="1")
    shape_tree(xml(layout, "p:cSld", name="Blank"))
    xml(xml(layout, "p:clrMapOvr"), "a:masterClrMapping")

    theme = xml(None, "a:theme", name="Trussness framework")
    elements = xml(theme, "a:themeElements")
    scheme = xml(elements, "a:clrScheme", name="Framework")
    palette = dict(dk1=INK, lt1=WHITE, dk2=CONTEXT, lt2="F1F3F2",
                   accent1=ACCENT, accent2=CONTEXT, accent3=RULE, accent4=INK,
                   accent5=CONTEXT, accent6=RULE, hlink=ACCENT, folHlink=ACCENT)
    for role, color in palette.items():
        fill_color = xml(scheme, f"a:{role}")
        xml(fill_color, "a:srgbClr", val=color)
    font_scheme = xml(elements, "a:fontScheme", name=FONT)
    for role in ("major", "minor"):
        family = xml(font_scheme, f"a:{role}Font")
        xml(family, "a:latin", typeface=FONT)
        xml(family, "a:ea", typeface="")
        xml(family, "a:cs", typeface="")
    fmt = xml(elements, "a:fmtScheme", name="Framework")
    style_lists = [
        xml(fmt, f"a:{tag}") for tag in ("fillStyleLst", "lnStyleLst", "effectStyleLst", "bgFillStyleLst")
    ]
    for width in ("6350", "12700", "19050"):
        xml(xml(style_lists[0], "a:solidFill"), "a:schemeClr", val="phClr")
        style = xml(style_lists[1], "a:ln", w=width, cap="flat", cmpd="sng", algn="ctr")
        xml(xml(style, "a:solidFill"), "a:schemeClr", val="phClr")
        xml(xml(style_lists[2], "a:effectStyle"), "a:effectLst")
        xml(xml(style_lists[3], "a:solidFill"), "a:schemeClr", val="phClr")

    return {
        "ppt/presentation.xml": (presentation, CONTENT_TYPE + "presentation.main+xml"),
        "ppt/slideMasters/slideMaster1.xml": (master, CONTENT_TYPE + "slideMaster+xml"),
        "ppt/slideLayouts/slideLayout1.xml": (layout, CONTENT_TYPE + "slideLayout+xml"),
        "ppt/slides/slide1.xml": (make_slide(), CONTENT_TYPE + "slide+xml"),
        "ppt/theme/theme1.xml": (theme, "application/vnd.openxmlformats-officedocument.theme+xml"),
    }


def write_pptx(output):
    parts = presentation_parts()
    mappings = [
        ("_rels/.rels", (("officeDocument", "ppt/presentation.xml"),)),
        ("ppt/_rels/presentation.xml.rels",
         (("slideMaster", "slideMasters/slideMaster1.xml"), ("slide", "slides/slide1.xml"))),
        ("ppt/slideMasters/_rels/slideMaster1.xml.rels",
         (("slideLayout", "../slideLayouts/slideLayout1.xml"), ("theme", "../theme/theme1.xml"))),
        ("ppt/slideLayouts/_rels/slideLayout1.xml.rels",
         (("slideMaster", "../slideMasters/slideMaster1.xml"),)),
        ("ppt/slides/_rels/slide1.xml.rels",
         (("slideLayout", "../slideLayouts/slideLayout1.xml"),)),
    ]
    content = ET.Element("Types", xmlns=PACKAGE_TYPES)
    ET.SubElement(content, "Default", Extension="xml", ContentType="application/xml")
    ET.SubElement(content, "Default", Extension="rels",
                  ContentType="application/vnd.openxmlformats-package.relationships+xml")
    for name, (_, mime) in parts.items():
        ET.SubElement(content, "Override", PartName="/" + name, ContentType=mime)
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "w", ZIP_DEFLATED) as deck:
        deck.writestr("[Content_Types].xml", document(content))
        for name, (body, _) in parts.items():
            deck.writestr(name, document(body))
        for name, targets in mappings:
            deck.writestr(name, relationships(*targets))


def write_pdf(output):
    slide = VectorSlide()
    draw_framework(slide)
    with TemporaryDirectory(prefix="vldb-framework-") as work:
        temp = Path(work)
        source = temp / "diagram.tex"
        source.write_text(slide.tex(), encoding="utf-8")
        result = run(["pdflatex", "-interaction=nonstopmode", "-halt-on-error", source.name],
                     cwd=temp, capture_output=True, text=True, check=False)
        if result.returncode:
            raise RuntimeError(result.stdout + result.stderr)
        output.parent.mkdir(parents=True, exist_ok=True)
        copyfile(temp / "diagram.pdf", output)


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path,
                        default=root / "paper/figures/figure2-fused-pruned.pptx")
    parser.add_argument("--pdf-output", type=Path, help="write the matching vector PDF via pdflatex")
    args = parser.parse_args()
    write_pptx(args.output)
    print(args.output.resolve())
    if args.pdf_output is not None:
        write_pdf(args.pdf_output)
        print(args.pdf_output.resolve())


if __name__ == "__main__":
    main()
