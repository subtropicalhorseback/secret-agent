"""
skills/brief/pipeline.py — the morning brief, start to finish (spec 6)
====================================================================
05:45 start; VPN checked every 60 s until 06:00 (never the home route; still
down → no brief, one note, aborted); stage budgets from the 06:25 hard stop;
fetch → instruments → extract → verify → features → select (+ log-only
threading) → recurrence → gaps → compose per interest (validated) → render
(mobile) → deliver → day file. Coverage floor: every instrument failed and
fewer than 3 claims selected → no PDF, one note naming the reasons.
"""
import json
import os
import re
import time
from datetime import date, datetime

from skills.brief import config as bconfig, instruments, select, sources
from skills.grounded import (compose, deliver as gdeliver, entities, extract, persist, render, runs, store,
                             validate, verify)
from skills.grounded.fetch import Fetcher

_HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(_HERE, "templates", "brief.md.j2")
PROMPTS = [os.path.join(_HERE, "prompts", f) for f in ("score_features.md", "compose_section.md")]
NOTE_CAP = 600


def data_dir():
    from chip_config import WORKSPACE
    return os.getenv("CHIP_BRIEF_DATA_DIR") or f"{WORKSPACE}/data/brief"


def _at(day, hhmm):
    h, m = (int(x) for x in hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m)


def signal_note(day, sections, gap_labels, stories=False):
    """'Morning brief {date}: ' + first 4 section headlines joined with ' · ' +
    '; ' + gap labels, capped at 600 characters at a headline boundary.
    stories (layout: news, one section): the first sentence of the first 4 stories."""
    head = f"Morning brief {day:%a %d %b}: "
    if stories:
        lines = [p["first"] for s in sections for p in s.get("paragraphs", []) if p.get("first")][:4]
    else:
        lines = [s["sentences"][0]["text"] for s in sections if s["sentences"]][:4]
    tail = f"; {', '.join(gap_labels)}" if gap_labels else ""
    while lines and len(head + " · ".join(lines) + tail) > NOTE_CAP:
        lines.pop()
    note = head + " · ".join(lines) + tail
    return note[:NOTE_CAP]


def recent_unused(conn, run_id, now, hours=24, include_delivered=False):
    """Claims verified in the last day by other brief runs (a shadow run, a
    forced rerun) that no delivered brief has used yet. Their documents are
    never re-fetched, so without this a rerun would start nearly empty."""
    from datetime import timedelta
    since = (now - timedelta(hours=hours)).astimezone().isoformat()
    if include_delivered:                 # a redo of today's brief (new format, same news)
        return [r[0] for r in conn.execute(
            "SELECT c.claim_id FROM claims c JOIN documents d ON d.doc_id=c.doc_id WHERE d.product='brief' "
            "AND c.status='verified' AND c.run_id != ? AND c.created_at >= ? ORDER BY c.claim_id DESC",
            (run_id, since))]
    return [r[0] for r in conn.execute(
        "SELECT c.claim_id FROM claims c JOIN documents d ON d.doc_id=c.doc_id "
        "WHERE d.product='brief' AND c.status='verified' AND c.run_id != ? AND c.created_at >= ? "
        "AND c.claim_id NOT IN (SELECT s.claim_id FROM brief_claim_scores s JOIN runs rr ON rr.run_id=s.run_id "
        "WHERE s.selected=1 AND rr.status IN ('delivered','delivered_partial'))", (run_id, since))]


def _ended(text):
    """A sentence ends with its own stop before the tag goes on."""
    t = re.sub(r"\s+([.,;:!?])(?=\s|$)", r"\1", str(text).rstrip())   # "HSBC ." → "HSBC."
    if re.search(r"[.!?…]['\")\]\u201d\u2019]*$", t):
        return t
    return re.sub(r"\s*[:;,]$", "", t) + "."         # "…have moved forward:" → "…forward." (3 Dec 2026)


def _add_context(sections, run_id, calls=None):
    """Context/assessment notes for every section, in parallel (29 Nov 2026,
    skills/brief/context.py): each sourced paragraph gets a short italic note
    from Chip's own knowledge; a section whose step fails simply has none."""
    from skills import call_logger
    from skills.brief import context
    from skills.grounded import limits

    def one(sec):
        call_logger.set_trace(f"{run_id}:context_{sec['id']}", "brief")
        paras = [{"text": p["text"], "outlets": (p.get("tag") or "").strip("[]")} for p in sec["paragraphs"]]
        notes, rec = context.notes_for(sec["title"], paras, calls=calls or {},
                                       log=lambda m: print(f"⚠️ brief context {sec['id']}: {m}", flush=True))
        return notes, rec
    results = limits.pool_map(one, sections)
    for sec, (notes, rec) in zip(sections, results):
        for p, n in zip(sec["paragraphs"], notes):
            p["context"] = n
        sec["context_record"] = rec


def _span(idx):
    return f"{idx[0]}" if len(idx) == 1 else f"{idx[0]}-{idx[-1]}"


