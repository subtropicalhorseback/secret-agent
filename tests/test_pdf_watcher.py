"""The PDF watcher (4 Dec 2026): scanned pages are read by the model (documents.read_any, the
same reader as read_document and Signal uploads); text PDFs by Docling without OCR; a read that
finds nothing or fails is recorded so a restart doesn't repeat it; files moved into place
(Syncthing's temp-file rename) are ingested; one bad file never stops the service.

Standalone, no pytest, no network: the model, Docling and the embedder are stubbed, and the vault
and office cache are temp files. Every PDF is generated here with invented content.
"""
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
T = tempfile.mkdtemp(prefix="pdf_watcher_")
os.environ["CHIP_VAULT_DB"] = os.path.join(T, "vault.db")
os.environ["CHIP_OFFICE_CACHE"] = os.path.join(T, "cache")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "skills"))
import pdf_watcher as W  # noqa: E402
from skills import llm  # noqa: E402
from watchdog.events import FileMovedEvent  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


WATCH = os.path.join(T, "syncthing")
W.WATCH_DIR = WATCH
os.makedirs(os.path.join(WATCH, "testdocs"))
W.time.sleep = lambda s: None                     # the handler's settle wait
W.get_embedding = lambda text: "[0.1, 0.2]"

CALLS, CONVERTS = [], []
MODEL = {"fail": False}


def fake_json(messages, schema, model=None, effort=None, max_tokens=None, **kw):
    pages = [int(b["text"].split()[1].rstrip(":")) for b in messages[0]["content"]
             if b["type"] == "text" and b["text"].startswith("Page ")]
    CALLS.append(pages)
    if MODEL["fail"]:
        raise RuntimeError("model down")
    return {"pages": [{"page": n, "text": f"EXAMPLE SCANNED RECEIPT page {n} TOTAL 42.00"} for n in pages]}


llm.claude_json = fake_json


class FakeDoc:
    def __init__(self, text):
        self.text = text

    def export_to_markdown(self):
        return self.text + "\n\n<!-- image -->\n"


class FakeConverter:
    def convert(self, path):
        import pdfplumber
        CONVERTS.append(path)
        with pdfplumber.open(path) as pdf:
            text = "\n".join(p.extract_text() or "" for p in pdf.pages)
        return type("R", (), {"document": FakeDoc(text)})()


W.get_converter = lambda: FakeConverter()

# the vault as it is before this change: no read_state column
db = sqlite3.connect(W.VAULT_DB)
db.executescript("""
CREATE TABLE documents (id INTEGER PRIMARY KEY AUTOINCREMENT, filename TEXT UNIQUE, domain TEXT NOT NULL
  DEFAULT 'general', source_type TEXT DEFAULT 'pdf', ingest_date DATETIME DEFAULT CURRENT_TIMESTAMP,
  chunk_count INTEGER DEFAULT 0, notes TEXT, file_hash TEXT, ingested_at TEXT, sensitive INTEGER DEFAULT 0,
  doc_created_at TEXT);
CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, document_id INTEGER, domain TEXT, chunk_index INTEGER,
  chunk_text TEXT, embedding TEXT, sensitive INTEGER DEFAULT 0);
""")
db.commit()


def picture_png(path, words):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (800, 1000), "white")
    ImageDraw.Draw(im).text((40, 40), words, fill="black")
    im.save(path)
    return path


def make_pdf(path, pages):
    from fpdf import FPDF
    pdf = FPDF()
    for k, (kind, words) in enumerate(pages):
        pdf.add_page()
        if kind == "text":
            pdf.set_font("Helvetica", size=12)
            pdf.multi_cell(0, 8, words)
        else:
            pdf.image(picture_png(os.path.join(T, f"pic_{os.path.basename(path)}_{k}.png"), words),
                      x=10, y=10, w=180)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pdf.output(path)
    return path


# The names must be canonical, i.e. the date the watcher reads from the PDF. fpdf stamps its creation date in
# UTC, so in the evening (US time) it is already tomorrow: take the date from a probe, not from the local clock.
D = W.get_pdf_date(make_pdf(os.path.join(T, "probe", "probe.pdf"), [("text", "probe")]))


def doc(filename_like):
    return db.execute("SELECT id, filename, chunk_count, read_state FROM documents WHERE filename LIKE ?",
                      (f"%{filename_like}%",)).fetchone()


def chunks(doc_id):
    return [r[0] for r in db.execute("SELECT chunk_text FROM chunks WHERE document_id=? ORDER BY chunk_index",
                                     (doc_id,))]


