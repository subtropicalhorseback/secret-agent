"""
pdf_watcher.py — Chip PDF Ingestion Pipeline
=====================================================
- A page with no text layer (a scan) is read by the model from its picture
  (documents.read_any: cached by content, the same reader as read_document and
  Signal uploads; 4 Dec 2026, replacing Docling's RapidOCR, which returned
  "<!-- image -->" for most scans)
- A PDF with a text layer on every page: Docling (layout and tables, no OCR),
  pdfplumber as the fallback
- nomic-embed-text via Ollama for embeddings
- FOLDER_MAP for automatic domain/sensitive tagging
- Hash-based dedup, resume capability; documents.read_state records a read that
  found nothing ('empty', never retried) or failed ('failed <iso>', retried a day later)
- New files: created, or moved into place (Syncthing writes a temp file and renames it)
"""

import os, re, time, json, sqlite3, hashlib, requests, threading
from datetime import datetime
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

import os as _os, sys as _sys
_cc = _os.path.dirname(_os.path.abspath(__file__))
while _cc != "/" and not _os.path.exists(_os.path.join(_cc, "chip_config.py")):
    _cc = _os.path.dirname(_cc)
if _cc not in _sys.path:
    _sys.path.insert(0, _cc)
from chip_config import WORKSPACE
WATCH_DIR   = f"{WORKSPACE}/syncthing"
VAULT_DB    = os.environ.get("CHIP_VAULT_DB") or f"{WORKSPACE}/data/memory/chip_vault.db"
OLLAMA_URL  = "http://localhost:11434"
CHUNK_WORDS = 300
RETRY_AFTER = 24 * 3600      # a failed read (the model down) is tried again a day later
JUNK = re.compile(r"<!--\s*image\s*-->")   # Docling's placeholder for a picture: never text

import chip_config
FOLDER_MAP = chip_config.FOLDER_MAP   # config/domains.py

_converter = None

def get_converter():
    """Docling without OCR, for PDFs whose every page has a text layer (layout and tables)."""
    global _converter
    from docling.document_converter import DocumentConverter, PdfFormatOption
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    if _converter is None:
        opts = PdfPipelineOptions()
        opts.do_ocr = False
        opts.do_table_structure = True
        _converter = DocumentConverter(format_options={"pdf": PdfFormatOption(pipeline_options=opts)})
    return _converter

def ensure_schema():
    conn = sqlite3.connect(VAULT_DB)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(documents)").fetchall()]
    if "file_hash" not in cols:
        conn.execute("ALTER TABLE documents ADD COLUMN file_hash TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_doc_hash ON documents(file_hash)")
        conn.commit()
    if "sensitive" not in cols:
        conn.execute("ALTER TABLE documents ADD COLUMN sensitive INTEGER DEFAULT 0")
        conn.commit()
    if "read_state" not in cols:
        # NULL for every existing document: the skip rule doesn't need it for them
        # (a document with its chunks is skipped as before), so nothing is re-read.
        conn.execute("ALTER TABLE documents ADD COLUMN read_state TEXT")
        conn.commit()
    conn.close()

def file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(8192), b""):
            h.update(block)
    return h.hexdigest()[:16]

def get_pdf_date(file_path):
    """Extract creation date from PDF metadata. Falls back to mtime, then today."""
    import re as _re
    try:
        import pdfplumber
        with pdfplumber.open(file_path) as pdf:
            meta = pdf.metadata or {}
            for key in ["CreationDate", "ModDate"]:
                mval = meta.get(key, "")
                if mval:
                    m = _re.search(r'D:(\d{8})', str(mval))
                    if m:
                        return m.group(1)
    except Exception:
        pass
    try:
        return datetime.fromtimestamp(os.path.getmtime(file_path)).strftime("%Y%m%d")
    except Exception:
        pass
    return datetime.now().strftime("%Y%m%d")