def _named(conn, claim_ids):
    """Active, non-country entities named in these claims (a court, a project, a person)."""
    if not claim_ids:
        return set()
    q = ",".join("?" * len(claim_ids))
    # A name in everything this week (a president, the company of the moment)
    # says nothing about whether two articles are one event.
    return {r[0] for r in conn.execute(
        f"SELECT DISTINCT ce.entity_id FROM claim_entities ce JOIN entities e ON e.entity_id=ce.entity_id "
        f"WHERE ce.claim_id IN ({q}) AND e.status='active' AND e.is_country=0 AND "
        f"(SELECT COUNT(*) FROM claim_entities x JOIN claims cx ON cx.claim_id=x.claim_id "
        f" WHERE x.entity_id=ce.entity_id AND cx.created_at >= datetime('now', '-7 days')) <= 25",
        list(claim_ids))}


def _max_cos(conn, a, b):
    """The closest pair of claims between two lists (embedding cosine)."""
    from skills.grounded import verify
    best = 0.0
    for x in a:
        vx = verify.vector(conn, x)
        if vx is None:
            continue
        for y in b:
            vy = verify.vector(conn, y)
            if vy is not None and vy.shape == vx.shape:
                best = max(best, float(vx @ vy))
    return best


def _same_event(conn, a, b, cos_min, cos_named=0.70):
    """Two articles report one event when any of their news claims are at least
    cos_min alike, or at least cos_named alike AND the articles share a named
    (non-country) entity — outlets word one ruling differently (29 Nov: one
    ruling's stories sat at 0.73-0.80 and all named the same project)."""
    best = _max_cos(conn, a, b)
    if best < cos_named:
        return False
    # Similarity alone is never enough (29 Nov: two unrelated Spanish-language
    # stories from one paper scored 0.82 with nothing in common): at >= cos_min
    # one shared name is needed; below it, two (one person in two different
    # stories is not one event).
    shared = len(_named(conn, a) & _named(conn, b))
    return shared >= (1 if best >= cos_min else 2)


def with_context(conn, cids, per_story=4, event_cos=0.80, max_outlets=4, units=False):
    """Stories for the composer. Articles whose news claims are near-identical
    (cosine >= event_cos) are ONE story (29 Nov 2026: one tribunal ruling ran as
    four paragraphs from four outlets). Each story: its news claims, then up to
    `per_story` (+2 for a multi-outlet story) other verified claims from its
    articles as background, round-robin across them; background already used by
    a delivered brief is skipped. Returns (claim ids, outline), plus the
    stories themselves ([{docs, leads, ctx}]) when `units` (brief v3)."""
    used = {r[0] for r in conn.execute(
        "SELECT s.claim_id FROM brief_claim_scores s JOIN runs rr ON rr.run_id=s.run_id "
        "WHERE s.selected=1 AND rr.status IN ('delivered','delivered_partial')")}
    by_doc = {}
    for cid in cids:
        by_doc.setdefault(conn.execute("SELECT doc_id FROM claims WHERE claim_id=?", (cid,)).fetchone()[0],
                          []).append(cid)
    # Connected groups, not first match: A~B and B~C put A, B and C in one story
    # even when A and C alone fall under the line (29 Nov: Guardian-BAT-DW).
    docs = list(by_doc)
    parent = {d: d for d in docs}

    def root(d):
        while parent[d] != d:
            parent[d] = parent[parent[d]]
            d = parent[d]
        return d
    for i, a in enumerate(docs):
        for b in docs[i + 1:]:
            if root(a) != root(b) and _same_event(conn, by_doc[a], by_doc[b], event_cos):
                parent[root(b)] = root(a)
    stories, where = [], {}
    for d in docs:                                 # first-appearance order; cap outlets per story
        r = root(d)
        if r in where and len(stories[where[r]]) < max_outlets:
            stories[where[r]].append(d)
        else:
            where[r] = len(stories)
            stories.append([d])
    out, lines, seen, found = [], [], set(cids), []
    for n, docs in enumerate(stories, 1):
        leads = [c for d in docs for c in by_doc[d]]
        pools = [[r[0] for r in conn.execute("SELECT claim_id FROM claims WHERE doc_id=? AND status='verified' "
                                             "ORDER BY char_start, claim_id", (d,))
                  if r[0] not in seen and r[0] not in used] for d in docs]
        cap = per_story + (2 if len(docs) > 1 else 0)
        ctx = []
        while len(ctx) < cap and any(pools):
            for pool in pools:
                if pool and len(ctx) < cap:
                    ctx.append(pool.pop(0))
        seen.update(ctx)
        start = len(out)
        out += leads + ctx
        line = f"Story {n}: news {_span(list(range(start, start + len(leads))))}"
        if ctx:
            line += f"; background {_span(list(range(start + len(leads), len(out))))}"
        if len(docs) > 1:
            line += f" ({len(docs)} outlets on one event: write it once, combining them)"
        lines.append(line)
        found.append({"docs": list(docs), "leads": leads, "ctx": ctx})
    return (out, "\n".join(lines), found) if units else (out, "\n".join(lines))


