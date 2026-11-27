"""changes.md -> changes.pdf (one block per replaced sentence: collateral, field, verdict, was, now)."""
import re
import sys
from collections import Counter
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

src, dst = Path(sys.argv[1]), Path(sys.argv[2])
F = r"C:\Windows\Fonts"
pdfmetrics.registerFont(TTFont("U", F + r"\ARIALUNI.TTF"))      # wide Unicode coverage for sentences
pdfmetrics.registerFont(TTFont("B", F + r"\arialbd.ttf"))
pdfmetrics.registerFont(TTFont("A", F + r"\arial.ttf"))
from reportlab.pdfbase.ttfonts import TTFontFile
A_MAP = TTFontFile(F + r"\arial.ttf").charToGlyph
U_MAP = TTFontFile(F + r"\ARIALUNI.TTF").charToGlyph
MISSING = set()


def esc(t: str) -> str:
    """XML-escape; characters Arial lacks are drawn with Arial Unicode."""
    out = []
    for ch in t:
        e = escape(ch)
        if ord(ch) > 126 and ord(ch) not in A_MAP:
            if ord(ch) in U_MAP:
                e = f'<font name="U">{e}</font>'
            else:
                MISSING.add(ch)
        out.append(e)
    return "".join(out)

st = {
    "title": ParagraphStyle("t", fontName="B", fontSize=18, leading=22, spaceAfter=6),
    "h": ParagraphStyle("h", fontName="B", fontSize=13, leading=16, spaceBefore=8, spaceAfter=6),
    "key": ParagraphStyle("k", fontName="B", fontSize=8.5, leading=10.5, textColor=colors.HexColor("#1f3a5f")),
    "was": ParagraphStyle("w", fontName="A", fontSize=8, leading=10, leftIndent=34, firstLineIndent=-26,
                          textColor=colors.HexColor("#9b1c1c")),
    "now": ParagraphStyle("n", fontName="A", fontSize=8, leading=10, leftIndent=34, firstLineIndent=-26,
                          textColor=colors.HexColor("#14532d"), spaceAfter=5),
    "body": ParagraphStyle("b", fontName="U", fontSize=9, leading=12),
}
HEAD = re.compile(r"^- (F[123]-\S+) \[([^\]]+)\](?: \(([A-Z ]+)\))?$")

sections, cur, ent = [], None, None
for line in src.read_text(encoding="utf-8").splitlines():
    if line.startswith("# "):
        cur = [line[2:], []]
        sections.append(cur)
    elif (m := HEAD.match(line)):
        ent = {"key": m[1], "field": m[2], "verdict": m[3] or "", "was": "", "now": ""}
        cur[1].append(ent)
    elif line.startswith("  - was: "):
        ent["was"] = line[9:]
    elif line.startswith("  - now: "):
        ent["now"] = line[9:]
    elif line.strip():
        sys.exit(f"unexpected line: {line[:120]}")

main = sections[0][1]
by_fmt = Counter(e["key"][:2] for e in main)
by_verdict = Counter(e["verdict"] for e in main)
collaterals = len({e["key"] for e in main})

story = [Paragraph("Corrected collaterals: sentences replaced", st["title"]),
         Paragraph(f"{len(main):,} sentences replaced in {collaterals:,} collaterals. "
                   "Each entry shows the collateral, the field, the verdict, the old sentence (was) "
                   "and the corrected sentence (now). Only the sentence text changed; HTML tags, "
                   "attributes and line breaks are unchanged.", st["body"]), Spacer(1, 8)]
rows = [["", "Sentences"]]
for f, name in (("F1", "Format 1 (cmi_reports)"), ("F2", "Format 2 (cmi_reportsummery)"),
                ("F3", "Format 3 (cmi_report_dynamic)")):
    rows.append([name, f"{by_fmt[f]:,}"])
for v, n in by_verdict.most_common():
    rows.append([v, f"{n:,}"])
rows.append(["Total", f"{len(main):,}"])
t = Table(rows, colWidths=[80 * mm, 30 * mm])
t.setStyle(TableStyle([("FONT", (0, 0), (-1, -1), "U", 9), ("FONT", (0, 0), (-1, 0), "B", 9),
                       ("FONT", (0, -1), (-1, -1), "B", 9), ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                       ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.black),
                       ("LINEABOVE", (0, -1), (-1, -1), 0.6, colors.black),
                       ("LINEBELOW", (0, 3), (-1, 3), 0.3, colors.grey)]))
story += [t, PageBreak()]

import json
NAMES = {}
for ev in json.loads(Path(sys.argv[3]).read_text(encoding="utf-8")):
    NAMES.setdefault(ev["report"], (ev.get("name") or "").strip())
FMT = {"F1": "Format 1", "F2": "Format 2", "F3": "Format 3"}
st["coll"] = ParagraphStyle("c", fontName="B", fontSize=10, leading=13, spaceBefore=7, spaceAfter=3,
                            textColor=colors.white, backColor=colors.HexColor("#1f3a5f"), borderPadding=(2, 3, 2, 3))
st["key"].leftIndent = 4
no_name = set()

for title, ents in sections:
    story.append(Paragraph(escape(title), st["h"]))
    count = Counter(e["key"] for e in ents)
    prev = None
    for e in ents:
        if e["key"] != prev:
            prev = e["key"]
            name = NAMES.get(e["key"]) or ""
            if not name:
                no_name.add(e["key"])
            n = count[e["key"]]
            story.append(Paragraph(f"{FMT[e['key'][:2]]}  ·  {escape(e['key'])}  ·  {esc(name or '(name not found)')}"
                                   f'<font name="A" size="8">   ({n} sentence{"s" if n > 1 else ""})</font>',
                                   st["coll"]))
            story[-1].keepWithNext = 1
        label = f"[{e['field']}]" + (f"  —  {e['verdict']}" if e["verdict"] else "")
        if not e["was"] and not e["now"]:
            story.append(Paragraph(escape(label), st["key"]))
            story.append(Paragraph("The source has a space inside a link tag (\"J. Crew\" / \"J.Crew\"). The "
                                   "sentence was replaced; the space was left where it is so the tag stays "
                                   "unchanged.", st["now"]))
            continue
        story.append(KeepTogether([
            Paragraph(escape(label), st["key"]),
            Paragraph('<font name="B">was:</font>  ' + esc(e["was"]), st["was"]),
            Paragraph('<font name="B">now:</font>  ' + esc(e["now"]), st["now"]),
        ]))


def footer(c, doc):
    c.saveState()
    c.setFont("U", 7.5)
    c.setFillColor(colors.grey)
    c.drawString(15 * mm, 9 * mm, "Corrected collaterals: sentences replaced")
    c.drawRightString(A4[0] - 15 * mm, 9 * mm, f"Page {doc.page}")
    c.restoreState()


doc = SimpleDocTemplate(str(dst), pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                        topMargin=14 * mm, bottomMargin=16 * mm,
                        title="Corrected collaterals: sentences replaced")
doc.build(story, onFirstPage=footer, onLaterPages=footer)
print("collaterals with no name:", sorted(no_name)[:20], len(no_name))
print("characters in no font:", [hex(ord(c)) for c in sorted(MISSING)])
print(f"entries: {sum(len(s[1]) for s in sections)}  pages: {doc.page}  -> {dst}")