def make_slug(filename):
    """Convert filename to YYYYMMDD_slug.pdf format."""
    import re as _re
    from pathlib import Path as _Path
    name = _Path(filename).stem
    name = _re.sub(r'^\d{8}_', '', name)
    name = _re.sub(r'[\s_]+', '-', name.lower())
    name = _re.sub(r'[^a-z0-9\-]', '', name)
    name = _re.sub(r'-+', '-', name).strip('-')
    return name[:50]

def canonical_filename(file_path):
    """Return YYYYMMDD_slug.pdf canonical name for a PDF."""
    date_str = get_pdf_date(file_path)
    slug     = make_slug(os.path.basename(file_path))
    return f"{date_str}_{slug}.pdf"

def get_domain_and_sensitive(file_path):
    parts = os.path.relpath(file_path, WATCH_DIR).split(os.sep)
    if len(parts) > 1:
        folder = parts[0].lower()
        mapping = FOLDER_MAP.get(folder)
        if folder in FOLDER_MAP and mapping is None:
            return None, None
        if mapping:
            return mapping
    return "unclassified", 0

def chunk_text(text, chunk_size=CHUNK_WORDS):
    words = text.split()
    for i in range(0, len(words), chunk_size):
        yield " ".join(words[i:i + chunk_size])

def get_embedding(text):
    try:
        resp = requests.post(
            f"{OLLAMA_URL}/api/embeddings",
            json={"model": "nomic-embed-text", "prompt": text[:2000]},
            timeout=30,
        )
        emb = resp.json().get("embedding", [])
        return json.dumps(emb) if emb else None
    except Exception as e:
        print(f"⚠️ Embedding error: {e}")
        return None

def real_text(text):
    return JUNK.sub("", text or "").strip()


def scanned_pages(file_path):
    """(pages, scanned): pages read (max 200) and how many have no text layer."""
    import pdfplumber
    from skills import documents
    with pdfplumber.open(file_path) as pdf:
        texts = [(p.extract_text() or "") for p in pdf.pages[:200]]
    return len(texts), sum(len(t.strip()) < documents.SCAN_MIN_CHARS for t in texts)


def extract_text(file_path):
    """(text, state). state: 'ok'; 'empty' = nothing to read (encrypted, not really a PDF,
    blank pages), never retried; 'failed' = the reading failed, tried again later."""
    from skills import documents
    try:
        _, scans = scanned_pages(file_path)
    except Exception as e:
        print(f"  ⚠️ not a readable PDF ({type(e).__name__}: {e})")
        return "", "empty"
    if scans:
        try:
            text, note = documents.read_any(file_path, None)
        except Exception as e:
            print(f"  ⚠️ scan reading failed: {type(e).__name__}: {e}")
            return "", "failed"
        print(f"  🔎 {note}")
        text = real_text(text)
        if text:
            return text, "ok"
        return "", ("failed" if "not read:" in note else "empty")
    try:
        result = get_converter().convert(file_path)
        text = real_text(result.document.export_to_markdown())
        if text:
            return text, "ok"
    except Exception as e:
        print(f"  ⚠️ Docling failed: {e}")
    try:
        import pdfplumber
        with pdfplumber.open(file_path) as pdf:
            text = "\n".join(t for t in ((p.extract_text() or "") for p in pdf.pages) if t)
        text = real_text(text)
        return (text, "ok") if text else ("", "empty")
    except Exception as e:
        print(f"  ⚠️ pdfplumber fallback failed: {e}")
    return "", "empty"


def _blank_chunks(cursor, doc_id):
    """True when a document's stored chunks hold no text (blank or Docling's picture placeholder)."""
    rows = cursor.execute("SELECT chunk_text FROM chunks WHERE document_id=?", (doc_id,)).fetchall()
    return bool(rows) and not any(real_text(r[0]) for r in rows)


