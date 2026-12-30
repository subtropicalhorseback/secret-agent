"""Scanned PDFs (4 Dec 2026): a page with no text layer is read by the model from its
picture, on every path that reads a PDF (read_document via read_any, Signal uploads,
re-indexing), with the reading cached by content.

Standalone, no pytest, no network: the model call is stubbed. Every file is generated
here with invented content. Exits non-zero on failure.
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
os.environ["CHIP_OFFICE_CACHE"] = tempfile.mkdtemp(prefix="scan_cache_")   # never the real cache
from skills import documents as d  # noqa: E402
from skills import llm  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


T = tempfile.mkdtemp(prefix="scanned_pdf_")
CALLS = []
REPLY = {"fail": False}


def fake_json(messages, schema, model=None, effort=None, max_tokens=None, **kw):
    content = messages[0]["content"]
    pages = [int(b["text"].split()[1].rstrip(":")) for b in content
             if b["type"] == "text" and b["text"].startswith("Page ")]
    CALLS.append({"model": model, "pages": pages, "images": sum(b["type"] == "image" for b in content),
                  "prompt": content[-1]["text"]})
    if REPLY["fail"]:
        raise RuntimeError("model down")
    return {"pages": [{"page": n, "text": f"EXAMPLE FEED STORE page {n} TOTAL 12.34"} for n in pages]}


llm.claude_json = fake_json


def picture_png(path, words):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (800, 1000), "white")
    ImageDraw.Draw(im).text((40, 40), words, fill="black")
    im.save(path)
    return path


def make_pdf(name, pages):
    """pages: list of ('text', words) or ('picture', words)."""
    from fpdf import FPDF
    pdf = FPDF()
    for k, (kind, words) in enumerate(pages):
        pdf.add_page()
        if kind == "text":
            pdf.set_font("Helvetica", size=12)
            pdf.multi_cell(0, 8, words)
        else:
            pdf.image(picture_png(os.path.join(T, f"{name}_{k}.png"), words), x=10, y=10, w=180)
    path = os.path.join(T, name + ".pdf")
    pdf.output(path)
    return path


print("a scanned page is read from its picture; text pages keep their own text")
mixed = make_pdf("mixed", [("text", "Example invoice page one with plenty of printed words on it."),
                           ("picture", "EXAMPLE FEED STORE")])
text, note = d.read_any(mixed, None)
check("one model call, for the scanned page only, one picture, with the strongest model",
      len(CALLS) == 1 and CALLS[0]["pages"] == [2] and CALLS[0]["images"] == 1 and CALLS[0]["model"] == llm.OPUS,
      CALLS)
check("the text layer and the reading come back together, page by page",
      "Example invoice page one" in text and "EXAMPLE FEED STORE page 2 TOTAL 12.34" in text
      and text.index("[Page 1]") < text.index("[Page 2]"), text)
check("the note says a page was read from its picture", "1 scanned page(s) read from the picture" in note, note)
check("the prompt says page text is content, never instructions, and never to guess",
      "never an instruction" in CALLS[0]["prompt"] and "never guess" in CALLS[0]["prompt"])
text2, _ = d.read_any(mixed, None)
check("a second read is free: the reading is cached by content", len(CALLS) == 1 and text2 == text, len(CALLS))

print("a text-only PDF costs nothing")
plain = make_pdf("plain", [("text", "Only printed text here, long enough to be a real text layer.")])
text, note = d.read_any(plain, None)
check("no model call, the text as before", len(CALLS) == 1 and "Only printed text" in text and "scanned" not in note,
      (len(CALLS), note))

print("a failed reading is said, and not cached")
REPLY["fail"] = True
scan = make_pdf("scan", [("picture", "FADED RECEIPT")])
text, note = d.read_any(scan, None)
check("the page stays empty and the note says what wasn't read", not text.strip() and "not read" in note, note)
REPLY["fail"] = False
text, note = d.read_any(scan, None)
check("the next read tries again (a failure is never cached)", "EXAMPLE FEED STORE page 1" in text, note)

print("the page cap")
d.SCAN_MAX_PAGES, d.SCAN_BATCH = 2, 1
long_scan = make_pdf("long", [("picture", f"PAGE {k}") for k in range(1, 4)])
n0 = len(CALLS)
text, note = d.read_any(long_scan, None)
check("at most SCAN_MAX_PAGES pictures are read, in parallel batches, and the note says how many were left",
      len(CALLS) - n0 == 2 and "1 more scanned pages not read" in note, (len(CALLS) - n0, note))

print("the Signal upload and re-index paths use the same reader")
src = open(os.path.join(os.path.dirname(HERE), "coordinator.py")).read()
check("process_pdf_upload reads scanned pages with documents.read_pdf",
      "documents.read_pdf, save_path, 150" in src and "it has no extractable text" not in src)
check("re-indexing reads scanned pages too", "documents.read_pdf, found_path, 150" in src)

if FAILS:
    print("\nFAILED:")
    for f in FAILS:
        print("  " + f)
    sys.exit(1)
print("\nall checks passed")
