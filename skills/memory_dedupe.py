"""
skills/memory_dedupe.py — the nightly memory cleanup (21 Dec 2026)
==================================================================
Semantic dedupe and page consolidation run as one nightly event on Gemini Helium inside the
dream cycle. Until then the only nightly dedupe
was memory_maint's word-for-word one (0 a night: copies come reworded), and the 02:40 page
consolidation condensed facts into pages without ever retiring one. A one-time pass on 21 Dec found
about a third of the look-alike facts safe to retire.

nightly() is ONE event inside dream_cycle.py:
  1. embed facts with no vector yet (memory_recall.backfill)
  2. dedupe: facts saved or changed since the last run (a high-water mark), each judged against ITS
     OWN neighbours at cos >= GROUP_MIN, not a chained component (on 21 Dec chains ran to dozens of
     distinct entries), by Gemini Helium at the 75% thinking level: keep | same | outdated
  3. code around the model: 'by' must be another fact of the same person, active, in the same group;
     outdated only by a NEWER fact; chains collapse and a cycle keeps; a restatement that might drop a
     detail (a number, a name or title, or much longer than its keeper) is HELD: kept, logged
  4. apply, after a backup: restated -> superseded_by the keeper, fact_history 'restated', and the
     topic pages' tags swapped by code (memory_pages.swap_ids; meaning unchanged, so the page pass
     skips them); outdated -> superseded, fact_history 'supersede'
  5. topic pages: memory_pages.consolidate for each person who has pages (Helium), which folds the
     night's outdated facts and new facts in
Returns one line for the dream cycle's report. A page failing PAGE_ALERT nights running says so there.
"""
import json
import os
import re
import sqlite3
from datetime import datetime

import numpy as np

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.getenv("CHIP_DEDUPE_STATE") or os.path.join(_ROOT, "data", "memory", "dedupe_state.json")
LOG = os.getenv("CHIP_DEDUPE_LOG") or os.path.join(_ROOT, "data", "memory", "dedupe_log.jsonl")
BACKUPS = os.getenv("CHIP_DEDUPE_BACKUPS") or os.path.join(_ROOT, "data", "memory", "backups", "dedupe")
KEEP_BACKUPS = 14
START = "2026-12-21T13:40:00"   # the 21 Dec one-time pass judged every fact saved before this
GROUP_MIN = 0.90                # nomic cosine: the 21 Dec pass's look-alike floor
GROUP_MAX = 8                   # a fact and its 7 nearest look-alikes
GROUP_CAP = 20                  # overlapping groups merge; the newest 20 are kept
CALL_CHARS = 9000               # facts' text per model call
PAGE_ALERT = 3
BY = "memory_dedupe"

SCHEMA = {"type": "object", "properties": {"facts": {"type": "array", "items": {
    "type": "object", "properties": {
        "id": {"type": "integer"},
        "verdict": {"type": "string", "enum": ["keep", "same", "outdated"]},
        "by": {"type": "integer"},
        "why": {"type": "string"}},
    "required": ["id", "verdict", "by", "why"]}}}, "required": ["facts"]}

PROMPT = """You are cleaning up a personal assistant's long-term memory about {name}. Each GROUP below holds saved
facts that look alike. Decide, for EVERY fact shown, one of:
- keep: it says something no other fact in its group says. A different person, animal, item, course, book,
  month, date or amount is a different fact, however alike the wording. by = 0.
- same: another fact in the SAME group already says all of this (in other words, or with more detail), so
  nothing worth keeping is lost by retiring it. by = the id of that fuller fact. Of two equal copies, retire the
  older (lower id) one.
- outdated: a newer fact in the same group shows this one is no longer true (a plan that was decided, a status
  that changed, a corrected detail). by = the id of the newer fact.
Never point "by" at a fact you also mark same or outdated. When unsure, keep. why = a few words.

{groups}"""


# ─── state ────────────────────────────────────────────────────────────────────

def _state():
    try:
        return json.load(open(STATE))
    except (OSError, ValueError):
        return {}


def _save_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, STATE)


def _log(rows):
    if not rows:
        return
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


# ─── groups ───────────────────────────────────────────────────────────────────

def users(conn):
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT user FROM facts WHERE user IS NOT NULL AND user!='' AND confirmed=1 AND "
        "coalesce(status,'active')='active' ORDER BY user")]


