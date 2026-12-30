"""
skills/memory_pages.py — topic pages: Chip's consolidated long-term memory
=========================================================================
29 Nov 2026 (memory v2, steps 5 and 7). Chip's memory was thousands of loose facts,
many duplicated or superseded but still active; retrieval pulled 8 of them at a
time, stale ones beside their corrections. The 29 Nov review collated them into
topic parts (one current statement per line, each tagged {{date · fact
ids}}). Those parts are now living pages:

  seed(user)           pages from the review archive (once)
  index(user)          embed each page section (## heading + its lines)
  context(q, user)     the prompt's memory: the most relevant page sections, plus
                       only the facts saved since that page was last rebuilt
  consolidate(user)    nightly: fold facts saved / replaced / retired since each
                       page's build into it — one model call per touched page;
                       code checks every new fact is cited and no retired fact is
                       presented as current, else the page is left as it was.

Facts are never changed here; pages are a view over them. MEMORY_RETRIEVAL =
"pages" (config/routing_constants.py) turns pages on for users that have them.
"""
import json
import os
import re
import sqlite3
import sys
from datetime import datetime

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from chip_config import WORKSPACE  # noqa: E402

PAGES_ROOT = os.getenv("CHIP_MEMORY_PAGES_DIR") or f"{WORKSPACE}/data/memory/pages"
TAG = re.compile(r"\{\{\s*([0-9]{4}-[0-9]{2}-[0-9]{2})?\s*·?\s*([0-9,\s]*)\}\}")
META_SECTIONS = ("changed or resolved", "open questions", "suggest dropping")


def _dir(user):
    return os.path.join(PAGES_ROOT, user)


def _meta(user):
    p = os.path.join(_dir(user), "meta.json")
    return json.load(open(p)) if os.path.exists(p) else {"pages": {}}


def _save_meta(user, meta):
    os.makedirs(_dir(user), exist_ok=True)
    json.dump(meta, open(os.path.join(_dir(user), "meta.json"), "w"), indent=1)


def has_pages(user):
    return bool(_meta(user).get("pages"))


def pages(user):
    """{letter: markdown}"""
    out = {}
    for letter in sorted(_meta(user).get("pages", {})):
        p = os.path.join(_dir(user), f"{letter}.md")
        if os.path.exists(p):
            out[letter] = open(p, encoding="utf-8").read()
    return out


def seed(user, review_dir=None, built_at="2026-11-29T19:00:00"):
    """Pages from the review archive's parts. built_at = the review cut-off, so
    everything changed since (the admin's corrections included) is folded in by
    the first consolidate()."""
    from skills import memory_import
    src = os.path.join(review_dir or memory_import.REVIEW_DIR, "out")
    os.makedirs(_dir(user), exist_ok=True)
    meta = {"pages": {}}
    for f in sorted(os.listdir(src)):
        if re.fullmatch(r"[A-Z]\.md", f):
            md = open(os.path.join(src, f), encoding="utf-8").read()
            open(os.path.join(_dir(user), f), "w", encoding="utf-8").write(md)
            title = (re.match(r"#\s+(.+)", md) or [None, f[0]])[1]
            meta["pages"][f[0]] = {"title": str(title).strip(), "built_at": built_at}
    _save_meta(user, meta)
    return list(meta["pages"])


def page_ids(md, include_meta=False):
    ids, part = set(), None
    for line in md.splitlines():
        if line.startswith("### "):
            part = line[4:].strip().lower()
        elif line.startswith("## ") or line.startswith("# "):
            part = None
        if part and part.startswith(META_SECTIONS) and not include_meta:
            continue
        for m in TAG.finditer(line):
            ids |= {int(x) for x in re.findall(r"\d+", m.group(2) or "")}
    return ids


