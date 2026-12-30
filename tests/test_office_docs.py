"""Office uploads over Signal (1 Dec 2026): pptx/docx/xlsx are detected and
read as text, not handed to the vision model as a picture.

Standalone, no pytest, no network, no models. Every file is generated here
with invented content. Exits non-zero on failure.
"""
import io
import os
import shutil
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
os.environ["CHIP_OFFICE_CACHE"] = tempfile.mkdtemp(prefix="office_cache_")   # never the real cache
from skills import documents as d  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


T = tempfile.mkdtemp(prefix="office_docs_")

# ── a deck: title + bullets, table, chart, group, picture, notes, hidden slide
import pptx  # noqa: E402
from pptx.chart.data import CategoryChartData  # noqa: E402
from pptx.enum.chart import XL_CHART_TYPE  # noqa: E402
from pptx.util import Inches  # noqa: E402

pres = pptx.Presentation()
s1 = pres.slides.add_slide(pres.slide_layouts[1])
s1.shapes.title.text = "Quarterly Widget Plan"
body = s1.placeholders[1].text_frame
body.text = "Ship the blue widget"
sub = body.add_paragraph(); sub.text = "Pilot in Ostrava"; sub.level = 1
s1.notes_slide.notes_text_frame.text = "Mention the zebra budget"
s2 = pres.slides.add_slide(pres.slide_layouts[5])
s2.shapes.title.text = "Numbers"
tbl = s2.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(4), Inches(1)).table
tbl.cell(0, 0).text, tbl.cell(0, 1).text = "Region", "Units"
tbl.cell(1, 0).text, tbl.cell(1, 1).text = "North", "42"
cd = CategoryChartData(); cd.categories = ["Q1", "Q2"]; cd.add_series("Sales", (7, 9))
ch = s2.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(4), Inches(4), Inches(2), cd).chart
ch.has_title = True; ch.chart_title.text_frame.text = "Sales by quarter"
grp = s2.shapes.add_group_shape()
grp.shapes.add_textbox(Inches(6), Inches(6), Inches(2), Inches(1)).text_frame.text = "grouped aside"
png = os.path.join(T, "dot.png")
open(png, "wb").write(bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"))
s2.shapes.add_picture(png, Inches(7), Inches(1))
s3 = pres.slides.add_slide(pres.slide_layouts[5])
s3.shapes.title.text = "Backup slide"
s3._element.set("show", "0")
deck = os.path.join(T, "plan.pptx")
pres.save(deck)

text, note = d.read_any(deck, max_chars=None)
check("deck: title and bullet", "Slide 1: Quarterly Widget Plan" in text and "Ship the blue widget" in text, text)
check("deck: sub-bullet indented", "  Pilot in Ostrava" in text, text)
check("deck: speaker notes", "Speaker notes: Mention the zebra budget" in text, text)
check("deck: table rows", "Region | Units" in text and "North | 42" in text, text)
check("deck: chart title and values", "[Chart: Sales by quarter] Sales: Q1: 7.0, Q2: 9.0" in text, text)
check("deck: group shape read", "grouped aside" in text, text)
check("deck: hidden slide marked", "Slide 3 (hidden): Backup slide" in text, text)
check("deck: title not repeated in body", text.count("Quarterly Widget Plan") == 1, text)
check("deck: note counts slides and pictures", note == "3 slide(s); 1 picture(s) not read", note)

pic_only = pptx.Presentation()
pic_only.slides.add_slide(pic_only.slide_layouts[6]).shapes.add_picture(png, Inches(1), Inches(1))
po = os.path.join(T, "pics.pptx"); pic_only.save(po)
t2, n2 = d.read_any(po, max_chars=None)
check("pictures-only deck reads as empty", t2 == "" and "1 picture" in n2, (t2, n2))

# ── a workbook
import openpyxl  # noqa: E402
wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Budget"
ws.append(["Item", "Cost"]); ws.append(["Gravel", 120]); ws.append([None, None])
wb.create_sheet("Empty")
book = os.path.join(T, "b.xlsx"); wb.save(book)
t3, n3 = d.read_any(book, max_chars=None)
check("workbook: sheet and rows", "--- Sheet: Budget ---" in t3 and "Gravel | 120" in t3, t3)
check("workbook: note", n3 == "2 sheet(s), 2 row(s)", n3)

# ── detection: MIME, then name, then the zip's folders
raw = open(deck, "rb").read()
X = "application/vnd.openxmlformats-officedocument."
check("kind by MIME", d.office_kind(X + "presentationml.presentation") == ".pptx")
check("kind by MIME with params", d.office_kind(X + "spreadsheetml.sheet; charset=binary") == ".xlsx")
check("kind by name", d.office_kind("application/octet-stream", "Notes.DOCX") == ".docx")
check("kind: legacy ppt by name", d.office_kind("", "old.ppt") == ".ppt")
check("kind by zip folders", d.office_kind("application/octet-stream", "", raw) == ".pptx")
check("kind by zip: workbook", d.office_kind("", None, open(book, "rb").read()) == ".xlsx")
z = io.BytesIO(); zipfile.ZipFile(z, "w").writestr("readme.txt", "hi")
check("plain zip is not Office", d.office_kind("application/zip", "a.zip", z.getvalue()) is None)
check("image is not Office", d.office_kind("image/jpeg", "IMG_1.jpg", b"\xff\xd8\xff") is None)
check("broken zip is not Office", d.office_kind("", "", b"PK\x03\x04garbage") is None)

# ── a hostile sender name stays a plain name in one folder
n = d.upload_name("../../etc/pa$$wd;rm -rf .pptx", ".pptx", "upload")
check("upload_name: no path, no shell characters", "/" not in n and "$" not in n and ";" not in n
      and n.endswith(".pptx") and n[8] == "_", n)
check("upload_name: fallback when empty", d.upload_name("", ".docx", "1234_abcd").endswith("_1234_abcd.docx"))
check("upload_name: keeps a dated name", d.upload_name("20261201_deck.pptx", ".pptx", "x") == "20261201_deck.pptx")

# ── LibreOffice (1 Dec 2026): old and non-Microsoft formats, slide pictures
if not shutil.which("soffice"):
    print("  SKIP  LibreOffice cases: soffice not installed")
else:
    old = d.soffice_convert(deck, "ppt", os.path.join(T, "old"))
    raw_old = open(old, "rb").read()
    check("old .ppt known by its bytes alone", d.office_kind("application/octet-stream", "", raw_old) == ".ppt")
    t4, n4 = d.read_any(old, max_chars=None)
    check("old .ppt read through LibreOffice", "Quarterly Widget Plan" in t4 and "Speaker notes: Mention the zebra"
          in t4 and n4.endswith("converted from .ppt"), (t4[:300], n4))
    odp = d.soffice_convert(deck, "odp", os.path.join(T, "odf"))
    check("OpenDocument deck known by its zip", d.office_kind("", "", open(odp, "rb").read()) == ".odp")
    check("a licence .key file is not a Keynote deck", d.office_kind("", "license.key", b"ABCD-1234") is None)

    # a picture slide after a hidden slide, and a slide whose only picture is a logo
    big = os.path.join(T, "big.png")
    from PIL import Image
    Image.new("RGB", (400, 300), (200, 30, 30)).save(big)
    pv = pptx.Presentation()
    a = pv.slides.add_slide(pv.slide_layouts[5]); a.shapes.title.text = "Agenda"
    h = pv.slides.add_slide(pv.slide_layouts[5]); h.shapes.title.text = "Hidden backup"
    h._element.set("show", "0")
    c = pv.slides.add_slide(pv.slide_layouts[5]); c.shapes.title.text = "The yield curve"
    c.shapes.add_picture(big, Inches(1), Inches(2), Inches(6), Inches(4))
    lg = pv.slides.add_slide(pv.slide_layouts[5]); lg.shapes.title.text = "Thanks"
    lg.shapes.add_picture(png, Inches(9), Inches(7), Inches(0.4), Inches(0.3))
    vdeck = os.path.join(T, "visual.pptx"); pv.save(vdeck)
    seen = []

    jpeg = []

    def stub(items):                     # images are temp files: look while they exist
        seen.extend(items)
        jpeg.extend(open(it["image"], "rb").read(3) == b"\xff\xd8\xff" for it in items)
        return {it["n"]: f"STUB-{it['n']}" for it in items}
    t5, n5 = d.read_office(vdeck, describe=stub)
    check("only the content picture is sent to vision (not the logo)", [it["n"] for it in seen] == [3],
          [it["n"] for it in seen])
    check("the slide image is a rendered JPEG", jpeg == [True], jpeg)
    check("the description lands on slide 3, after a hidden slide",
          "--- Slide 3: The yield curve ---\n[Slide 3 visuals: STUB-3]" in t5, t5)
    check("note says the pictures were described", "described" in n5, n5)
    seen.clear()
    t6, _ = d.read_any(vdeck, max_chars=None)
    check("read_document later gets the pictures from the cache, no new call", "STUB-3" in t6 and not seen, t6)

    pv2 = pptx.Presentation()
    p2 = pv2.slides.add_slide(pv2.slide_layouts[6])
    p2.shapes.add_picture(big, Inches(0), Inches(0), Inches(10), Inches(7.5))
    pdeck = os.path.join(T, "scans.pptx"); pv2.save(pdeck)
    t7, n7 = d.read_office(pdeck, describe=stub)
    check("a pictures-only deck now has something to read", "STUB-1" in t7, (t7, n7))

    def boom(items):
        raise RuntimeError("vision down")
    fdeck = os.path.join(T, "fail.pptx"); pv.slides[0].shapes.title.text = "Agenda v2"; pv.save(fdeck)
    t8, n8 = d.read_office(fdeck, describe=boom)
    check("a failed vision call still returns the text", "Agenda v2" in t8 and "could not be read" in n8,
          (t8[:200], n8))
    check("... and is not cached as complete", d._cache_get(fdeck) is None)

print()
if FAILS:
    print(f"{len(FAILS)} FAILED"); [print(" -", f) for f in FAILS]; sys.exit(1)
print("all passed")