def _local(ts):
    """facts.updated_at defaults to SQLite's CURRENT_TIMESTAMP (UTC, 'YYYY-MM-DD HH:MM:SS'); created_at and
    the mark are local isoformat. A UTC value is turned into local isoformat so the two compare."""
    ts = str(ts or "")
    if len(ts) >= 19 and ts[10] == " ":
        try:
            from datetime import timezone
            return (datetime.fromisoformat(ts[:19]).replace(tzinfo=timezone.utc).astimezone()
                    .replace(tzinfo=None).isoformat(timespec="seconds"))
        except ValueError:
            return ts.replace(" ", "T", 1)
    return ts


def groups(conn, user, since):
    """[[(id, created_at, text), ...]] for the facts saved or changed since `since`: each with its own
    neighbours at >= GROUP_MIN; groups that share a fact are merged (newest GROUP_CAP kept)."""
    rows = conn.execute(
        "SELECT f.id, coalesce(f.created_at,''), f.content, coalesce(f.updated_at,''), e.vec FROM facts f "
        "JOIN fact_embeddings e ON e.fact_id=f.id WHERE f.user=? AND f.confirmed=1 AND "
        "coalesce(f.status,'active')='active' ORDER BY f.id", (user,)).fetchall()
    fresh = [i for i, r in enumerate(rows) if r[1] > since or _local(r[3]) > since]
    if not fresh or len(rows) < 2:
        return []
    M = np.vstack([np.frombuffer(r[4], dtype="float16").astype("float32") for r in rows])
    M /= np.linalg.norm(M, axis=1, keepdims=True) + 1e-9
    merged = []
    for i in fresh:
        sims = M @ M[i]
        near = [int(j) for j in np.argsort(-sims) if j != i and sims[j] >= GROUP_MIN][:GROUP_MAX - 1]
        if not near:
            continue
        g = {i, *near}
        for m in [m for m in merged if m & g]:
            g |= m
            merged.remove(m)
        merged.append(g)
    return [[(rows[j][0], rows[j][1], rows[j][2]) for j in sorted(g)[-GROUP_CAP:]] for g in merged]


# ─── the model, and code around it ────────────────────────────────────────────

def _batches(gs):
    out, cur, size = [], [], 0
    for g in gs:
        c = sum(len(t) for _, _, t in g)
        if cur and size + c > CALL_CHARS:
            out.append(cur)
            cur, size = [], 0
        cur.append(g)
        size += c
    if cur:
        out.append(cur)
    return out


def _model(prompt):
    from skills import llm
    return llm.gemini_json(prompt, SCHEMA, model=llm.GHELIUM, thinking=llm.G_REASON, timeout=240)