def paragraphs(blocks, fallback=3):
    """Group validated sentences into stories, by the model's paragraph
    breaks; if it gave none, every `fallback` sentences."""
    paras = []
    for b in blocks:
        if not paras or b.get("para_start"):
            paras.append([])
        paras[-1].append(b)
    if len(paras) == 1 and len(blocks) > fallback + 1:
        paras = [blocks[i:i + fallback] for i in range(0, len(blocks), fallback)]
    return paras


def _order(conn, claim_ids, hints):
    """Claims grouped by article (in the order articles first appear), so the
    composer sees each story's facts together; hinted stories (a configured topic) first."""
    docs, by_doc = [], {}
    for cid in claim_ids:
        d = conn.execute("SELECT doc_id, text FROM claims WHERE claim_id=?", (cid,)).fetchone()
        if d["doc_id"] not in by_doc:
            docs.append(d["doc_id"]); by_doc[d["doc_id"]] = []
        by_doc[d["doc_id"]].append((cid, d["text"]))
    hinted = lambda doc: 0 if any(h.lower() in t.lower() for _, t in by_doc[doc] for h in hints or []) else 1  # noqa: E731
    return [cid for doc in sorted(docs, key=hinted) for cid, _ in by_doc[doc]]


MIN_STORY_WORDS = 70


def _story_units(conn, run_id, chosen, cfg, best):
    """Brief v3 (29 Nov 2026): every chosen claim, across interests, as story
    units — same-event merges now work across sections too — each with what
    the editor reads (outlets, headlines, lead facts, score)."""
    interest_of, ordered = {}, []
    for iid in sorted(chosen, key=lambda i: -best[i]):
        for c in _order(conn, chosen[iid], bconfig.interest(cfg, iid).get("order_hint")):
            if c not in interest_of:
                interest_of[c] = iid
                ordered.append(c)
    _, _, found = with_context(conn, ordered, int(cfg.get("context_per_story", 4)), units=True)
    units = []
    for u in found:
        rows = {d["doc_id"]: d for d in conn.execute(
            f"SELECT doc_id, agency, title FROM documents WHERE doc_id IN ({','.join('?' * len(u['docs']))})",
            u["docs"])}
        scores = [(conn.execute("SELECT score FROM brief_claim_scores WHERE claim_id=? AND run_id=?",
                                (c, run_id)).fetchone() or [0])[0] or 0 for c in u["leads"]]
        units.append(dict(u, interest=interest_of[u["leads"][0]], score=max(scores or [0]),
                          outlets=", ".join(dict.fromkeys((rows[d]["agency"] or "?") for d in u["docs"] if d in rows)),
                          titles=" / ".join((rows[d]["title"] or "") for d in u["docs"] if d in rows),
                          lead_texts=[conn.execute("SELECT text FROM claims WHERE claim_id=?", (c,)).fetchone()[0]
                                      for c in u["leads"]]))
    return units


def _story_words(units, cfg):
    """Each story's word budget: its section's words shared across that
    section's stories (a story several outlets carry counts 1.5), so budgets
    move with stories the editor re-files and the total stays the same."""
    by_int, words = {}, {}
    news = cfg.get("layout") == "news"          # one section: news.words shared by every story
    for i, u in enumerate(units):
        by_int.setdefault("news" if news else u["interest"], []).append(i)
    for iid, idx in by_int.items():
        total = cfg["news"]["words"] if news else bconfig.interest(cfg, iid)["words"]
        share = {i: 1 + 0.5 * (len(units[i]["docs"]) > 1) for i in idx}
        for i in idx:
            words[i] = max(MIN_STORY_WORDS, round(total * share[i] / sum(share.values())))
    return words


def _keep_raw(run_id, n, record):
    """The composer's replies for one story, gzipped beside the grounded
    store's raw pages (retention: 30 days) — scripts/brief_replay.py reads them."""
    import gzip
    d = os.path.join(store.files_dir(), "compose")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"{run_id}_{n + 1:02d}.json.gz")
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False)
    return path


def _story_outline(u):
    nl, n = len(u["leads"]), len(u["leads"]) + len(u["ctx"])
    line = f"Story 1: news {_span(list(range(nl)))}"
    if u["ctx"]:
        line += f"; background {_span(list(range(nl, n)))}"
    if len(u["docs"]) > 1:
        line += f" ({len(u['docs'])} outlets on one event: write it once, combining them)"
    return line


