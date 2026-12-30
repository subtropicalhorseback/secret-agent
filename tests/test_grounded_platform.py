"""Grounded documents — platform changes (spec 4.1–4.8; tests G4 guard, G7,
G8, G10). Standalone, no pytest, no network, no real models or signal-cli.
"""
import asyncio
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="grounded_platform_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_GOOGLE_DB": "google.db", "CHIP_DOC_DIR": "docs"}.items():
    os.environ[k] = os.path.join(T, v)
os.makedirs(os.environ["CHIP_DOC_DIR"])

import coordinator as c  # noqa: E402
import chip_config  # noqa: E402
from skills import documents, send_gate, tool_calling  # noqa: E402

ADMIN = chip_config.ADMIN_PHONE
FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


documents.DOC_DIR = os.environ["CHIP_DOC_DIR"]
documents.make_pdf = documents._make_pdf_basic
documents.ingest_produced = lambda *a, **k: True


async def g10():
    print("G10 create_document reports delivery only from signal-cli's answer")
    for result, must, must_not in ((True, "Sent ", None), (False, "REJECTED", "Sent "),
                                   (None, "UNCONFIRMED", "Sent ")):
        async def fake_send(session, path, caption, recipient=None, kind=None, _gated=False, _r=result):
            return _r
        c.send_signal_file = fake_send
        tok = send_gate.begin(ADMIN, "1", text="make a pdf", origin="signal")
        try:
            out = await tool_calling.execute_tool(
                "create_document", {"title": "Test doc", "content": "Body text.", "format": "pdf"},
                sender=ADMIN, name="x", active_voices={}, retrieve_rag_fn=None, tier="admin")
        finally:
            send_gate.end(tok)
        check(f"send → {result}: says {must!r}" + (f", never {must_not!r}" if must_not else ""),
              must in out and (must_not is None or not out.startswith(must_not)), out[:200])

asyncio.run(g10())


def g4_guard():
    print("G4 (guard) structured output never travels with citations")
    from skills import llm
    msgs = [{"role": "user", "content": [
        {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": "x"},
         "citations": {"enabled": True}}, {"type": "text", "text": "q"}]}]
    try:
        llm.claude_raw_sync(msgs, model=llm.HAIKU, output_format={"type": "object"})
        check("citations + output_format raises ValueError before any call", False, "no error")
    except ValueError as e:
        check("citations + output_format raises ValueError before any call", "citations" in str(e), e)
    check("HAIKU is configured and checked by model_check",
          "claude-haiku" in llm.HAIKU and llm.HAIKU in __import__("skills.model_check",
                                                                  fromlist=["x"]).configured_names())


def profiles():
    print("page profiles (4.2)")
    from pypdf import PdfReader
    p = documents._make_pdf_basic("P", "# H\n\nBody.", "mobile", out_path=os.path.join(T, "m.pdf"))
    w = float(PdfReader(p).pages[0].mediabox.width)
    check("mobile is 4 inches (288pt) wide", round(w) == 288, w)
    check("page_count counts pages", documents.page_count(p) == 1)
    html = documents.render_html("T", "<p>x</p>", "letter", date="D")
    check("letter keeps the historical sizes", "font-size: 10.5pt; line-height: 1.55" in html
          and "font-size: 21pt" in html and "titleblock" in html)
    check("lesson has no title block", 'class="titleblock"' not in documents.render_html("T", "", "lesson"))


async def g7_deliveries():
    print("G7 (coordinator side) queued files: allowed folders only, receipts from signal-cli")
    from skills import outbox
    pdf_dir = os.path.join(T, "brief_pdf"); os.makedirs(pdf_dir)
    os.environ["CHIP_BRIEF_PDF_DIR"] = pdf_dir
    good = os.path.join(pdf_dir, "b.pdf"); open(good, "wb").write(b"%PDF-1.4")
    bad = os.path.join(T, "elsewhere.pdf"); open(bad, "wb").write(b"%PDF-1.4")
    SENT = []
    for result, key in ((True, "k_ok"), (False, "k_no"), (None, "k_unk")):
        async def fake_send(session, path, caption, recipient=None, kind=None, _gated=False, _r=result):
            SENT.append(path); return _r
        c.send_signal_file = fake_send
        outbox.deliver_file(good, "cap", ADMIN, key)
        await c.drain_deliveries(None)
    check("sent / failed / unknown receipts follow signal-cli's answer",
          [outbox.read_receipt(k) for k in ("k_ok", "k_no", "k_unk")] == ["sent", "failed", "unknown"])
    n = len(SENT)
    outbox.deliver_file(bad, "cap", ADMIN, "k_bad")
    outbox.deliver_file(os.path.join(pdf_dir, "..", "elsewhere.pdf"), "cap", ADMIN, "k_dots")
    await c.drain_deliveries(None)
    check("a file outside the allowed folders is refused, never sent",
          len(SENT) == n and outbox.read_receipt("k_bad") == "failed"
          and outbox.read_receipt("k_dots") == "failed")
    check("no receipt exists before a delivery is handled", outbox.read_receipt("never") is None)


def g8_rag():
    print("G8 brief data never comes back from general retrieval")
    import sqlite3, json as _json
    vdb = os.path.join(T, "vault.db")
    v = sqlite3.connect(vdb)
    v.executescript("""CREATE TABLE documents (id INTEGER PRIMARY KEY, filename TEXT);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY, document_id INTEGER, domain TEXT, chunk_index INTEGER,
                             chunk_text TEXT, embedding TEXT, sensitive INTEGER DEFAULT 0);
        CREATE VIRTUAL TABLE chunks_fts USING fts5(chunk_text);""")
    rows = [(1, "brief-day.md", "briefs", "copper prices rose in the brief", [1.0, 0.0, 0.0]),
            (2, "lesson-57.pdf", "chile", "copper mining lesson text", [0.9, 0.1, 0.0]),
            (3, "notes.md", "general", "copper notes general", [0.8, 0.2, 0.0])]
    for i, fn, dom, text, emb in rows:
        v.execute("INSERT INTO documents VALUES (?,?)", (i, fn))
        v.execute("INSERT INTO chunks VALUES (?,?,?,?,?,?,0)", (i, i, dom, 0, text, _json.dumps(emb)))
        v.execute("INSERT INTO chunks_fts (rowid, chunk_text) VALUES (?,?)", (i, text))
    v.commit(); v.close()
    c.VAULT_DB = vdb
    c._EMB_CACHE.update({"sig": None, "M": None, "meta": []})

    class _R:
        def json(self):
            return {"embedding": [1.0, 0.0, 0.0]}
    real_post = c.requests.post
    c.requests.post = lambda *a, **k: _R()
    try:
        got = str(c.retrieve_rag("copper prices"))
        check("a general query never returns the brief", "brief" not in got and "copper" in got, got[:300])
        check("…a chile lesson is retrievable", "lesson" in got, got[:300])
        M, meta = c._embedding_matrix()
        check("the semantic matrix leaves the brief out", len(meta) == 2 and all(m[3] != "briefs" for m in meta))
        got = str(c.retrieve_rag("copper prices", domain="briefs"))
        check("an explicit briefs query finds it by full text", "brief" in got, got[:300])
    finally:
        c.requests.post = real_post

g4_guard()
profiles()
asyncio.run(g7_deliveries())
g8_rag()
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
