"""
skills/grounded/render.py — draft first, then templates, then the PDF (5.6)
=========================================================================
Tags are computed by code from claim → document → agency (a dagger when the
agency came through an aggregator). The draft (with every sentence and the
claims it cites) is written before rendering, and the PDF's sha256 recorded,
so the PDF and the Signal note are two views of one stored draft (I4).
"""
import json
import os

from skills.grounded import store


def claim_docs(conn, claim_ids):
    out = []
    for cid in claim_ids:
        r = conn.execute("SELECT d.doc_id, d.agency, d.via, d.title, d.canonical_url, d.published_at "
                         "FROM claims c JOIN documents d ON d.doc_id=c.doc_id WHERE c.claim_id=?", (cid,)).fetchone()
        if r:
            out.append(dict(r))
    return out


def agency_tag(conn, claim_ids, max_labels=3):
    """'[Reuters, AP†]' — code-built, never model text. † = secondhand.
    At most max_labels names, then '+N'."""
    labels = []
    for d in claim_docs(conn, claim_ids):
        lab = d["agency"] + ("†" if d["via"] else "")
        if lab not in labels:
            labels.append(lab)
    if not labels:
        return ""
    more = f" +{len(labels) - max_labels}" if len(labels) > max_labels else ""
    return f"[{', '.join(labels[:max_labels])}{more}]"


def sources(conn, claim_ids):
    """Unique source documents in first-cited order: [{agency, via, title, url}]."""
    seen, out = set(), []
    for d in claim_docs(conn, claim_ids):
        if d["doc_id"] in seen:
            continue
        seen.add(d["doc_id"])
        out.append({"agency": d["agency"], "via": d["via"], "title": d["title"] or "",
                    "url": d["canonical_url"], "published": d["published_at"]})
    return out


def save_draft(conn, run, product, sections, signal_note=None, extra=None):
    """sections: [{id, title, sentences: [{text, claim_ids, lang?}]}]"""
    n = conn.execute("SELECT COUNT(*) FROM drafts WHERE run_id=?", (run.run_id,)).fetchone()[0] + 1
    draft_id = f"{run.run_id}-d{n}"
    conn.execute("INSERT INTO drafts (draft_id, run_id, product, draft_json, signal_note, created_at) "
                 "VALUES (?,?,?,?,?,?)", (draft_id, run.run_id, product,
                                          json.dumps({"sections": sections, "extra": extra or {}}, default=str),
                                          signal_note, store.now()))
    for sec in sections:
        for i, s in enumerate(sec.get("sentences", [])):
            conn.execute("INSERT INTO draft_sentences VALUES (?,?,?,?,?,?,?)",
                         (draft_id, sec["id"], i, s.get("lang", "en"), s["text"],
                          json.dumps(s.get("claim_ids", [])), s.get("tag")))
    conn.commit()
    return draft_id


def render_template(path, **ctx):
    import jinja2
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(os.path.dirname(path)),
                             undefined=jinja2.StrictUndefined, autoescape=False,
                             trim_blocks=True, lstrip_blocks=True)
    return env.get_template(os.path.basename(path)).render(**ctx)


def render_pdf(conn, draft_id, title, markdown, profile, out_path, maker=None):
    from skills import documents
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    path = (maker or documents.make_pdf)(title, markdown, profile, out_path)
    sha = store.sha256_file(path)
    conn.execute("UPDATE drafts SET pdf_path=?, pdf_sha256=? WHERE draft_id=?", (path, sha, draft_id))
    conn.commit()
    return path, sha