# an existing, well-indexed document from before the change (same bytes as a file on disk)
old_path = make_pdf(os.path.join(WATCH, "testdocs", f"{D}_old-notes.pdf"),
                    [("text", "Old example notes, indexed long ago, with plenty of printed words.")])
db.execute("INSERT INTO documents (filename, domain, file_hash, chunk_count) VALUES (?,?,?,1)",
           (f"{D}_old-notes.pdf", "unclassified", W.file_hash(old_path)))
db.execute("INSERT INTO chunks (document_id, domain, chunk_index, chunk_text) VALUES (1,'unclassified',0,'Old notes')")
db.commit()

print("the migration adds read_state and re-reads nothing already indexed")
W.ensure_schema()
cols = [r[1] for r in db.execute("PRAGMA table_info(documents)")]
W.process_pdf(old_path)
check("read_state column added; the indexed document is skipped (no model, no Docling)",
      "read_state" in cols and not CALLS and not CONVERTS and chunks(1) == ["Old notes"], (cols, CALLS, CONVERTS))

print("a scanned PDF is read by the model")
scan = make_pdf(os.path.join(WATCH, "testdocs", "Scanned Receipt.pdf"),
                [("text", "Example cover page with a real text layer, long enough."),
                 ("picture", "EXAMPLE FEED STORE")])
W.process_pdf(scan)
d = doc("scanned-receipt")
check("one model call for the scanned page only; renamed YYYYMMDD_slug", CALLS == [[2]] and d is not None, (CALLS, d))
check("its chunks hold the model's reading and the text layer, state ok",
      d and "EXAMPLE SCANNED RECEIPT page 2" in " ".join(chunks(d[0])) and "cover page" in " ".join(chunks(d[0]))
      and d[3] == "ok", d and chunks(d[0]))

print("a text PDF goes to Docling, never the model, and the picture placeholder is dropped")
txt = make_pdf(os.path.join(WATCH, "testdocs", "Plain Letter.pdf"),
               [("text", "An example letter about fence posts and hay, printed text throughout.")])
n0 = len(CALLS)
W.process_pdf(txt)
d = doc("plain-letter")
check("no model call; Docling's text kept; '<!-- image -->' gone",
      len(CALLS) == n0 and CONVERTS and d and "fence posts" in chunks(d[0])[0]
      and "<!--" not in chunks(d[0])[0], d and chunks(d[0]))

print("a file that isn't a readable PDF: no crash, 'empty', never read again")
bad = os.path.join(WATCH, "testdocs", f"{datetime.now():%Y%m%d}_broken.pdf")   # no metadata: dated by its mtime
open(bad, "wb").write(b"<html>this is a web page saved as .pdf</html>")
W.process_pdf(bad)
d = doc("broken")
check("recorded as empty with no chunks", d and d[3] == "empty" and d[2] == 0, d)
calls = {"n": 0}
real_extract = W.extract_text
W.extract_text = lambda p: (calls.__setitem__("n", calls["n"] + 1), real_extract(p))[1]
W.process_pdf(bad)
check("the next sweep skips it (the file is still there)", os.path.exists(bad) and calls["n"] == 0, calls)
W.extract_text = real_extract

print("a failed reading is retried a day later, not on every restart")
MODEL["fail"] = True
failing = make_pdf(os.path.join(WATCH, "testdocs", f"{D}_faded.pdf"), [("picture", "FADED")])
W.process_pdf(failing)
d = doc("faded")
check("recorded as failed with the time", d and (d[3] or "").startswith("failed "), d)
MODEL["fail"] = False
n0 = len(CALLS)
W.process_pdf(failing)
check("an immediate restart doesn't read it again", os.path.exists(failing) and len(CALLS) == n0, CALLS[n0:])
old = (datetime.now() - timedelta(days=2)).isoformat(timespec="seconds")
db.execute("UPDATE documents SET read_state=? WHERE id=?", (f"failed {old}", d[0]))
db.commit()
W.process_pdf(failing)
d = doc("faded")
check("a day later it is read again, and succeeds", d[3] == "ok" and "page 1" in " ".join(chunks(d[0])), d)

print("blank chunks from an earlier read are replaced, not resumed past")
stale = make_pdf(os.path.join(WATCH, "testdocs", f"{D}_stale.pdf"), [("picture", "STALE")])
db.execute("INSERT INTO documents (filename, domain, file_hash, chunk_count) VALUES (?,?,?,0)",
           (f"{D}_stale.pdf", "unclassified", W.file_hash(stale)))
sid = db.execute("SELECT id FROM documents WHERE filename=?", (f"{D}_stale.pdf",)).fetchone()[0]
for i in range(4):
    db.execute("INSERT INTO chunks (document_id, domain, chunk_index, chunk_text) VALUES (?, 'unclassified', ?, '')",
               (sid, i))