def sections(md, letter=""):
    """Retrievable sections: ## heading + its lines (tags turned into dates);
    the meta sections (changed, questions, dropping) are left out."""
    title = (re.match(r"#\s+(.+)", md) or [None, letter])[1]
    out, cur, lines, skip = [], None, [], False
    for line in md.splitlines() + ["## __end__"]:
        if line.startswith("## "):
            if cur and lines:
                out.append({"page": letter, "page_title": str(title).strip(), "section": cur,
                            "text": "\n".join(lines)})
            cur, lines, skip = line[3:].strip(), [], False
        elif line.startswith("### "):
            skip = line[4:].strip().lower().startswith(META_SECTIONS)
        elif cur and not skip and line.startswith("- "):
            d = TAG.search(line)
            text = TAG.sub("", line).rstrip()
            lines.append(text + (f" (as of {d.group(1)})" if d and d.group(1) else ""))
    return out


def lines(md, letter=""):
    """Each current statement on a page: {page, section, text (date kept), ids}."""
    out = []
    for sec in sections(md, letter):
        for ln in sec["text"].splitlines():
            out.append({"page": letter, "section": sec["section"], "text": ln[2:] if ln.startswith("- ") else ln})
    return out


def _db():
    from skills import memory_recall
    c = memory_recall._db()
    c.execute("CREATE TABLE IF NOT EXISTS page_sections (user TEXT, page TEXT, section TEXT, text TEXT, "
              "vec BLOB, built_at TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS page_lines (user TEXT, page TEXT, section TEXT, text TEXT, vec BLOB)")
    return c


def index(user, letters=None, embed=None):
    """(Re)embed the sections of the given pages (all by default)."""
    from skills import memory_recall
    embed = embed or memory_recall._embed
    ps = pages(user)
    letters = letters or list(ps)
    conn = _db()
    try:
        for letter in letters:
            secs = sections(ps.get(letter, ""), letter)
            conn.execute("DELETE FROM page_sections WHERE user=? AND page=?", (user, letter))
            if not secs:
                continue
            vecs = embed([f"{s['page_title']} › {s['section']}\n{s['text']}" for s in secs], "document", 300)
            now = datetime.now().isoformat(timespec="seconds")
            for s, v in zip(secs, vecs):
                conn.execute("INSERT INTO page_sections VALUES (?,?,?,?,?,?)",
                             (user, letter, s["section"], s["text"], v.astype("float16").tobytes(), now))
            conn.execute("DELETE FROM page_lines WHERE user=? AND page=?", (user, letter))
            lns = lines(ps.get(letter, ""), letter)
            for i in range(0, len(lns), 64):
                part = lns[i:i + 64]
                lv = embed([f"{x['section']}: {x['text']}" for x in part], "document", 300)
                for x, v in zip(part, lv):
                    conn.execute("INSERT INTO page_lines VALUES (?,?,?,?,?)",
                                 (user, letter, x["section"], x["text"], v.astype("float16").tobytes()))
        conn.commit()
    finally:
        conn.close()


def _built_floor(user):
    ps = _meta(user).get("pages", {})
    return min((p.get("built_at") or "") for p in ps.values()) if ps else ""


def _rank(rows, text_of, vec_of, query, qv, n=12, min_cos=0.3):
    from skills import memory_recall
    words, names = memory_recall._tokens(query)
    kw = []
    for i, r in enumerate(rows):
        t = text_of(r)
        tl = t.lower()
        sc = sum(tl.count(w.lower()) for w in words) + 2 * sum(t.count(nm) for nm in names)
        if sc:
            kw.append((i, sc))
    kw_rank = [i for i, _ in sorted(kw, key=lambda x: -x[1])][:n * 2]
    cos_rank = []
    if qv is not None and rows:
        M = np.vstack([np.frombuffer(vec_of(r), dtype="float16") for r in rows]).astype("float32")
        sims = M @ qv
        cos_rank = [int(i) for i in np.argsort(-sims)[:n * 2] if sims[i] > min_cos]
    score = {}
    for lst in (kw_rank, cos_rank):
        for rank, i in enumerate(lst):
            score[i] = score.get(i, 0.0) + 1.0 / (60 + rank)
    return [i for i, _ in sorted(score.items(), key=lambda kv: -kv[1])][:n]


