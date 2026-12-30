"""
skills/grounded/persist.py — product files, the vault, readings (5.6)
=====================================================================
The day/lesson markdown is written to the product folder and ingested into
the vault under the product's domain (briefs, chile). Readings (instrument
numbers) live in the `readings` table — permanent, since gateway prunes
observations after a year — and are mirrored to gateway.record_observation so
web_history keeps working.
"""
import os

from skills.grounded import store


def write_file(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)
    return path


def _drop_vault_copy(filename, db=None):
    """A product file re-rendered under the same name (a same-day redo)
    replaces its earlier vault copy; the vault's delete trigger keeps the
    full-text index in step."""
    import sqlite3
    from skills import vault_ingest
    conn = sqlite3.connect(db or vault_ingest.VAULT_DB)
    try:
        ids = [r[0] for r in conn.execute("SELECT id FROM documents WHERE filename=? AND source_type='produced_doc'",
                                          (filename,))]
        for i in ids:
            conn.execute("DELETE FROM chunks WHERE document_id=?", (i,))
            conn.execute("DELETE FROM documents WHERE id=?", (i,))
        conn.commit()
        return len(ids)
    finally:
        conn.close()


def ingest(path, title, text, domain, ingest_fn=None):
    from skills import documents
    if ingest_fn is None:
        _drop_vault_copy(os.path.basename(path))
    return (ingest_fn or documents.ingest_produced)(path, title, text, domain=domain)


def reading(conn, series, as_of, value=None, value_text=None, unit="", source_id="", source_url="",
            run_id=None, mirror=True):
    """One instrument reading (I7: API → here → template, never a model)."""
    conn.execute("INSERT OR REPLACE INTO readings VALUES (?,?,?,?,?,?,?,?,?)",
                 (series, str(as_of), value, value_text, unit, source_id, source_url, store.now(), run_id))
    conn.commit()
    if mirror:
        try:
            from skills import gateway
            gateway.record_observation(series, value if value is not None else value_text, unit=unit,
                                       kind="reading", source_url=source_url or "", owner="pipeline",
                                       request_id=run_id)
        except Exception:
            pass


def latest(conn, series):
    return conn.execute("SELECT * FROM readings WHERE series=? ORDER BY as_of DESC LIMIT 1", (series,)).fetchone()