def compose_story(conn, run_id, n, u, words, prompt, label, cfg, calls, run_texts):
    """One story, one paragraph: compose -> validate (C1-C6, retry, drop) on
    this story's claims alone. Returns (blocks, raw record)."""
    cids = u["leads"] + u["ctx"]
    claims = [dict(conn.execute("SELECT claim_id, text, cited_text FROM claims WHERE claim_id=?", (c,)).fetchone())
              for c in cids]
    outline, attempts, p = _story_outline(u), [], prompt.format(n=words)
    blocks = validate.compose_validated(
        conn, run_id, f"{u['interest']}:{n + 1}", claims, p, label, words,
        lambda note: compose.compose_section(claims, p, label, effort=cfg["compose"]["effort"], retry_note=note,
                                             call=calls.get("compose"), outline=outline, raw_sink=attempts.append),
        c4_mode=cfg["validate"]["c4_mode"], run_texts=run_texts, gap=False)
    return blocks, {"run_id": run_id, "story": n, "section_id": f"{u['interest']}:{n + 1}", "label": label,
                    "claim_ids": cids, "words": words, "outline": outline, "attempts": attempts}


def assemble(conn, threads, units, got, labels):
    """Sections from the editor's threads and each story's validated blocks:
    one story, one paragraph (code's boundary, never the model's); sections by
    their best story; threads in the editor's order. Returns (sections,
    emptied section ids)."""
    by_sec = {}
    for t in threads:
        by_sec.setdefault(t["section"], []).append(t)
    score = {sid: max(units[i]["score"] for t in ts for i in t["stories"]) for sid, ts in by_sec.items()}
    sections, emptied = [], []
    for sid in sorted(by_sec, key=lambda x: -score[x]):
        sents, paras, tmeta = [], [], []
        for t in by_sec[sid]:
            idx = []
            for i in t["stories"]:
                blocks = (got.get(i) or {}).get("blocks") or []
                if not blocks:
                    continue
                ids = sorted({c for b in blocks for c in b["claim_ids"]})
                tag = render.agency_tag(conn, ids)
                for k, b in enumerate(blocks):              # one tag per story, on its last sentence
                    sents.append({"text": _ended(b["text"]), "claim_ids": b["claim_ids"],
                                  "tag": tag if k == len(blocks) - 1 else None})
                idx.append(len(paras))
                paras.append({"text": " ".join(_ended(b["text"]) for b in blocks), "tag": tag, "claim_ids": ids,
                              "thread": len(tmeta), "story": i, "raw": got[i].get("raw"),
                              "first": _ended(blocks[0]["text"])})
            if idx:
                tmeta.append({"title": t["title"], "link": t["link"], "paragraphs": idx,
                              "docs": sorted({d for i in t["stories"] for d in units[i]["docs"]})})
        if paras:
            sections.append({"id": sid, "title": labels.get(sid, sid), "sentences": sents, "paragraphs": paras,
                             "threads": tmeta})
        else:
            emptied.append(sid)
    return sections, emptied


# The editor's same-event call is merged only when the stories' lead facts are
# at least this alike. Calibrated 3 Dec 2026 on the 1 and 3 Dec runs: the
# same event from different outlets scored 0.71-0.79; connected-but-different
# stories (a cause and its effect, two moves by one actor) 0.59-0.65.
MERGE_COS_MIN = 0.68


def _merge_units(a, b, cap):
    """Two story units as one: leads in order, background taken in turn from
    each (up to `cap`), outlets and headlines combined."""
    leads = a["leads"] + [c for c in b["leads"] if c not in a["leads"]]
    ctx, pools = [], [list(a["ctx"]), list(b["ctx"])]
    while len(ctx) < cap and any(pools):
        for pool in pools:
            while pool and len(ctx) < cap:
                c = pool.pop(0)
                if c not in leads and c not in ctx:
                    ctx.append(c)
                    break
    outlets = [o.strip() for o in (a["outlets"] + "," + b["outlets"]).split(",") if o.strip()]
    return dict(a, docs=a["docs"] + [d for d in b["docs"] if d not in a["docs"]], leads=leads, ctx=ctx,
                score=max(a["score"], b["score"]), outlets=", ".join(dict.fromkeys(outlets)),
                titles=f"{a['titles']} / {b['titles']}", lead_texts=a["lead_texts"] + b["lead_texts"])


def merge_same_event(conn, units, threads, per_story=4, cos_min=MERGE_COS_MIN):
    """Fold the stories the editor marked as one event into one unit each
    (its first story's place), when their lead facts are at least cos_min
    alike. Returns (units, threads, record) with story indexes renumbered."""
    into, rec = {}, []
    units = list(units)
    for t in threads:
        for grp in t.get("same_event") or []:
            head = grp[0]
            for j in grp[1:]:
                cos = _max_cos(conn, units[head]["leads"], units[j]["leads"])
                ok = cos >= cos_min
                rec.append({"stories": [units[head]["titles"][:100], units[j]["titles"][:100]],
                            "cos": round(cos, 3), "merged": ok})
                if ok:
                    units[head] = _merge_units(units[head], units[j], per_story + 2)
                    into[j] = head
    keep = [i for i in range(len(units)) if i not in into]
    new_ix = {old: k for k, old in enumerate(keep)}
    out = []
    for t in threads:
        stories = [new_ix[i] for i in t["stories"] if i in new_ix]
        if stories:
            out.append(dict(t, stories=stories))
    return [units[i] for i in keep], out, rec


