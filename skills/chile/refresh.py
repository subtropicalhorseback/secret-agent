"""
skills/chile/refresh.py — [dated] lessons re-checked before delivery (7.9)
=========================================================================
Span check: re-fetch every source a [dated] sentence cites. If every cited
span is still in today's text verbatim, deliver the built version unchanged.
If a span is gone, rebuild as a new version and deliver it if it passes every
validator; if it fails, deliver nothing and send the hold line. The FX line
is refreshed as a reading by code. No human step.
"""
import json

from skills.grounded import fetch as gfetch, store, verify


def spans_hold(conn, row, http_get=None, fetcher=None):
    """True if every cited span of every [dated] sentence is still present."""
    cids = set()
    for r in conn.execute("SELECT claim_ids_json FROM draft_sentences WHERE draft_id=? AND tag='dated'",
                          (row["draft_id"],)):
        cids |= set(json.loads(r[0]))
    if not cids:
        return True
    by_url = {}
    for cid in cids:
        r = conn.execute("SELECT c.cited_text, d.canonical_url FROM claims c JOIN documents d ON d.doc_id=c.doc_id "
                         "WHERE c.claim_id=?", (cid,)).fetchone()
        if r:
            by_url.setdefault(r["canonical_url"], []).append(r["cited_text"])
    for url, spans in by_url.items():
        if url.startswith("file://"):
            continue
        if http_get:
            status, content = http_get(url)
        else:
            import requests
            resp = requests.get(url, timeout=20, headers={"User-Agent": gfetch.UA})
            status, content = resp.status_code, resp.content
        if status != 200:
            return False
        text = verify._ws(gfetch.extract_article(content.decode("utf-8", "replace")
                                                 if isinstance(content, bytes) else content))
        if not all(verify._ws(s) in text for s in spans):
            return False
    return True


def refresh(conn, run, row, syl, shadow=False, http_get=None, **kw):
    """Returns the row to deliver (the same one, or a rebuilt version), or
    None when the rebuild failed (nothing is delivered)."""
    from skills.chile import build as chile_build, fx
    try:
        fx.fetch(conn, run.run_id, http_get=http_get)     # the FX reading, by code (K7)
    except Exception:
        pass
    try:
        unchanged = spans_hold(conn, row, http_get=http_get)
    except Exception:
        unchanged = False
    if unchanged:
        return row
    new = chile_build.build_lesson(row["n"], conn, run, syl=syl, shadow=shadow, http_get=http_get, **kw)
    return new if new and new["status"] == "built" else None
