"""
skills/chile/build.py — one lesson, built the night before (spec 7.4, 7.7)
=========================================================================
pin sources → extract → verify (the lesson's anchors as the tag vocabulary)
→ compose the Chile section (validated) → the Spanish section (S1, S2) →
render on the lesson profile with the one-page rule → record a chile_lessons
row: built, or held_* with the reason. A held lesson sends the admin one line
(never in shadow); a successful build sends nothing.

One-page rule: render, count pages; over one page, re-compose the Chile
section with a 15% smaller word budget, at most twice; still over → held_length.
Type size and margins never change.
"""
import json
import os
import re
from datetime import date

from skills.chile import calendar as cal, sources, spanish, syllabus
from skills.grounded import compose, extract, persist, render, store, validate, verify
from skills.grounded.fetch import Fetcher

_P = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts")
TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates", "lesson.md.j2")
MIN_CLAIMS = 6
STRAND_TITLES = {2: "Lectura", 3: "Producción"}


def pdf_dir():
    from chip_config import WORKSPACE
    return os.getenv("CHIP_CHILE_PDF_DIR") or f"{WORKSPACE}/data/chile/pdf"


def lessons_dir():
    from chip_config import WORKSPACE
    return os.getenv("CHIP_CHILE_LESSONS_DIR") or f"{WORKSPACE}/data/chile/lessons"


def latest(conn, n):
    return conn.execute("SELECT * FROM chile_lessons WHERE n=? ORDER BY version DESC LIMIT 1", (n,)).fetchone()


SHADOW = "shadow build (never delivered)"


def is_final(row):
    """A real build or delivery. Shadow builds (WP-C3) are recorded for the
    checks but are never delivered and never stop the real nightly build."""
    return bool(row) and row["status"] in ("built", "delivered", "delivered_partial") and row["reason"] != SHADOW


def _record(conn, run, n, deliver_on, status, reason=None, draft_id=None, pdf=None, sha=None, dated=False,
            pinned=()):
    v = (conn.execute("SELECT MAX(version) FROM chile_lessons WHERE n=?", (n,)).fetchone()[0] or 0) + 1
    if status == "built" and reason != SHADOW:
        conn.execute("UPDATE chile_lessons SET status='superseded' WHERE n=? AND status='built'", (n,))
    conn.execute("INSERT INTO chile_lessons (n, version, deliver_on, status, reason, draft_id, pdf_path, pdf_sha256, "
                 "built_at, dated, run_id, sources_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 (n, v, str(deliver_on), status, reason, draft_id, pdf, sha, store.now(), int(dated), run.run_id,
                  json.dumps(list(pinned))))
    conn.commit()
    return v


def select_claims(conn, doc_ids, anchors, limit=40):
    """Verified claims from the pinned documents, those tagged with an anchor first."""
    if not doc_ids:
        return []
    rows = conn.execute(f"SELECT claim_id, text, cited_text, doc_id FROM claims WHERE status='verified' AND "
                        f"doc_id IN ({','.join('?' * len(doc_ids))}) ORDER BY claim_id", list(doc_ids)).fetchall()
    anchor_set = {a.lower() for a in anchors}

    def rank(r):
        tags = {t[0].lower() for t in conn.execute("SELECT tag FROM claim_tags WHERE claim_id=?", (r["claim_id"],))}
        return -len(tags & anchor_set)
    return [dict(r) for r in sorted(rows, key=rank)[:limit]]


def _mid(n):
    return (n + 1) // 2


def _paragraphs(blocks):
    """Two paragraphs by code: split the sentences at the middle."""
    texts = [b["text"] for b in blocks]
    if len(texts) < 2:
        return [" ".join(texts)]
    mid = _mid(len(texts))
    return [" ".join(texts[:mid]), " ".join(texts[mid:])]