def _compose_threads(conn, r, cfg, chosen, best, prompt, calls, budget, today):
    """Brief v3: the editor sees every story and groups pieces of one whole
    into threads; each story is then composed and validated on its own, in
    parallel (one DB connection per worker); code assembles. Returns
    (sections, editor record)."""
    from skills import call_logger
    from skills.brief import editor
    from skills.grounded import limits
    labels = {i["id"]: i["label"] for i in cfg["interests"]}
    units = _story_units(conn, r.run_id, chosen, cfg, best)
    # layout: news (6 Dec 2026): each story keeps its interest (the composer's label, the order
    # hints); only the section collapses to one, so the editor's whole job is grouping and order.
    single = cfg["news"]["id"] if cfg.get("layout") == "news" else None
    sections_for_editor = {single: cfg["news"]["title"]} if single else labels
    if single:
        labels = dict(labels, **{single: cfg["news"]["title"]})
    with r.stage("editor", budget(0.05)) as st:
        threads, dropped, rec = editor.plan(units, sections_for_editor, f"{today:%A %d %B %Y}",
                                            call=calls.get("editor"), single=single,
                                            log=lambda m: print(f"⚠️ brief {m}", flush=True))
        n_units = len(units)
        dropped = [dict(d, title=units[d["story"]]["titles"][:160], outlets=units[d["story"]]["outlets"])
                   for d in dropped]
        units, threads, merges = merge_same_event(conn, units, threads, int(cfg.get("context_per_story", 4)))
        st.counts.update({"stories": n_units, "threads": len(threads), "dropped": len(dropped),
                          "merged": sum(1 for m in merges if m["merged"]), "mode": rec.get("mode")})
    words = _story_words(units, cfg)
    run_texts = [t for u in units for c in u["leads"] + u["ctx"]
                 for t in [conn.execute("SELECT text FROM claims WHERE claim_id=?", (c,)).fetchone()[0]]]
    jobs = [i for t in threads for i in t["stories"]]
    db_file = conn.execute("PRAGMA database_list").fetchone()[2] or None

    def one(i):
        u = units[i]
        call_logger.set_trace(f"{r.run_id}:compose_{u['interest']}", "brief")
        wc = store.connect(db_file)                        # same file; sqlite connections stay in their thread
        try:
            blocks, raw = compose_story(wc, r.run_id, i, u, words[i], prompt, labels.get(u["interest"], u["interest"]),
                                        cfg, calls, run_texts)
            return {"blocks": blocks, "raw": os.path.basename(_keep_raw(r.run_id, i, raw))}
        except Exception as e:
            print(f"⚠️ brief story {i + 1} failed: {type(e).__name__}: {str(e)[:200]}", flush=True)
            return {"blocks": [], "raw": None}
        finally:
            wc.close()
    with r.stage("compose", budget(0.3)) as st:
        got = dict(zip(jobs, limits.pool_map(one, jobs)))
        st.counts.update({"stories": len(jobs), "written": sum(1 for g in got.values() if g["blocks"])})
    chosen_all = {c for v in chosen.values() for c in v}
    for i, g in got.items():                               # background printed counts as used, like the news
        for c in {c for b in g["blocks"] for c in b["claim_ids"]} - chosen_all:
            if not conn.execute("UPDATE brief_claim_scores SET selected=1 WHERE claim_id=? AND run_id=?",
                                (c, r.run_id)).rowcount:
                conn.execute("INSERT INTO brief_claim_scores (claim_id, run_id, interest, selected) "
                             "VALUES (?,?,?,1)", (c, r.run_id, units[i]["interest"]))
    sections, emptied = assemble(conn, threads, units, got, labels)
    for sid in emptied:
        conn.execute("INSERT INTO gaps VALUES (?,?,?,?)", (r.run_id, sid, "validation_emptied",
                                                            "every story failed validation"))
    conn.commit()
    return sections, {"mode": rec.get("mode"), "error": rec.get("error"),
                      "threads": [{"title": t["title"], "section": t["section"], "link": t["link"],
                                   "stories": [units[i]["titles"][:120] for i in t["stories"]]} for t in threads],
                      "dropped": [{"title": d["title"], "outlets": d["outlets"], "reason": d["reason"]}
                                  for d in dropped],
                      "merges": merges}