def context(query, user, k_lines=12, k_facts=5, section_max=1500, timeout=3.0):
    """The memory a message gets: the best-matching consolidated statements
    from the pages (grouped under their section), the single best section in
    full when it is short, then only facts saved since the pages were rebuilt."""
    from skills import memory_recall
    conn = _db()
    try:
        meta = _meta(user).get("pages", {})
        try:
            qv = memory_recall._embed([query], "query", timeout)[0]
        except Exception:
            qv = None
        secs = conn.execute("SELECT page, section, text, vec FROM page_sections WHERE user=?", (user,)).fetchall()
        lns = conn.execute("SELECT page, section, text, vec FROM page_lines WHERE user=?", (user,)).fetchall()
        blocks, shown = [], set()
        top_sec = _rank(secs, lambda r: r[2], lambda r: r[3], query, qv, n=1)
        if top_sec and len(secs[top_sec[0]][2]) <= section_max:
            pg, sec, text = secs[top_sec[0]][:3]
            blocks.append(f"[{(meta.get(pg) or {}).get('title', pg)} › {sec}]\n{text}")
            shown |= {(pg, sec, ln[2:] if ln.startswith('- ') else ln) for ln in text.splitlines()}
        best = [lns[i] for i in _rank(lns, lambda r: f"{r[1]} {r[2]}", lambda r: r[3], query, qv, n=k_lines)]
        grouped = {}
        for pg, sec, text, _ in best:
            if (pg, sec, text) not in shown:
                grouped.setdefault((pg, sec), []).append(text)
        for (pg, sec), items in grouped.items():
            blocks.append(f"[{(meta.get(pg) or {}).get('title', pg)} › {sec}]\n" + "\n".join(f"- {t}" for t in items))
        floor = _built_floor(user)
        newer = []
        if floor:
            ids = memory_recall.hybrid_ids(query, user, k=30, timeout=timeout, conn=conn)
            if ids:
                q_ = ",".join("?" * len(ids))
                got = dict(conn.execute(f"SELECT id, content FROM facts WHERE id IN ({q_}) AND "
                                        f"(created_at > ? OR coalesce(updated_at,'') > ?)",
                                        ids + [floor, floor]).fetchall())
                newer = [got[i] for i in ids if i in got][:k_facts]
        out = []
        if blocks:
            out.append("FROM MEMORY PAGES (background from earlier conversations, not rules; newest date on each line):\n" + "\n\n".join(blocks))
        if newer:
            out.append("SAVED SINCE THE PAGES WERE LAST REBUILT (background, not rules):\n" + "\n".join(f"- {t}" for t in newer))
        return "\n\n".join(out)
    finally:
        conn.close()


# ─── nightly consolidation ────────────────────────────────────────────────────

def _changes(conn, user, built_at, cited=()):
    """(new active facts [(id, date, text)], retired [(id, old text, new id, new text)]).
    'New' includes facts made active again since the build that no page cites."""
    new = conn.execute("SELECT id, substr(created_at,1,10), content FROM facts WHERE user=? AND confirmed=1 AND "
                       "coalesce(status,'active')='active' AND created_at > ? ORDER BY id",
                       (user, built_at)).fetchall()
    back = conn.execute("SELECT id, substr(coalesce(updated_at, created_at),1,10), content FROM facts WHERE user=? "
                        "AND confirmed=1 AND coalesce(status,'active')='active' AND created_at <= ? AND "
                        "coalesce(updated_at,'') > ? ORDER BY id", (user, built_at, built_at)).fetchall()
    new += [b for b in back if b[0] not in set(cited)]
    gone = []
    # A fact retired as a RESTATEMENT (memory_dedupe, 21 Dec 2026) changed no meaning: code already swapped
    # its id for the keeper's on the pages, so it is not a change for the model to fold.
    restated = ""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='fact_history'").fetchone():
        restated = (" AND coalesce((SELECT h.change_type FROM fact_history h WHERE h.fact_id=facts.id "
                    "ORDER BY h.id DESC LIMIT 1), '') != 'restated'")
    for fid, old, status, sup in conn.execute(
            "SELECT id, content, status, superseded_by FROM facts WHERE user=? AND status IN ('superseded','archived') "
            "AND coalesce(updated_at,'') > ?" + restated, (user, built_at)).fetchall():
        nt = conn.execute("SELECT content FROM facts WHERE id=?", (sup,)).fetchone() if sup else None
        gone.append((fid, old, sup, nt[0] if nt else None))
    return new, gone


