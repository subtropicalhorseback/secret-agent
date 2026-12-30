"""
skills/grounded/retention.py — what is kept, and the 5 GB cap (spec section 9)
=============================================================================
Nightly through memory_maint. Raw HTML 14 days; brief composer replies 30 days; extracted text 90 days (Chile
reference documents until 30 days after the course ends); claim embeddings 90
days (the admin's amendment: kept until threading is live, so v1.1 has a
backtest window; brief story centroids are kept); run_steps detail 90 days
(hashes kept); outbox receipts 7 days. Claims, entities, drafts, sentences,
deliveries, readings, PDFs, day and lesson files and chile_* tables are kept
forever and never pruned automatically. Over the cap: prune raw early, then
text, down to 90% of the cap, and send an urgent note with sizes.
"""
import glob
import os
import time
from datetime import date, datetime, timedelta

from skills.grounded import store

KEEP = {"raw_days": 14, "compose_days": 30, "text_days": 90, "embedding_days": 90, "steps_days": 90, "receipts_days": 7}


def _protected_text_paths(conn):
    """Chile reference texts are kept until 30 days after the course end."""
    try:
        import chip_config
        end = (chip_config.load_yaml_config("chile/syllabus") or {}).get("course", {}).get("end")
        until = date.fromisoformat(str(end)) + timedelta(days=30) if end else None
    except Exception:
        until = None
    if until is None or date.today() > until:
        return set()
    return {r["text_path"] for r in conn.execute(
        "SELECT text_path FROM documents WHERE product='chile' AND text_source='reference' AND text_path IS NOT NULL")}


def _prune_files(kind, older_than_s, protect=(), oldest_first_until=None):
    removed = freed = 0
    files = sorted(glob.glob(os.path.join(store.files_dir(), kind, "*.gz")), key=os.path.getmtime)
    for p in files:
        if p in protect:
            continue
        if oldest_first_until is not None:
            if oldest_first_until():
                break
        elif time.time() - os.path.getmtime(p) < older_than_s:
            continue
        try:
            freed += os.path.getsize(p); os.remove(p); removed += 1
        except OSError:
            pass
    return removed, freed


def run(conn=None, notify=None):
    """One nightly pass. Returns a summary dict."""
    from skills import outbox
    c = conn or store.connect()
    out = {}
    day = 86400
    out["raw"] = _prune_files("raw", KEEP["raw_days"] * day)
    out["compose"] = _prune_files("compose", KEEP["compose_days"] * day)     # brief composer replies (replay)
    protect = _protected_text_paths(c)
    out["text"] = _prune_files("text", KEEP["text_days"] * day, protect)
    cut = (datetime.now() - timedelta(days=KEEP["embedding_days"])).astimezone().isoformat()
    out["embeddings"] = c.execute("DELETE FROM claim_embeddings WHERE created_at < ?", (cut,)).rowcount
    cut = (datetime.now() - timedelta(days=KEEP["steps_days"])).astimezone().isoformat()
    out["steps"] = c.execute("UPDATE run_steps SET counts_json=NULL, error=NULL WHERE started_at < ? "
                             "AND (counts_json IS NOT NULL OR error IS NOT NULL)", (cut,)).rowcount
    for table, col, key in (("fetches", "raw_path", "fetch_id"), ("documents", "text_path", "doc_id")):
        gone = [r[key] for r in c.execute(f"SELECT {key}, {col} FROM {table} WHERE {col} IS NOT NULL")
                if not os.path.exists(r[col])]
        for k in gone:
            c.execute(f"UPDATE {table} SET {col}=NULL WHERE {key}=?", (k,))
    c.commit()
    out["receipts"] = outbox.prune_receipts(KEEP["receipts_days"])
    before = store.store_bytes()
    if before > store.CAP_BYTES:
        target = 0.9 * store.CAP_BYTES
        under = lambda: store.store_bytes() <= target  # noqa: E731
        _prune_files("raw", 0, oldest_first_until=under)
        if not under():
            _prune_files("text", 0, protect, oldest_first_until=under)
        after = store.store_bytes()
        msg = (f"Grounded store was over its {store.CAP_BYTES / 1e9:.0f} GB cap: {before / 1e9:.2f} GB "
               f"→ {after / 1e9:.2f} GB after pruning raw pages{' and text' if after < before else ''}.")
        (notify or outbox.notify)("grounded_cap", msg, urgent=True, source="grounded.retention")
        out["cap"] = (before, after)
    size = store.store_bytes()
    c.execute("INSERT OR REPLACE INTO store_sizes VALUES (?,?)", (date.today().isoformat(), size))
    c.commit()
    pages = c.execute("PRAGMA page_count").fetchone()[0] or 1
    free = c.execute("PRAGMA freelist_count").fetchone()[0]
    if date.today().day == 1 and free / pages > 0.2:
        c.execute("VACUUM")
        out["vacuum"] = True
    out["bytes"] = size
    if conn is None:
        c.close()
    return out