def _add_thread_context(conn, sections, run_id, cfg, calls, today):
    """One context note per thread, after its last paragraph (brief v3). The
    writer also gets the editor's link line and, to check against only, the
    verified claims of the same articles that weren't printed."""
    from skills import call_logger
    from skills.brief import context
    from skills.grounded import limits
    for sec in sections:
        for t in sec["threads"]:
            printed = {c for k in t["paragraphs"] for c in sec["paragraphs"][k]["claim_ids"]}
            q = ",".join("?" * len(t["docs"]))
            t["also"] = [x[1][:200] for x in conn.execute(
                f"SELECT claim_id, text FROM claims WHERE doc_id IN ({q}) AND status='verified' "
                f"ORDER BY doc_id, char_start", t["docs"]) if x[0] not in printed][:10] if t["docs"] else []

    def one(sec):
        call_logger.set_trace(f"{run_id}:context_{sec['id']}", "brief")
        items = []
        for t in sec["threads"]:
            ps = [sec["paragraphs"][k] for k in t["paragraphs"]]
            items.append({"text": " ¶ ".join(p["text"] for p in ps), "link": t["link"], "also": t["also"],
                          "multi": len(ps) > 1,
                          "outlets": ", ".join(dict.fromkeys(o.strip() for p in ps
                                                             for o in (p.get("tag") or "").strip("[]").split(",")
                                                             if o.strip()))})
        return context.notes_for(sec["title"], items, calls=calls or {}, today=today,
                                 cold=bool(cfg.get("context_cold_reader", True)), reader=cfg.get("reader"),
                                 log=lambda m: print(f"⚠️ brief context {sec['id']}: {m}", flush=True))
    for sec, (notes, rec) in zip(sections, limits.pool_map(one, sections)):
        for t, n in zip(sec["threads"], notes):
            sec["paragraphs"][t["paragraphs"][-1]]["context"] = n
        sec["context_record"] = rec


def with_today(cfg, day, md, build=None):
    """The Today block (calendar, reminders, Canvas; code only) on top of the
    brief when config/brief.yaml says `today: {enabled: true}`. Off, or any
    failure: the brief exactly as it was (3 Dec 2026, Phase 5)."""
    if not (cfg.get("today") or {}).get("enabled"):
        return md
    try:
        if build is None:
            from skills.brief.today import build_timed as build
        block = build(cfg, day)
    except Exception as e:
        print(f"today block skipped ({type(e).__name__})", flush=True)
        return md
    return block + "\n" + md if block else md