def _assign(conn, user, facts, embed=None):
    """New fact id -> page letter, by its nearest page section."""
    from skills import memory_recall
    embed = embed or memory_recall._embed
    rows = conn.execute("SELECT page, vec FROM page_sections WHERE user=?", (user,)).fetchall()
    if not rows or not facts:
        return {}
    M = np.vstack([np.frombuffer(r[1], dtype="float16") for r in rows]).astype("float32")
    V = embed([t for _, _, t in facts], "query", 120)
    best = np.argmax(V @ M.T, axis=1)
    return {facts[i][0]: rows[int(b)][0] for i, b in enumerate(best)}


PAGE_PROMPT = """You maintain one page of a person's long-term memory. Each statement line ends with a tag
{{YYYY-MM-DD · id, id}}: the newest date behind it and the stored fact ids it stands for. The page is shown
with line numbers (L12).

Return ONLY edits that apply the changes below:
- REPLACED or RETIRED facts: for each line citing the old id, "edit" it so it no longer says what the old
  fact said (use the replacement when given) and swap the old id for the new id in its tag (or drop the old
  id); "delete" a line whose only support is gone. Add one "changed" line per such change: "- <old> →
  <now> {{date · old id}}".
- NEW facts: "add" each after the most fitting line (or "edit" a line that already says the same thing to
  cite it). Every new id must end up in a tag.
- "delete" an open question the changes answer.
Change nothing else. Copy every untouched word exactly; edited lines keep the "- " start and end with a tag.
Add nothing that is not in the page or the changes. Keep each fact's weight as it was said: a couple of tries
or a passing reaction stays an impression ("found two trail runs dull"), never a rule ("trail
runs are poor fits") unless the fact itself says the person set it as one."""

OPS_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["ops"], "properties": {
    "ops": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                       "required": ["op", "line", "text"], "properties": {
                                           "op": {"type": "string", "enum": ["edit", "delete", "add", "changed"]},
                                           "line": {"type": "integer"},
                                           "text": {"type": "string"}}}}}}


def apply_ops(md, ops):
    """Apply line edits by original line number; untouched lines stay exactly
    as they were. 'changed' lines go under '### Changed or resolved' (created
    before '### Open questions' if missing). Returns (new_md, errors)."""
    src = md.splitlines()
    errs, edits, deletes, adds, changed = [], {}, set(), {}, []
    for o in ops:
        op, n, text = o.get("op"), int(o.get("line") or 0), (o.get("text") or "").rstrip()
        if op in ("edit", "delete", "add") and not (1 <= n <= len(src)):
            errs.append(f"{op}: no line L{n}")
            continue
        if op in ("edit", "add", "changed") and not (text.startswith("- ") and TAG.search(text)):
            errs.append(f"{op} L{n}: lines must start with '- ' and end with a {{{{date · ids}}}} tag")
            continue
        if op == "edit":
            edits[n] = text
        elif op == "delete":
            deletes.add(n)
        elif op == "add":
            adds.setdefault(n, []).append(text)
        elif op == "changed":
            changed.append(text)
    out = []
    for i, line in enumerate(src, 1):
        if i not in deletes:
            out.append(edits.get(i, line))
        out += adds.get(i, [])
    if changed:
        heads = [i for i, l in enumerate(out) if l.strip().lower().startswith("### changed or resolved")]
        if heads:
            j = heads[0] + 1
            while j < len(out) and not out[j].startswith("#"):
                j += 1
            while j > heads[0] + 1 and not out[j - 1].strip():
                j -= 1
            out[j:j] = changed
        else:
            q = [i for i, l in enumerate(out) if l.strip().lower().startswith("### open questions")]
            at = q[0] if q else len(out)
            out[at:at] = ["", "### Changed or resolved"] + changed + [""]
    return "\n".join(out) + "\n", errs