def skip_reason(cursor, fhash, now=None):
    """Why a file with this hash needs no read, or None when it should be read."""
    row = cursor.execute("SELECT id, chunk_count, read_state FROM documents WHERE file_hash=?",
                         (fhash,)).fetchone()
    if not row:
        return None
    doc_id, expected, state = row
    state = state or ""
    if state == "empty":
        return "nothing to read (checked before)"
    if state.startswith("failed "):
        try:
            since = (now or datetime.now()) - datetime.fromisoformat(state.split(" ", 1)[1])
            if since.total_seconds() < RETRY_AFTER:
                return "the last read failed; trying again a day later"
        except ValueError:
            pass
    actual = cursor.execute("SELECT COUNT(*) FROM chunks WHERE document_id=?", (doc_id,)).fetchone()[0]
    if actual >= expected > 0:
        return "already ingested"
    return None


_BUSY = set()
_BUSY_LOCK = threading.Lock()


def process_pdf(file_path):
    """Ingest one PDF. Never raises: one bad file must not stop the sweep or the service."""
    keys = {os.path.realpath(file_path)}
    with _BUSY_LOCK:
        if keys & _BUSY:
            print(f"⏭️  {os.path.basename(file_path)} is being read already")
            return
        _BUSY.update(keys)
    try:
        _process(file_path, keys)
    except Exception as e:
        print(f"⚠️ {os.path.basename(file_path)}: {type(e).__name__}: {e}")
    finally:
        with _BUSY_LOCK:
            _BUSY.difference_update(keys)


def _process(file_path, keys):
    # An ignored folder (FOLDER_MAP value None: backups, receipts...) is left
    # exactly as it is — checked BEFORE the rename (3 Dec 2026: the rename ran
    # first, so files in ignored folders were renamed even though never ingested).
    if get_domain_and_sensitive(file_path)[0] is None:
        print(f"⏭️  Skipping {os.path.basename(file_path)} (ignored folder)")
        return
    if not os.path.exists(file_path):
        return
    # Rename to canonical YYYYMMDD_slug.pdf on ingest
    canonical = canonical_filename(file_path)
    if canonical != os.path.basename(file_path):
        new_path = os.path.join(os.path.dirname(file_path), canonical)
        if not os.path.exists(new_path):
            with _BUSY_LOCK:                 # our own rename arrives as a move event
                keys.add(os.path.realpath(new_path))
                _BUSY.add(os.path.realpath(new_path))
            os.rename(file_path, new_path)
            file_path = new_path
    filename = os.path.basename(file_path)
    domain, sensitive = get_domain_and_sensitive(file_path)
    if domain is None:
        print(f"⏭️  Skipping {filename} (ignored folder)")
        return

    fhash = file_hash(file_path)
    ts    = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn  = sqlite3.connect(VAULT_DB, timeout=30)
    cursor = conn.cursor()
    try:
        why = skip_reason(cursor, fhash)
        if why:
            if why != "already ingested":
                print(f"⏭️  {filename}: {why}")
            return
        existing = cursor.execute("SELECT id, chunk_count, domain, IFNULL(sensitive, 0) FROM documents WHERE file_hash=?",
                                  (fhash,)).fetchone()
        if existing:
            # The row's own domain and flag win over the folder's: the nightly pass may have classified it since.
            doc_id, expected, _dom, _sens = existing
            domain    = _dom or domain
            sensitive = max(int(sensitive or 0), int(_sens or 0))
            actual = cursor.execute("SELECT COUNT(*) FROM chunks WHERE document_id=?", (doc_id,)).fetchone()[0]
            if actual and expected and not _blank_chunks(cursor, doc_id):
                print(f"🔄 {filename} resuming ({actual}/{expected})...")
                resume_from = actual
            else:                            # nothing usable stored: start clean
                print(f"🔄 {filename} reading again")
                cursor.execute("DELETE FROM chunks WHERE document_id=?", (doc_id,))
                conn.commit()
                resume_from = 0
            text, state = extract_text(file_path)
        else:
            print(f"\n[{ts}] 📄 {filename} → {domain}{' 🔒' if sensitive else ''}")
            text, state = extract_text(file_path)
            vault_name = filename
            if cursor.execute("SELECT 1 FROM documents WHERE filename=?", (filename,)).fetchone():
                # Another document (different content) already has this name, e.g. the same
                # name in another folder. Before 4 Dec this file's chunks were added to that
                # document; it gets its own row under a name with its hash instead.
                stem, ext = os.path.splitext(filename)
                vault_name = f"{stem}-{fhash[:8]}{ext}"
            cursor.execute(
                "INSERT OR IGNORE INTO documents "
                "(filename, domain, source_type, file_hash, chunk_count, sensitive, ingested_at) "
                "VALUES (?, ?, 'pdf', ?, 0, ?, ?)",
                (vault_name, domain, fhash, sensitive, ts)
            )
            row = cursor.execute("SELECT id FROM documents WHERE file_hash=? AND filename=?",
                                 (fhash, vault_name)).fetchone()
            doc_id = row[0] if row else None
            resume_from = 0
            conn.commit()

        if not doc_id:
            return
        if state != "ok":
            mark = "empty" if state == "empty" else f"failed {datetime.now().isoformat(timespec='seconds')}"
            cursor.execute("UPDATE documents SET read_state=?, chunk_count=0 WHERE id=?", (mark, doc_id))
            conn.commit()
            print(f"{'∅' if state == 'empty' else '⚠️'}  {filename}: "
                  f"{'nothing to read' if state == 'empty' else 'reading failed; trying again in a day'}")
            return

        from skills import vault_flags
        from skills.secrets_mask import mask_text
        chunks = [mask_text(c) for c in chunk_text(text)]   # no key-shaped string indexed (29 Dec 2026)
        # The folder's flag or the text's own (skills/vault_flags.py), for the whole document
        sensitive = vault_flags.flag_for(domain, chunks, "pdf", known=sensitive)
        if sensitive:
            cursor.execute("UPDATE documents SET sensitive=1 WHERE id=?", (doc_id,))
            cursor.execute("UPDATE chunks SET sensitive=1 WHERE document_id=?", (doc_id,))
        embed_count = 0
        for i, chunk in enumerate(chunks):
            if i < resume_from:
                continue
            embedding = get_embedding(chunk)
            cursor.execute(
                "INSERT INTO chunks "
                "(document_id, domain, chunk_index, chunk_text, embedding, sensitive) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (doc_id, domain, i, chunk, embedding, sensitive)
            )
            if embedding:
                embed_count += 1
            if (i + 1) % 5 == 0:
                conn.commit()

        cursor.execute("UPDATE documents SET chunk_count=?, read_state='ok' WHERE id=?", (len(chunks), doc_id))
        conn.commit()
        print(f"✅ {filename}: {len(chunks)} chunks, {embed_count} embedded, domain={domain}")
    finally:
        conn.close()