def run(today=None, cfg=None, shadow=None, calls=None, http_get=None, yf=None, clock=None, sleep=time.sleep,
        notify=None, signal=None, ingest_fn=None, maker=None, conn=None, force=False, vpn_down=None,
        redo=False):
    from skills import llm, outbox, web_utils
    calls = calls or {}
    cfg = cfg or bconfig.load()
    shadow = cfg["shadow"] if shadow is None else shadow
    today = today or date.today()
    clock = clock or datetime.now
    vpn_down = vpn_down or web_utils.vpn_down
    notify = notify or outbox.notify
    conn = conn or store.connect()
    entities.load_config(conn)
    sch = cfg["schedule"]
    wait_until, hard_stop = _at(today, sch["vpn_wait_until"]), _at(today, sch["hard_stop"])
    window = hard_stop - _at(today, sch["start"])
    started = clock()
    if not (_at(today, sch["start"]) - (window / 8) <= started < hard_stop):
        # Outside the morning window (a forced or catch-up run): give it the
        # same length of window, counted from now, so stages aren't starved.
        hard_stop = started + window
        wait_until = started
    while vpn_down() and clock() < wait_until:
        sleep(60)
    r = runs.start_run("brief", "daily", today, force=force, config=cfg, prompts=PROMPTS,
                       models={"extract": llm.HAIKU, "tag": llm.HAIKU, "features": llm.HAIKU,
                               "entail": llm.GHELIUM, "compose": llm.OPUS}, conn=conn)
    if r.noop:
        return "noop", None
    if vpn_down():
        msg = "Morning brief skipped: VPN down; scheduled jobs never use the home route."
        if not shadow:
            notify("brief_skipped", msg, urgent=True, source="morning_brief")
        r.finish("aborted", msg)
        return "aborted", None

    def budget(share):
        return max(20.0, (hard_stop - clock()).total_seconds() * share)

    fx = Fetcher(r, conn, http_get=http_get)
    with r.stage("fetch", budget(0.25)) as st:
        doc_ids, outcomes = sources.collect(conn, cfg, fx, st)
        st.count("documents", len(doc_ids))
    with r.stage("instruments", budget(0.1)) as st:
        ins = instruments.collect(conn, r.run_id, cfg, http_get=http_get, yf=yf)
        st.counts.update({k: v == "ok" for k, v in ins.items()})
    with r.stage("extract", budget(0.25)) as st:
        cands = extract.extract(r, conn, doc_ids, max_claims_per_doc=cfg["max_claims_per_doc"], stage=st,
                                call=calls.get("extract"))
    vocab = [i["id"] for i in cfg["interests"]]
    vocab_help = {i["id"]: f"{i['label']} — e.g. {', '.join(k.strip() for k in i['keywords'][:12])}"
                           + (f"; not: {i['tag_not']}" if i.get("tag_not") else "")
                  for i in cfg["interests"]}
    verified = verify.verify(r, conn, cands, vocab, v6=True, stage_budget=budget(0.15), calls=calls,
                             vocab_help=vocab_help)
    # This run's claims first, then the day's earlier verified ones: if the
    # feature budget runs short, today's fresh material is what gets scored.
    pool = list(dict.fromkeys(list(verified) + recent_unused(conn, r.run_id, clock(), include_delivered=redo)))
    with r.stage("features", budget(0.15)) as st:
        feats = select.score_features(conn, pool, cfg, json_call=calls.get("json"), stage=st)
        st.count("pool", len(pool))
    with r.stage("select"):
        chosen = select.select(conn, r, pool, feats, cfg)
        select.thread(conn, verified)                                   # log-only (LOCKED)
    rec = select.recurrence(conn, today, cfg)

    failed = sources.failed_interests(cfg, outcomes)
    labels = {i["id"]: i["label"] for i in cfg["interests"]}
    labels.setdefault(cfg["news"]["id"], cfg["news"]["title"])
    for iid in failed:
        conn.execute("INSERT INTO gaps VALUES (?,?,?,?)", (r.run_id, iid, "collection_failed",
                                                            "every source for this interest failed"))
    for it in cfg["interests"]:
        if it["id"] not in failed and it["id"] not in chosen:
            conn.execute("INSERT INTO gaps VALUES (?,?,?,?)", (r.run_id, it["id"], "quiet",
                                                                "sources healthy; nothing cleared the bar"))
    conn.commit()
    n_selected = sum(len(v) for v in chosen.values())
    if all(v != "ok" for v in ins.values()) and n_selected < 3:
        reasons = [f"{k}: {v}" for k, v in ins.items()] + [f"{n_selected} claims selected"]
        msg = "Morning brief not sent: too little verified today (" + "; ".join(reasons)[:400] + ")."
        if not shadow:
            notify("brief_floor", msg, urgent=True, source="morning_brief")
        r.finish("built_not_sent", msg)
        return "floor", None

    prompt = open(os.path.join(_HERE, "prompts", "compose_section.md")).read()
    best = {iid: max(conn.execute("SELECT score FROM brief_claim_scores WHERE claim_id=? AND run_id=?",
                                  (c, r.run_id)).fetchone()[0] for c in cids) for iid, cids in chosen.items()}
    ed = None
    if cfg.get("editor"):
        sections, ed = _compose_threads(conn, r, cfg, chosen, best, prompt, calls, budget, today)
        if cfg.get("context_notes", True) and sections:
            with r.stage("context", budget(0.15)):
                _add_thread_context(conn, sections, r.run_id, cfg, calls, today)
    else:
        # editor: false — several stories per call; the one-story prompt
        # (compose_section.md, 3 Dec 2026) doesn't fit, so the old one stays.
        prompt = open(os.path.join(_HERE, "prompts", "compose_sections_v2.md")).read()
        sections, run_texts = [], []
        for iid in sorted(chosen, key=lambda i: -best[i]):
            it = bconfig.interest(cfg, iid)
            cids, outline = with_context(conn, _order(conn, chosen[iid], it.get("order_hint")),
                                         int(cfg.get("context_per_story", 4)))
            claims = [dict(conn.execute("SELECT claim_id, text, cited_text FROM claims WHERE claim_id=?",
                                        (c,)).fetchone()) for c in cids]
            run_texts += [c["text"] for c in claims]
            p = prompt.format(n=it["words"])
            with r.stage(f"compose_{iid}", budget(0.1)):
                blocks = validate.compose_validated(
                    conn, r.run_id, iid, claims, p, it["label"], it["words"],
                    lambda note, claims=claims, p=p, it=it, outline=outline: compose.compose_section(
                        claims, p, it["label"], effort=cfg["compose"]["effort"], retry_note=note,
                        call=calls.get("compose"), outline=outline),
                    c4_mode=cfg["validate"]["c4_mode"], run_texts=run_texts)
            # Background that made it into the brief counts as used, like the news
            # (so it isn't tomorrow's "news", and novelty sees it).
            for c in {c for b in blocks for c in b["claim_ids"]} - set(chosen[iid]):
                if not conn.execute("UPDATE brief_claim_scores SET selected=1 WHERE claim_id=? AND run_id=?",
                                    (c, r.run_id)).rowcount:
                    conn.execute("INSERT INTO brief_claim_scores (claim_id, run_id, interest, selected) "
                                 "VALUES (?,?,?,1)", (c, r.run_id, iid))
            conn.commit()
            if blocks:
                paras = paragraphs(blocks)
                sents = []
                for para in paras:
                    tag = render.agency_tag(conn, sorted({c for b in para for c in b["claim_ids"]}))
                    for k, b in enumerate(para):          # one tag per story, on its last sentence
                        sents.append({"text": _ended(b["text"]), "claim_ids": b["claim_ids"],
                                      "tag": tag if k == len(para) - 1 else None})
                sections.append({"id": iid, "title": it["label"], "sentences": sents,
                                 "paragraphs": [{"text": " ".join(_ended(b["text"]) for b in para),
                                                 "tag": render.agency_tag(conn, sorted({c for b in para
                                                                                       for c in b["claim_ids"]}))}
                                                for para in paras]})
        if cfg.get("context_notes", True) and sections:
            _add_context(sections, r.run_id, calls)
    gap_rows = conn.execute("SELECT section_id, kind FROM gaps WHERE run_id=? AND kind != 'quiet'",
                            (r.run_id,)).fetchall()
    gap_labels = [f"{labels.get(g['section_id'], g['section_id'])} "
                  f"{'not collected' if g['kind'] == 'collection_failed' else 'failed checks'}" for g in gap_rows]
    for rl in rec:
        rl["tag"] = render.agency_tag(conn, rl["claim_ids"])
    cited = [c for s in sections for x in s["sentences"] for c in x["claim_ids"]] + \
            [c for rl in rec for c in rl["claim_ids"]]
    srcs = render.sources(conn, cited)
    lines = instruments.lines(conn, today, cfg)
    tabs = instruments.tables(conn, today, cfg)
    note = signal_note(today, sections, gap_labels,
                       stories=cfg.get("layout") == "news" and bool(cfg.get("editor")))
    draft = render.save_draft(conn, r, "brief", sections, note,
                              extra={"instruments": lines, "recurrence": rec, "gaps": gap_labels,
                                     "instrument_status": ins, "editor": ed})
    hay_cfg = (cfg.get("instruments") or {}).get("hay") or []
    md = render.render_template(TEMPLATE, weather=tabs["weather"], conditions=tabs["conditions"],
                                hay_state=next((h["state"] for h in hay_cfg if h.get("state")), "state"),
                                markets=tabs["markets"], location=(cfg.get("location") or {}).get("name", ""),
                                sections=sections, recurrence=rec,
                                gap_footer=("Gaps today: " + "; ".join(gap_labels) + ".") if gap_labels else "",
                                dagger=any(s["via"] for s in srcs))
    md_body, md = md, with_today(cfg, today, md)
    title = f"Morning brief — {today:%A %d %B %Y}"
    with r.stage("render_deliver", max(30.0, (hard_stop - clock()).total_seconds() + 300)):
        pdf, sha = render.render_pdf(conn, draft, title, md, cfg.get("page_profile", "letter"),
                                     os.path.join(data_dir(), "pdf", f"brief-{today}.pdf"), maker=maker)
        status = (signal or gdeliver.deliver_signal)(conn, draft, pdf, note, key=f"brief-{today}-{r.run_id[-6:]}",
                                                     shadow=shadow, what="morning brief")
    day = [md, "\n---\n## Selected claims\n"]
    for c in cited:
        row = conn.execute("SELECT c.text, c.cited_text, d.agency, d.via, d.canonical_url FROM claims c JOIN "
                           "documents d ON d.doc_id=c.doc_id WHERE c.claim_id=?", (c,)).fetchone()
        day.append(f"- [{c}] {row['text']} — “{row['cited_text']}” — {row['agency']}"
                   f"{' via ' + row['via'] if row['via'] else ''} — {row['canonical_url']}")
    if ed:
        day.append(f"\n## Editor ({ed['mode']})\n")
        for t in ed["threads"]:
            if len(t["stories"]) > 1:
                day.append(f"- Thread [{t['section']}] {t['title']}: {t['link']} — " + " | ".join(t["stories"]))
        for d in ed["dropped"]:
            day.append(f"- Dropped: {d['title']} ({d['outlets']}) — {d['reason']}")
        for m in ed.get("merges") or []:
            day.append(f"- Same event ({'merged' if m['merged'] else 'kept apart'}, cos {m['cos']}): "
                       + " | ".join(m["stories"]))
    day.append("\n## Gaps (all kinds; quiet sections are left out of the PDF)\n")
    for g in conn.execute("SELECT section_id, kind, reason FROM gaps WHERE run_id=?", (r.run_id,)):
        day.append(f"- {labels.get(g['section_id'], g['section_id'])}: {g['kind']} — {g['reason']}")
    day_path = persist.write_file(os.path.join(data_dir(), "days", f"{today}.md"), "\n".join(day))
    conn.execute("UPDATE drafts SET md_path=? WHERE draft_id=?", (day_path, draft)); conn.commit()
    if not shadow:
        persist.ingest(day_path, title, "\n".join([md_body] + day[1:]), "briefs",   # no Today block in the vault
                       ingest_fn=ingest_fn)
    from skills.grounded import cost
    r.finish("shadow" if shadow else ("delivered" if status in ("sent", "sent_direct") else "built_not_sent"),
             f"cost {cost.summary(r.run_id)}")
    return status, {"draft": draft, "pdf": pdf, "note": note, "md": md, "run_id": r.run_id}