def _dated(texts, checked_on):
    """A real date in the first number-bearing sentence of each paragraph:
    "… (as of December 2026)." (A real date reads better than the
    "[dated YYYY-MM-DD]" tag it replaced on every number sentence.) The refresh
    mark is set from the syllabus, never from this text — see build_lesson."""
    as_of = f"(as of {date.fromisoformat(checked_on).strftime('%B %Y')})"
    out, mid = list(texts), _mid(len(texts))
    for lo, hi in ((0, mid), (mid, len(texts))):
        for i in range(lo, hi):
            if re.search(r"\d", out[i]) and "(as of " not in out[i]:
                t = re.sub(r"([.!?])(['\"”’)\]]*)(\s|$)", rf" {as_of}\1\2\3", out[i], count=1)
                out[i] = t if t != out[i] else f"{out[i].rstrip()} {as_of}"
                break
    return out


def _fx_line(conn, info):
    if not info.get("fx"):
        return None
    from skills.chile import fx
    try:
        return fx.line(conn)
    except Exception:
        return None


def source_groups(srcs):
    """Sources for the page, compact (a lesson once went to two pages on its
    source URLs alone): one entry per outlet, titles without the site
    name the outlet already gives, and the domain instead of each URL. The full
    URLs stay in the draft record."""
    from urllib.parse import urlparse
    out, by = [], {}
    for s in srcs:
        title = re.split(r"\s+[-|–—]\s+", s.get("title") or "")[0].strip() or "untitled"
        dom = urlparse(s.get("url") or "").netloc.replace("www.", "")
        key = s.get("agency") or dom
        if key not in by:
            by[key] = {"agency": key, "titles": [], "domain": dom}
            out.append(by[key])
        if title not in by[key]["titles"]:
            by[key]["titles"].append(title)
    return out