class PDFHandler(FileSystemEventHandler):
    def on_created(self, event):
        if not event.is_directory and event.src_path.lower().endswith(".pdf"):
            time.sleep(3)
            process_pdf(event.src_path)

    def on_moved(self, event):
        # Syncthing writes a temp file and renames it into place, so a new file
        # usually arrives as a move (before 4 Dec only a restart's sweep found it).
        # A Signal upload is moved in from ".part" after the coordinator recorded
        # its hash, so the hash check skips it.
        if not event.is_directory and str(event.dest_path).lower().endswith(".pdf"):
            time.sleep(3)
            process_pdf(event.dest_path)

if __name__ == "__main__":
    # Owner-only files (29 Dec 2026): logs, worklog, weblog, documents made here are 0600 (system_check "Private files").
    os.umask(0o077)
    ensure_schema()
    print(f"👀 PDF Watchdog online — {WATCH_DIR}")
    print(f"   Extractor: scanned pages read by the model; text PDFs by Docling (no OCR)")
    print(f"   Embeddings: nomic-embed-text via Ollama")
    get_converter()
    print("✅ Docling ready")
    print("\n🔍 Sweeping for existing PDFs...")
    for root, _, files in os.walk(WATCH_DIR):
        for file in sorted(files):
            if file.lower().endswith(".pdf"):
                process_pdf(os.path.join(root, file))
    print("\n👁️  Entering watch mode...")
    observer = Observer()
    observer.schedule(PDFHandler(), path=WATCH_DIR, recursive=True)
    observer.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        observer.stop()
    observer.join()
