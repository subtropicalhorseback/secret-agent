#!/usr/bin/env python3
"""Re-read the vault PDFs that were indexed with no real text, using the watcher's reader.

Usage:
  venv/bin/python3 scripts/vault_rescan.py --dry-run      list them, and what the watcher's first sweep will read
  venv/bin/python3 scripts/vault_rescan.py --run          re-read them (backs up chip_vault.db first)
  add --include-blanked to also re-read documents whose chunks were blanked to empty text (that may have
  been deliberate, so they are only listed unless asked)

A document qualifies when it has no chunks (chunk_count 0), or every chunk is Docling's picture
placeholder ("<!-- image -->"). Scanned pages are read by the model (pdf_watcher.extract_text ->
documents.read_any), at roughly PER_PAGE dollars a page.
"""
import argparse
import os
import sqlite3
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "skills"))
import pdf_watcher as W  # noqa: E402

PER_PAGE = 0.04          # a rough cost of one page read by Opus (picture in, transcription out)


def find_files(watch_dir):
    """basename -> [paths] for every PDF under the watched tree, ignored folders left out."""
    out = {}
    for root, _, files in os.walk(watch_dir):
        for fn in files:
            if fn.lower().endswith(".pdf"):
                p = os.path.join(root, fn)
                if W.get_domain_and_sensitive(p)[0] is None:
                    continue
                out.setdefault(fn, []).append(p)
    return out


def candidates(conn, files):
    """[(doc row dict, kind, path or None)] for documents with no real text."""
    out = []
    for doc_id, fn, chash, count, domain, sens, state in conn.execute(
            "SELECT id, filename, file_hash, chunk_count, domain, sensitive, read_state FROM documents "
            "WHERE source_type='pdf' OR filename LIKE '%.pdf'"):
        if state == "empty":
            continue
        texts = [r[0] or "" for r in conn.execute("SELECT chunk_text FROM chunks WHERE document_id=?", (doc_id,))]
        if any(W.real_text(t) for t in texts):
            continue
        if not texts or not count:
            kind = "no chunks"
        elif all(not t.strip() for t in texts):
            kind = "blanked"
        else:
            kind = "picture placeholder only"
        paths = files.get(fn, [])
        path = next((p for p in paths if chash and W.file_hash(p) == chash), paths[0] if len(paths) == 1 else None)
        out.append((dict(id=doc_id, filename=fn, domain=domain, sensitive=sens or 0, hash=chash), kind, path))
    return out


def first_sweep(conn, files):
    """What the watcher's next sweep would read: [(path, scanned pages)]."""
    cur = conn.cursor()
    out = []
    for paths in files.values():
        for p in paths:
            try:
                if W.skip_reason(cur, W.file_hash(p)):
                    continue
                out.append((p, W.scanned_pages(p)[1]))
            except Exception:
                out.append((p, 0))
    return out


def reread(conn, doc, path):
    text, state = W.extract_text(path)
    cur = conn.cursor()
    cur.execute("DELETE FROM chunks WHERE document_id=?", (doc["id"],))
    if state != "ok":
        mark = "empty" if state == "empty" else f"failed {datetime.now().isoformat(timespec='seconds')}"
        cur.execute("UPDATE documents SET chunk_count=0, read_state=? WHERE id=?", (mark, doc["id"]))
        conn.commit()
        return 0, state
    chunks = list(W.chunk_text(text))
    from skills import vault_flags
    sens = vault_flags.flag_for(doc["domain"], chunks, "pdf", known=doc["sensitive"])
    for i, ch in enumerate(chunks):
        cur.execute("INSERT INTO chunks (document_id, domain, chunk_index, chunk_text, embedding, sensitive) "
                    "VALUES (?,?,?,?,?,?)", (doc["id"], doc["domain"], i, ch, W.get_embedding(ch), sens))
    cur.execute("UPDATE documents SET chunk_count=?, read_state='ok', sensitive=? WHERE id=?",
                (len(chunks), sens, doc["id"]))
    conn.commit()
    return len(chunks), "ok"


def main():
    ap = argparse.ArgumentParser(description="Re-read vault PDFs indexed with no real text.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--run", action="store_true")
    ap.add_argument("--include-blanked", action="store_true")
    a = ap.parse_args()
    if a.dry_run:                    # read-only: work on a copy, so even the new column isn't added
        import tempfile
        tmp = os.path.join(tempfile.mkdtemp(prefix="vault_rescan_"), "chip_vault.db")
        with sqlite3.connect(W.VAULT_DB) as src, sqlite3.connect(tmp) as dst:
            src.backup(dst)
        W.VAULT_DB = tmp
    W.ensure_schema()
    files = find_files(W.WATCH_DIR)
    conn = sqlite3.connect(W.VAULT_DB, timeout=30)
    cands = candidates(conn, files)
    todo, pages = [], 0
    print("Vault PDFs with no real text:")
    for doc, kind, path in cands:
        take = path and (kind != "blanked" or a.include_blanked)
        scans = 0
        if path:
            try:
                scans = W.scanned_pages(path)[1]
            except Exception as e:
                kind += f"; not a readable PDF ({type(e).__name__})"
        if take:
            todo.append((doc, path))
            pages += scans
        print(f"  {'READ' if take else 'list'}  #{doc['id']} {doc['filename']} [{kind}] "
              f"{'file: ' + os.path.relpath(path, W.WATCH_DIR) if path else 'file not found on disk'}"
              f"{f'; {scans} scanned page(s)' if scans else ''}")
    print(f"To read: {len(todo)} document(s), {pages} scanned page(s), about ${pages * PER_PAGE:.2f}")
    sweep = [s for s in first_sweep(conn, files) if s[0] not in {p for _, p in todo}]
    print(f"The watcher's first sweep after its restart will read {len(sweep)} document(s) / "
          f"{sum(n for _, n in sweep)} scanned page(s)" + (":" if sweep else "."))
    for p, n in sweep:
        print(f"  {os.path.relpath(p, W.WATCH_DIR)}{f' ({n} scanned)' if n else ''}")
    if a.dry_run:
        os.remove(W.VAULT_DB)
        return
    bak = W.VAULT_DB + ".bak_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    with sqlite3.connect(bak) as dst:
        conn.backup(dst)
    print("backup", bak)
    for doc, path in todo:
        n, state = reread(conn, doc, path)
        print(f"  #{doc['id']} {doc['filename']}: {state}, {n} chunk(s)")


if __name__ == "__main__":
    main()