def build_lesson(n, conn, run, syl=None, shadow=False, calls=None, search=None, http_get=None,
                 notify=None, maker=None, budgets=None):
    """Build lesson n once. Returns the chile_lessons row (dict)."""
    from skills import outbox
    calls = calls or {}
    budgets = budgets or {}
    syl = syl or syllabus.load()
    info = syllabus.lesson(n, syl)
    course = syl["course"]
    deliver_on = info["date"]
    vocab = list(info["anchors"]) + [f"L{n}"]

    def held(reason, **kw):
        reason = f"[shadow] {reason}" if shadow else reason    # a shadow hold is for review only
        v = _record(conn, run, n, deliver_on, kw.pop("status", "held_sources"), reason, dated=info["dated"], **kw)
        msg = f"Chile lesson {n} held ({reason}); retrying tonight."
        if shadow:
            run.note(f"[shadow] {msg}")
        else:
            (notify or outbox.notify)("chile_hold", msg, urgent=True, source="chile_build")
            conn.execute("UPDATE chile_lessons SET hold_noted=1 WHERE n=? AND version=?", (n, v))
            conn.commit()
        return dict(latest(conn, n))

    fetcher = Fetcher(run, conn, http_get=http_get)
    with run.stage(f"pin_{n}", budgets.get("pin", 600)):
        doc_ids, reason, pinned = sources.pin(run, conn, info, fetcher, search=search)
    if reason:
        return held(reason, pinned=pinned)
    todo = [d for d in doc_ids if conn.execute("SELECT status FROM documents WHERE doc_id=?",
                                               (d,)).fetchone()[0] == "collected"]
    with run.stage(f"extract_{n}", budgets.get("extract", 900)) as st:
        cands = extract.extract(run, conn, todo, stage=st, call=calls.get("extract"))
    verify.verify(run, conn, cands, vocab, v6=True, stage_budget=budgets.get("verify", 900), calls=calls)
    claims = select_claims(conn, doc_ids, info["anchors"])
    if len(claims) < MIN_CLAIMS:
        return held(f"only {len(claims)} verified facts (need {MIN_CLAIMS})", pinned=pinned)

    lo, hi = course.get("section_words", [220, 300])
    base_prompt = open(os.path.join(_P, "chile_section.md")).read()
    audience = course.get("section_audience", "adult learners studying the country")
    variety = course.get("spanish_variety", "neutral Latin American Spanish")
    run_texts = [c["text"] for c in claims]
    with run.stage(f"spanish_{n}", budgets.get("compose", 900)):
        es = spanish.build(conn, run, info, claims, variety, calls=calls, run_texts=run_texts)
    if es.get("held"):
        return held(es["held"], status="held_spanish", pinned=pinned)

    srcs_all = render.sources(conn, [c["claim_id"] for c in claims])
    budget = hi
    for attempt in range(3):
        prompt = base_prompt.format(topic=info["topic"], audience=audience,
                                    min_words=min(lo, int(budget * 0.75)), max_words=budget)
        with run.stage(f"compose_{n}_{attempt}", budgets.get("compose", 900)):
            blocks = validate.compose_validated(
                conn, run.run_id, f"chile-{n}", claims, prompt, info["topic"], budget,
                lambda note: compose.compose_section(claims, prompt, info["topic"], effort="medium",
                                                     retry_note=note, call=calls.get("compose")),
                c4_mode="log_only", run_texts=run_texts)
        if len(blocks) < 2:
            return held("the Chile section lost its sentences to validation", pinned=pinned)
        texts = [b["text"] for b in blocks]
        if info["dated"]:
            texts = _dated(texts, date.today().isoformat())
            blocks = [dict(b, text=t) for b, t in zip(blocks, texts)]
        cited = sorted({c for b in blocks for c in b["claim_ids"]} | set(es.get("claim_ids", [])))
        srcs = [s for s in srcs_all if s in render.sources(conn, cited)] or srcs_all
        sections = [{"id": "chile", "title": info["topic"],
                     "sentences": [{"text": b["text"], "claim_ids": b["claim_ids"],
                                    "tag": "dated" if info["dated"] and re.search(r"\d", b["text"]) else None}
                                   for b in blocks]},
                    {"id": "spanish", "title": "Español",
                     "sentences": [{"text": b["text"], "claim_ids": b["claim_ids"], "lang": "es"}
                                   for b in es["blocks"]]}]
        draft = render.save_draft(conn, run, "chile", sections,
                                  signal_note=f"Chile lesson {n}: {info['topic']}",
                                  extra={"n": n, "vocab": es["vocab"], "items": es["items"],
                                         "header": syllabus.header_line(info)})
        md = render.render_template(TEMPLATE, header=syllabus.header_line(info), topic=info["topic"],
                                    paragraphs=_paragraphs(blocks), strand_title=info["strand"],
                                    spanish_paragraphs=es["paragraphs"], vocab=es["vocab"], items=es["items"],
                                    items_title=es["items_title"], fx_line=_fx_line(conn, info),
                                    footer=course.get("footer", ""),
                                    sources=srcs, source_groups=source_groups(srcs),
                                    build_date=date.today().isoformat())
        out = os.path.join(pdf_dir(), f"lesson-{n:03d}-{run.run_id[-11:]}-{attempt}.pdf")
        pdf, sha = render.render_pdf(conn, draft, f"Lesson {n}", md, "lesson", out, maker=maker)
        from skills import documents
        if documents.page_count(pdf) <= 1:
            persist.write_file(os.path.join(lessons_dir(), f"{n}.draft.md"), md)
            conn.execute("UPDATE drafts SET md_path=? WHERE draft_id=?",
                         (os.path.join(lessons_dir(), f"{n}.draft.md"), draft))
            _record(conn, run, n, deliver_on, "built", SHADOW if shadow else None, draft, pdf, sha,
                    info["dated"], pinned)
            return dict(latest(conn, n))
        budget = int(budget * 0.85)
    return held("over one page after two shorter drafts", status="held_length", pinned=pinned)