def _check(md, letter, must_cite, retired):
    errs = []
    if not md.lstrip().startswith("# "):
        errs.append("the page must start with its '# ' title line")
    live = page_ids(md)
    missing = sorted(set(must_cite) - page_ids(md, include_meta=True))
    if missing:
        errs.append(f"new fact ids not cited: {missing}")
    stale = sorted(set(retired) & live)
    if stale:
        errs.append(f"retired ids still cited as current: {stale}")
    return errs


def swap_ids(user, mapping, reindex=True, embed=None):
    """Code's own edit for RESTATED facts (memory_dedupe, 21 Dec 2026): in live lines' tags, each
    retired id becomes its keeper's id (once per tag). Meaning is unchanged, so no model call; the
    meta sections keep their ids (a 'changed' line names the old fact on purpose). Returns the letters
    of the pages changed."""
    mapping = {int(k): int(v) for k, v in mapping.items()}
    if not mapping or not has_pages(user):
        return []
    changed = []
    for letter, md in pages(user).items():
        out, part = [], None
        for line in md.splitlines():
            if line.startswith("### "):
                part = line[4:].strip().lower()
            elif line.startswith("## ") or line.startswith("# "):
                part = None
            if part and part.startswith(META_SECTIONS):
                out.append(line)
                continue

            def swap(m):
                ids = [int(x) for x in re.findall(r"\d+", m.group(2) or "")]
                if not set(ids) & set(mapping):
                    return m.group(0)
                new = []
                for x in ids:
                    if mapping.get(x, x) not in new:
                        new.append(mapping.get(x, x))
                return "{{" + (m.group(1) or "") + (" · " + ", ".join(map(str, new)) if new else "") + "}}"
            out.append(TAG.sub(swap, line))
        text = "\n".join(out) + ("\n" if md.endswith("\n") else "")
        if text != md:
            with open(os.path.join(_dir(user), f"{letter}.md"), "w") as f:
                f.write(text)
            changed.append(letter)
    if changed and reindex:
        index(user, changed, embed=embed)
    return changed


def retire_ids(md, retired):
    """Code's own edit for a retired id the model left live (20 Dec 2026: a page
    failed several nights running on one such id): drop the id from live lines'
    tags; a line left with no id moves under '### Changed or resolved'."""
    retired = {int(x) for x in retired}
    out, moved, part = [], [], None
    for line in md.splitlines():
        if line.startswith("### "):
            part = line[4:].strip().lower()
        elif line.startswith("## ") or line.startswith("# "):
            part = None
        live = not (part and part.startswith(META_SECTIONS))
        ids = [int(x) for m in TAG.finditer(line) for x in re.findall(r"\d+", m.group(2) or "")]
        if not live or not (set(ids) & retired):
            out.append(line)
            continue
        def keep(m):
            left = [x for x in re.findall(r"\d+", m.group(2) or "") if int(x) not in retired]
            return "{{" + (m.group(1) or "") + (" · " + ", ".join(left) if left else "") + "}}"
        if set(ids) - retired:
            out.append(TAG.sub(keep, line))
        else:
            moved.append(line)
    if moved:
        heads = [i for i, l in enumerate(out) if l.strip().lower().startswith("### changed or resolved")]
        if heads:
            j = heads[0] + 1
            while j < len(out) and not out[j].startswith("#"):
                j += 1
            while j > heads[0] + 1 and not out[j - 1].strip():
                j -= 1
            out[j:j] = moved
        else:
            q = [i for i, l in enumerate(out) if l.strip().lower().startswith("### open questions")]
            at = q[0] if q else len(out)
            out[at:at] = ["", "### Changed or resolved"] + moved + [""]
    return "\n".join(out) + "\n"


def _leave_to_herd_book(page_meta, facts, report):
    """3 Dec 2026 (Phase 4): on the herd page only, a new fact that is one
    animal's record (weight, treatment, move, sale...) and that the herd book
    already holds is not written to the page: the page keeps the narrative, the
    table the roster. An empty book holds nothing, so nothing is left out until
    the admin's seed is loaded. Any error keeps the old behaviour."""
    if not facts or not re.search(r"\bherd\b", str(page_meta.get("title", "")), re.I):
        return facts
    try:
        from skills.herd import store
        held = store.owned_facts(facts)
    except Exception:
        return facts
    if held:
        report.setdefault("herd_book", []).extend(sorted(held))
    return [f for f in facts if f[0] not in held]