def resolve(batch, data):
    """{id: (verdict, by, why)} from one reply, checked by code."""
    gid = {fid: n for n, g in enumerate(batch) for fid, _, _ in g}
    res = {}
    for v in (data or {}).get("facts") or []:
        try:
            fid, by = int(v["id"]), int(v.get("by") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        verdict = v.get("verdict") if v.get("verdict") in ("same", "outdated") else "keep"
        if fid not in gid:
            continue
        if verdict != "keep" and (by == fid or gid.get(by) != gid[fid]):
            verdict, by = "keep", 0                 # only another fact in the same group
        if verdict == "outdated" and by < fid:
            verdict, by = "keep", 0                 # outdated only by a newer fact
        res[fid] = (verdict, by if verdict != "keep" else 0, str(v.get("why", ""))[:120])
    for fid in gid:                                 # a retired fact's keeper must itself be kept
        seen = {fid}
        while res.get(fid, ("keep",))[0] != "keep":
            by = res[fid][1]
            if res.get(by, ("keep",))[0] == "keep":
                break
            nxt = res[by][1]
            seen.add(by)
            if nxt in seen:                         # a cycle: keep this one (seen grows, so this ends)
                res[fid] = ("keep", 0, "cycle")
                break
            res[fid] = (res[fid][0], nxt, res[fid][2])
    return res


def judge(user, gs, model=None, log=print):
    """{id: (verdict, by, why)} over all groups. Raises if a call fails twice."""
    out = {}
    for batch in _batches(gs):
        text = "\n\n".join("GROUP {}:\n".format(n) + "\n".join(f"#{fid} ({str(ts)[:10]}): {t}" for fid, ts, t in g)
                           for n, g in enumerate(batch, 1))
        prompt = PROMPT.format(name=user.capitalize(), groups=text)
        for attempt in (1, 2):
            try:
                out.update(resolve(batch, (model or _model)(prompt)))
                break
            except Exception as e:
                if attempt == 2:
                    raise
                log(f"  dedupe call failed once ({type(e).__name__}: {e}); retrying")
    return out


_MONTHS = set("january february march april may june july august september october november december jan feb "
              "mar apr jun jul aug sep sept oct nov dec monday tuesday wednesday thursday friday saturday "
              "sunday".split())
_YEARS = re.compile(r"^(19|20)\d\d$")


def _words(t):
    return set(re.findall(r"[a-z0-9]+", t.lower()))


def _names(t):
    """Capitalised words after the first word, and quoted strings: titles, names, places."""
    out = set()
    for w in re.findall(r"[A-Za-z][A-Za-z0-9'’-]*", t)[1:]:
        if w[0].isupper() and len(w) > 2:
            w = re.sub(r"['’]s$", "", w).lower().strip("'’")
            if w not in _MONTHS:
                out |= set(re.findall(r"[a-z0-9]+", w))
    for q in re.findall(r'["“]([^"”]{2,60})["”]', t):
        out |= _words(q)
    return out


def _numbers(t):
    return {n for n in re.findall(r"\d+(?:[.,]\d+)?", t) if not _YEARS.match(n)}


def hold_reason(retired, keeper):
    """Why a restatement might lose a detail ('' = safe to retire)."""
    if _numbers(retired) - _numbers(keeper):
        return "numbers"
    if _names(retired) - _words(keeper):
        return "names"
    if len(retired) > 1.25 * len(keeper) and len(retired) - len(keeper) > 40:
        return "longer"
    return ""


def review(conn, user, gs, verdicts):
    """(plan [(id, verdict, by, why)], held [(id, by, reason)]): verdicts that pass every check."""
    text = {fid: t for g in gs for fid, _, t in g}
    plan, held = [], []
    for fid, (verdict, by, why) in sorted(verdicts.items()):
        if verdict == "keep":
            continue
        if verdict == "same":
            reason = hold_reason(text[fid], text[by])
            if reason:
                held.append((fid, by, reason))
                continue
        plan.append((fid, verdict, by, why))
    ids = {p[0] for p in plan} | {p[2] for p in plan}
    live = {r[0] for r in conn.execute(
        "SELECT id FROM facts WHERE user=? AND confirmed=1 AND coalesce(status,'active')='active' AND id IN (%s)"
        % ",".join("?" * len(ids)), [user, *ids])} if ids else set()
    keepers = {p[2] for p in plan}
    plan = [p for p in plan if p[0] in live and p[2] in live and p[0] not in keepers]
    return plan, held


# ─── apply ────────────────────────────────────────────────────────────────────

def backup(conn, now=None):
    os.makedirs(BACKUPS, exist_ok=True)
    path = os.path.join(BACKUPS, f"chip_context.db.bak_{(now or datetime.now()).strftime('%Y%m%d_%H%M%S')}")
    b = sqlite3.connect(path)
    conn.backup(b)
    b.close()
    olds = sorted(f for f in os.listdir(BACKUPS) if f.startswith("chip_context.db.bak_"))
    for f in olds[:-KEEP_BACKUPS]:
        os.remove(os.path.join(BACKUPS, f))
    return path


def apply(conn, user, plan, now=None, embed=None):
    """Retire the plan's facts; swap restated ids on the pages. Returns (restated, outdated, pages)."""
    from skills import memory_pages
    stamp = (now or datetime.now()).isoformat(timespec="seconds")
    text = dict(conn.execute("SELECT id, content FROM facts WHERE id IN (%s)" % ",".join("?" * len(plan)),
                             [p[0] for p in plan]).fetchall()) if plan else {}
    swap, n_out = {}, 0
    for fid, verdict, by, why in plan:
        cur = conn.execute("UPDATE facts SET status='superseded', superseded_by=?, updated_at=? WHERE id=? AND "
                           "user=? AND coalesce(status,'active')='active'", (by, stamp, fid, user))
        if not cur.rowcount:
            continue
        kind = "restated" if verdict == "same" else "supersede"
        conn.execute("INSERT INTO fact_history (fact_id, old_content, new_content, changed_at, change_type, "
                     "changed_by) VALUES (?,?,?,?,?,?)",
                     (fid, text.get(fid, ""), f"{'Restated by' if kind == 'restated' else 'Outdated by'} #{by}: {why}",
                      stamp, kind, BY))
        if kind == "restated":
            swap[fid] = by
        else:
            n_out += 1
    conn.commit()
    letters = memory_pages.swap_ids(user, swap, embed=embed) if swap else []
    return len(swap), n_out, letters


# ─── the nightly event ────────────────────────────────────────────────────────

def _ensure_history(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS fact_history (id INTEGER PRIMARY KEY AUTOINCREMENT, fact_id INTEGER, "
                 "old_content TEXT, new_content TEXT, changed_at TEXT, change_type TEXT, "
                 "changed_by TEXT DEFAULT 'dream_cycle')")


def dedupe(conn, now=None, model=None, embed=None, log=print):
    """One pass over facts saved since the last run. Returns a summary dict; the high-water mark moves
    only when every person's pass finished."""
    now = now or datetime.now()
    st = _state()
    since = st.get("since") or START
    _ensure_history(conn)
    out = {"restated": 0, "outdated": 0, "held": 0, "groups": 0, "pages": set(), "backup": None}
    rows = []
    for user in users(conn):
        gs = groups(conn, user, since)
        if not gs:
            continue
        out["groups"] += len(gs)
        plan, held = review(conn, user, gs, judge(user, gs, model, log))
        out["held"] += len(held)
        stamp = now.isoformat(timespec="seconds")
        rows += [{"ts": stamp, "user": user, "id": f, "by": b, "held": r} for f, b, r in held]
        if plan:
            if not out["backup"]:
                out["backup"] = backup(conn, now)
            r, o, letters = apply(conn, user, plan, now, embed)
            out["restated"] += r
            out["outdated"] += o
            out["pages"] |= {f"{user}:{x}" for x in letters}
            rows += [{"ts": stamp, "user": user, "id": f, "verdict": v, "by": b, "why": w} for f, v, b, w in plan]
        log(f"  {user}: {len(gs)} group(s), {len(plan)} retired, {len(held)} held")
    _log(rows)
    st["since"] = now.isoformat(timespec="seconds")
    _save_state(st)
    return out


def nightly(now=None, model=None, page_call=None, embed=None, log=print):
    """The dream cycle's memory step: embed, dedupe, then the topic pages. Returns (line, failed)."""
    from skills import memory_pages, memory_recall
    now = now or datetime.now()
    bits, failed = [], False
    try:
        n = memory_recall.backfill()
        if n:
            log(f"  embedded {n} fact(s)")
    except Exception as e:
        log(f"  embedding failed ({type(e).__name__}: {e})")
    conn = memory_recall._db()
    try:
        try:
            d = dedupe(conn, now, model, embed, log)
            if d["restated"] or d["outdated"]:
                bits.append(f"{d['restated'] + d['outdated']} fact(s) retired ({d['restated']} restated, "
                            f"{d['outdated']} outdated)")
            else:
                bits.append("no duplicate facts")
            if d["held"]:
                bits.append(f"{d['held']} look-alike(s) kept (might lose a detail)")
        except Exception as e:
            failed = True
            bits.append(f"dedupe FAILED ({type(e).__name__}: {str(e)[:80]}); tomorrow retries the same facts")
        names = users(conn)
    finally:
        conn.close()
    st = _state()
    streak = st.setdefault("page_fail", {})
    updated, broke = [], []
    for user in names:
        if not memory_pages.has_pages(user):
            continue
        try:
            r = memory_pages.consolidate(user, call=page_call, embed=embed, now=now)
            log(f"  pages {user}: {json.dumps(r, default=str)}")
            bad = [x[0] if isinstance(x, (list, tuple)) else str(x) for x in r.get("failed") or []]
        except Exception as e:
            log(f"  pages {user} failed ({type(e).__name__}: {e})")
            r, bad = {}, ["all"]
        updated += [f"{x[0] if isinstance(x, (list, tuple)) else x}" for x in r.get("updated") or []]
        for letter in list(streak.get(user, {})):
            if letter not in bad:
                streak[user].pop(letter)
        for letter in bad:
            streak.setdefault(user, {})[letter] = streak.get(user, {}).get(letter, 0) + 1
            n = streak[user][letter]
            broke.append(f"{user} page {letter} failed" + (f" ({n} nights running: needs a look)"
                                                           if n >= PAGE_ALERT else " (left as it was)"))
    _save_state(st)
    if updated:
        bits.append(f"pages {', '.join(updated)} updated")
    if broke:
        failed = True
        bits += broke
    return "🧠 Memory: " + "; ".join(bits), failed