db.commit()
W.process_pdf(stale)
got = chunks(sid)
check("the old blank chunks are gone and the reading starts at chunk 0",
      len(got) == 1 and "EXAMPLE SCANNED RECEIPT" in got[0], got)

print("a file moved into place is ingested (Syncthing's temp-file rename)")
tmp = os.path.join(WATCH, "testdocs", ".syncthing.Moved In.pdf.tmp")
make_pdf(tmp, [("text", "An example document that arrived by a rename, with enough words.")])
dest = os.path.join(WATCH, "testdocs", "Moved In.pdf")
os.rename(tmp, dest)
W.PDFHandler().on_moved(FileMovedEvent(tmp, dest))
check("on_moved ingests it", doc("moved-in") is not None, doc("moved-in"))

print("a Signal upload moved in from .part after its hash was recorded is not read twice")
up = make_pdf(os.path.join(WATCH, "testdocs", f"{D}_upload.pdf.part"),
              [("picture", "UPLOADED SCAN")])
db.execute("INSERT INTO documents (filename, domain, source_type, file_hash, chunk_count) VALUES (?,?,?,?,1)",
           (f"{D}_upload.pdf", "unclassified", "signal", W.file_hash(up)))
uid = db.execute("SELECT id FROM documents WHERE filename=?", (f"{D}_upload.pdf",)).fetchone()[0]
db.execute("INSERT INTO chunks (document_id, domain, chunk_index, chunk_text) VALUES (?, 'unclassified', 0, "
           "'what the coordinator read')", (uid,))
db.commit()
final = up[:-len(".part")]
os.rename(up, final)
n0 = len(CALLS)
W.PDFHandler().on_moved(FileMovedEvent(up, final))
check("no second reading", len(CALLS) == n0 and chunks(uid) == ["what the coordinator read"], CALLS[n0:])

print("the watcher's own rename never starts a second read")
seen = {}
twice = make_pdf(os.path.join(WATCH, "testdocs", "Some Report.pdf"),
                 [("text", "An example report with printed words, renamed by the watcher.")])


def spy(p):
    seen["busy"] = os.path.realpath(p) in W._BUSY
    seen["path"] = p
    return real_extract(p)


W.extract_text = spy
W.process_pdf(twice)
W.extract_text = real_extract
check("while it is being read, its new name is marked busy", seen.get("busy") is True, seen)
W._BUSY.add(os.path.realpath(seen["path"]))
n_docs = db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
W.PDFHandler().on_moved(FileMovedEvent(twice, seen["path"]))
check("a move event for a file being read is dropped",
      db.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == n_docs)
W._BUSY.clear()

print("one bad file never stops the sweep")


def boom(p):
    raise MemoryError("simulated")


W.extract_text = boom
try:
    W.process_pdf(make_pdf(os.path.join(WATCH, "testdocs", f"{D}_boom.pdf"), [("text", "x" * 40)]))
    ok = True
except BaseException as e:
    ok = False
W.extract_text = real_extract
check("process_pdf caught the error", ok)

print("two different files with the same name each get their own vault row")
a = make_pdf(os.path.join(WATCH, "testdocs", f"{D}_same-name.pdf"), [("text", "First example file, printed.")])
W.process_pdf(a)
os.makedirs(os.path.join(WATCH, "otherdocs"), exist_ok=True)
b = make_pdf(os.path.join(WATCH, "otherdocs", f"{D}_same-name.pdf"), [("text", "Second example file, different.")])
W.process_pdf(b)
rows = db.execute("SELECT id, filename FROM documents WHERE filename LIKE '%same-name%'").fetchall()
texts = [" ".join(chunks(r[0])) for r in rows]
check("two rows, each with its own text",
      len(rows) == 2 and any("First" in t and "Second" not in t for t in texts)
      and any("Second" in t and "First" not in t for t in texts), (rows, texts))

print("receipts/ is still ignored")
if W.FOLDER_MAP.get("receipts", "absent") is None:
    r = make_pdf(os.path.join(WATCH, "receipts", "2026", "12 December", "Receipt Copy.pdf"),
                 [("picture", "RECEIPT")])
    n0 = len(CALLS)
    W.process_pdf(r)
    check("not renamed, not read, not indexed", os.path.exists(r) and len(CALLS) == n0 and not doc("receipt-copy"))
else:
    print("  SKIP  no receipts entry in FOLDER_MAP on this machine")

if FAILS:
    print("\nFAILED:")
    for f in FAILS:
        print("  " + f)
    sys.exit(1)
print("\nall checks passed")