def consolidate(user, call=None, embed=None, model=None, now=None):
    """Fold changes since each page's build into it, as line edits applied by
    code. `call(prompt) -> {"ops": [...]}`. Returns a summary dict."""
    meta = _meta(user)
    if not meta.get("pages"):
        return {"pages": 0, "note": "no pages"}
    conn = _db()
    report = {"updated": [], "unchanged": [], "failed": []}
    try:
        floor = _built_floor(user)
        ps = pages(user)
        cited_all = set().union(*(page_ids(m) for m in ps.values())) if ps else set()
        new, gone = _changes(conn, user, floor, cited_all)
        # a replacement goes where its old fact was, when a page cites the old fact (21 Dec 2026: else it
        # is placed as new; a replacement for a fact no page cited had been dropped from every page)
        replacing = {g[2] for g in gone if g[2] and g[0] in cited_all}
        new = [f for f in new if f[0] not in replacing]
        assign = _assign(conn, user, new, embed)
        stamp = (now or datetime.now()).isoformat(timespec="seconds")
        for letter, md in ps.items():
            cited = page_ids(md)
            mine_new = [f for f in new if assign.get(f[0]) == letter and f[0] not in cited]
            mine_new = _leave_to_herd_book(meta["pages"][letter], mine_new, report)
            mine_gone = [g for g in gone if g[0] in cited]
            if not mine_new and not mine_gone:
                report["unchanged"].append(letter)
                meta["pages"][letter]["built_at"] = stamp
                continue
            changes = []
            for fid, old, sup, nt in mine_gone:
                changes.append(f"REPLACED #{fid}: was '{old}' → now #{sup}: '{nt}'" if sup and nt
                               else f"RETIRED #{fid}: '{old}' (no longer true or not worth keeping)")
            for fid, d, t in mine_new:
                changes.append(f"NEW #{fid} ({d}): {t}")
            must = [f[0] for f in mine_new] + [g[2] for g in mine_gone if g[2]]
            retired = [g[0] for g in mine_gone]
            numbered = "\n".join(f"L{i}| {l}" for i, l in enumerate(md.splitlines(), 1))
            prompt = f"{PAGE_PROMPT}\n\nCHANGES\n" + "\n".join(changes) + f"\n\nPAGE\n{numbered}"
            out, errs = None, []
            for attempt in (1, 2):
                res = call(prompt) if call else _model(prompt, model)
                text, errs = apply_ops(md, res.get("ops", []))
                errs += _check(text, letter, must, retired)
                if not errs:
                    out = text
                    break
                prompt += "\n\nYour last edits broke these rules; send the full corrected set of edits:\n- " + \
                    "\n- ".join(errs)
            if out is None and errs and all(e.startswith("retired ids still cited") for e in errs):
                fixed = retire_ids(text, retired)
                if not _check(fixed, letter, must, retired):
                    out = fixed
                    report.setdefault("code_retired", []).append(letter)
            if out is None:
                report["failed"].append((letter, errs))
                continue
            open(os.path.join(_dir(user), f"{letter}.md"), "w", encoding="utf-8").write(out)
            meta["pages"][letter]["built_at"] = stamp
            report["updated"].append((letter, len(mine_new), len(mine_gone)))
        _save_meta(user, meta)
    finally:
        conn.close()
    if report["updated"]:
        index(user, [u[0] for u in report["updated"]], embed)
    return report


def _model(prompt, model=None):
    """One page's edit ops. 21 Dec 2026: page consolidation is a
    non-conversational memory write, so it runs on Gemini Helium at the 75%
    thinking level (was Claude Sonnet, effort medium). A Claude model name
    passed in still goes to Claude."""
    from skills import llm
    m = model or llm.GHELIUM
    if m.startswith("claude"):
        return llm.claude_json(prompt, OPS_SCHEMA, model=m, effort="medium", max_tokens=16000)
    return llm.gemini_json(prompt, OPS_SCHEMA, model=m, thinking=llm.G_REASON, timeout=300)
