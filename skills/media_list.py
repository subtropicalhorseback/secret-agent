"""
skills/media_list.py — the shared media catalog (27 Dec 2026)
=============================================================
Books, movies and TV work like the wine list: who entered each row is tracked, a title is shared, and each person's rating and notes stay their own.

chip_media.db keeps one row per person per title (user = who submitted it, as it always has). A
title is the group of rows with the same type and normalized title (and season for TV); rows split
when both name a creator and they differ, or both give a year more than one apart (remakes). Either
adult fixes a title's shared fields (title, creator, year, genre, season) across its rows; a person
rates, notes or takes back only their own row. A missing row means "hasn't said". Every change goes
in media_changes; nothing is deleted (removed rows are skipped by every reader).

log_media and search_media are unchanged for everyone (the child keeps them); this tool is for the
people in config/lists.yaml, with the wine list's write gate (skills/wine_list.gate).
"""
import asyncio
import json
import re
from datetime import datetime

from skills import media_review as MR
from skills import wine_list as WL

TYPES = ["book", "movie", "tv"]
FIELDS = ("title", "creator", "year_released", "genre", "season")
TAINT_OK = {"rate"}
COLS = ("id, user, media_type, title, creator, rating, notes, genre, year_released, season, date_reviewed, "
        "source, created_at, changed_by, changed_at, removed_by, removed_at")


class MediaError(ValueError):
    pass


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _rows(con, where="removed_at IS NULL", params=()):
    cur = con.execute(f"SELECT {COLS} FROM media_reviews WHERE {where} ORDER BY id", params)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


# ─── titles (groups of rows) ──────────────────────────────────────────────────

def norm_title(t):
    s = WL._norm(t)
    s = re.sub(r"^(the|a|an)\s+", "", s)
    return s


def _season(r):
    return WL._norm(str(r.get("season") or "")) if r.get("media_type") == "tv" else ""


def _compatible(a, b):
    ca, cb = WL._norm(a.get("creator") or ""), WL._norm(b.get("creator") or "")
    if ca and cb and ca != cb:
        return False
    ya, yb = a.get("year_released"), b.get("year_released")
    if ya and yb and abs(int(ya) - int(yb)) > 1:
        return False
    return True


def groups(rows):
    """[[row, ...], ...]: rows of one title, by type + normalized title (+ season for TV), split where
    creators or years disagree."""
    by_key = {}
    for r in rows:
        by_key.setdefault((r["media_type"], norm_title(r["title"]), _season(r)), []).append(r)
    out = []
    for key, rs in by_key.items():
        clusters = []
        for r in rs:
            for cl in clusters:
                if all(_compatible(r, x) for x in cl):
                    cl.append(r)
                    break
            else:
                clusters.append([r])
        out += clusters
    return out


def group_of(con, ref, media_type=None):
    """The rows of one title, from '#12', '12' or title words (+ type)."""
    ref = str(ref or "").strip()
    if not ref:
        raise MediaError("say which title (its # number or its title)")
    every = groups(_rows(con))
    m = re.fullmatch(r"#?(\d+)", ref)
    if m:
        rid = int(m.group(1))
        for g in every:
            if any(r["id"] == rid for r in g):
                return g
        raise MediaError(f"there is no #{rid} in the catalog")
    nt = norm_title(ref)
    cands = [g for g in every if norm_title(g[0]["title"]) == nt and (not media_type or g[0]["media_type"] == media_type)]
    if not cands:
        q = set(WL._tokens(ref))
        cands = [g for g in every if q and q <= set(WL._tokens(g[0]["title"]))
                 and (not media_type or g[0]["media_type"] == media_type)]
    if not cands:
        raise MediaError(f"no title in the catalog matches {ref!r}")
    if len(cands) > 1:
        raise MediaError("several titles match: " + "; ".join(head(g) for g in cands[:6]) + ". Say which (# number)")
    return cands[0]


def gid(g):
    return min(r["id"] for r in g)


def _shared(g):
    """The title's shared fields: the first row that has each."""
    out = {}
    for f in FIELDS:
        for r in sorted(g, key=lambda x: x["id"]):
            if r.get(f) not in (None, ""):
                out[f] = r[f]
                break
    return out


def head(g):
    s = _shared(g)
    t = f"#{gid(g)} [{g[0]['media_type'].upper()}] {s.get('title') or g[0]['title']}"
    if s.get("season"):
        t += f" (season {s['season']})"
    if s.get("creator"):
        t += f" by {s['creator']}"
    if s.get("year_released"):
        t += f" ({s['year_released']})"
    return t


def _opinion(r):
    bits = []
    if r.get("rating") is not None:
        bits.append(f"{r['rating']:g}/10")
    if r.get("notes"):
        bits.append(f"\"{r['notes']}\"")
    if r.get("date_reviewed"):
        bits.append(f"({r['date_reviewed']})")
    return " ".join(bits) or "logged, no rating"


def show(con, a):
    g = group_of(con, a.get("item") or a.get("title"), a.get("media_type"))
    s = _shared(g)
    out = [head(g)]
    if s.get("genre"):
        out.append(f"genre: {s['genre']}")
    ppl = WL.people() or sorted({r["user"] for r in g})
    for p in ppl:
        mine = [r for r in g if r["user"] == p]
        if mine:
            out.append(f"{WL.display(p)} (#{mine[0]['id']}, entered by them): {_opinion(mine[0])}")
        else:
            out.append(f"{WL.display(p)} hasn't said.")
    for r in g:
        if r["user"] not in ppl:
            out.append(f"{WL.display(r['user'])} (#{r['id']}): {_opinion(r)}")
    return "\n".join(out)


def compare(con, a):
    ppl = WL.people()
    if len(ppl) < 2:
        return "Compare needs two people in the lists config."
    p1, p2 = ppl[0], ppl[1]
    n1, n2 = WL.display(p1), WL.display(p2)
    mt = a.get("media_type") if a.get("media_type") in TYPES else None
    q = set(WL._tokens(a.get("text") or ""))
    both, differ, only1, only2 = [], [], [], []
    for g in groups(_rows(con)):
        if mt and g[0]["media_type"] != mt:
            continue
        if q and not (q & set(WL._tokens(f"{g[0]['title']} {_shared(g).get('creator') or ''}"))):
            continue
        r1 = next((r for r in g if r["user"] == p1), None)
        r2 = next((r for r in g if r["user"] == p2), None)
        if r1 and r2:
            line = f"{head(g)}: {n1} {_opinion(r1)}; {n2} {_opinion(r2)}"
            if r1.get("rating") is not None and r2.get("rating") is not None and abs(r1["rating"] - r2["rating"]) >= 3:
                differ.append(line)
            else:
                both.append(line)
        elif r1:
            only1.append((r1, g))
        elif r2:
            only2.append((r2, g))

    def top(items, n=15):
        items = sorted(items, key=lambda x: (x[0].get("rating") or -1, x[0]["id"]), reverse=True)
        lines = [f"{head(g)}: {_opinion(r)}" for r, g in items[:n]]
        more = f"\n  ...and {len(items) - n} more" if len(items) > n else ""
        return "\n  ".join(lines) + more
    out = ["Titles (a missing entry means they haven't said, not that they liked or disliked it):"]
    if both:
        out.append(f"both logged ({len(both)}):\n  " + "\n  ".join(both[:40]))
    if differ:
        out.append(f"ratings 3+ apart ({len(differ)}):\n  " + "\n  ".join(differ[:40]))
    if only1:
        out.append(f"only {n1} ({len(only1)}; {n2} hasn't said), highest rated first:\n  " + top(only1))
    if only2:
        out.append(f"only {n2} ({len(only2)}; {n1} hasn't said), highest rated first:\n  " + top(only2))
    return "\n".join(out) if len(out) > 1 else "Nothing in the catalog matches."


# ─── writes ───────────────────────────────────────────────────────────────────

def _log(con, person, rid, action, before, after, words):
    con.execute("INSERT INTO media_changes (at, person, row, action, before, after, words) VALUES (?,?,?,?,?,?,?)",
                (_now(), person, rid, action, json.dumps(before, default=str) if before else None,
                 json.dumps(after, default=str) if after else None, words or ""))


def _one(con, rid):
    rs = _rows(con, "id=?", (rid,))
    return rs[0] if rs else None


def edit(con, person, a):
    g = group_of(con, a.get("item") or a.get("title_now"), a.get("media_type"))
    sets = {}
    for f in FIELDS:
        v = a.get(f)
        if v in (None, ""):
            continue
        if f == "year_released":
            try:
                v = int(v)
            except (TypeError, ValueError):
                raise MediaError("year must be a number")
            if not 1000 <= v <= datetime.now().year + 2:
                raise MediaError(f"year {v} doesn't look right")
        else:
            v = " ".join(str(v).split())
        sets[f] = v
    if not sets:
        return "Nothing to change."
    at = _now()
    for r in g:
        before = dict(r)
        con.execute(f"UPDATE media_reviews SET {', '.join(k + '=?' for k in sets)}, changed_by=?, changed_at=? "
                    f"WHERE id=?", (*sets.values(), person, at, r["id"]))
        _log(con, person, r["id"], "edit", before, _one(con, r["id"]), a.get("words"))
    g2 = [_one(con, r["id"]) for r in g]
    return (f"Changed {', '.join(sets)} on {len(g)} entr{'y' if len(g) == 1 else 'ies'}: {head(g2)} "
            f"(changed by {WL.display(person)}).")


def _rating(v):
    if v is None or v == "":
        return None
    try:
        r = float(v)
    except (TypeError, ValueError):
        raise MediaError(f"rating must be 0-10, not {v!r}")
    if not 0 <= r <= 10:
        raise MediaError("rating is 0-10")
    return r


def rate(con, person, a):
    """Their own rating / notes on a title: their row is changed, or added with the title's shared fields."""
    rating, notes = _rating(a.get("rating")), (" ".join(str(a.get("notes") or "").split()) or None)
    try:
        g = group_of(con, a.get("item") or a.get("title"), a.get("media_type"))
    except MediaError:
        if a.get("item") or not a.get("title") or a.get("media_type") not in TYPES:
            raise
        g = None
    if g is None:       # a new title: their own entry, like log_media
        MR._insert(con, person, a["media_type"], " ".join(str(a["title"]).split()), a.get("creator") or None,
                   rating, notes, a.get("date_reviewed"), source="media_list")
        top = con.execute("SELECT max(id) FROM media_reviews WHERE user=? AND removed_at IS NULL",
                          (person,)).fetchone()[0]
        r = _one(con, top) if top else None
        if r:
            _log(con, person, r["id"], "add", None, r, a.get("words"))
        return f"Logged as {WL.display(person)}'s: {head([r]) if r else a['title']}."
    mine = next((r for r in g if r["user"] == person), None)
    if mine:
        before = dict(mine)
        sets = {}
        if rating is not None:
            sets["rating"] = rating
        if notes:
            sets["notes"] = notes
        if a.get("date_reviewed"):
            sets["date_reviewed"] = str(a["date_reviewed"])
        if not sets:
            return f"Nothing to change on your entry #{mine['id']}."
        con.execute(f"UPDATE media_reviews SET {', '.join(k + '=?' for k in sets)}, changed_by=?, changed_at=? "
                    f"WHERE id=?", (*sets.values(), person, _now(), mine["id"]))
        _log(con, person, mine["id"], "rate", before, _one(con, mine["id"]), a.get("words"))
        return f"Your entry on {head(g)} is now: {_opinion(_one(con, mine['id']))}."
    s = _shared(g)
    cur = con.execute(
        "INSERT INTO media_reviews (user, media_type, title, creator, rating, notes, genre, year_released, season, "
        "date_reviewed, source) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (person, g[0]["media_type"], s.get("title") or g[0]["title"], s.get("creator"), rating, notes,
         s.get("genre"), s.get("year_released"), s.get("season"),
         a.get("date_reviewed") or datetime.now().strftime("%B %Y"), "media_list"))
    _log(con, person, cur.lastrowid, "add", None, _one(con, cur.lastrowid), a.get("words"))
    return f"Added {WL.display(person)}'s entry on {head(g)}: {_opinion(_one(con, cur.lastrowid))}."


def remove(con, person, a):
    g = group_of(con, a.get("item") or a.get("title"), a.get("media_type"))
    mine = next((r for r in g if r["user"] == person), None)
    if not mine:
        owners = ", ".join(WL.display(r["user"]) for r in g)
        raise MediaError(f"you have no entry on {head(g)}; {owners}'s stays theirs")
    con.execute("UPDATE media_reviews SET removed_by=?, removed_at=?, changed_by=?, changed_at=? WHERE id=?",
                (person, _now(), person, _now(), mine["id"]))
    _log(con, person, mine["id"], "remove", mine, _one(con, mine["id"]), a.get("words"))
    left = len(g) - 1
    return (f"Took back your entry #{mine['id']} on {head(g)} (kept on record)."
            + (f" The title stays: {left} other entr{'y' if left == 1 else 'ies'}." if left else ""))


def history(con, a):
    if a.get("item") or a.get("title"):
        g = group_of(con, a.get("item") or a.get("title"), a.get("media_type"))
        ids = [r["id"] for r in g]
        rows = con.execute(f"SELECT at, person, row, action FROM media_changes WHERE row IN "
                           f"({','.join('?' * len(ids))}) ORDER BY at DESC, id DESC LIMIT 25", ids).fetchall()
    else:
        rows = con.execute("SELECT at, person, row, action FROM media_changes ORDER BY at DESC, id DESC LIMIT 25"
                           ).fetchall()
    if not rows:
        return "No changes recorded."
    return "Changes (newest first):\n" + "\n".join(
        f"{at[:16].replace('T', ' ')} {WL.display(p)} {act} #{rid}" for at, p, rid, act in rows)


# ─── the tool ─────────────────────────────────────────────────────────────────

ACTIONS = ["show", "compare", "history", "edit", "rate", "remove"]
WRITES = {"edit", "rate", "remove"}

CHIP_TOOLS = [{
    "name": "media_list",
    "description": (
        "The household's shared books / movies / TV catalog. Each entry is one person's own (who logged it, their "
        "rating and notes); a title is everyone's entries on it. A missing entry means they haven't said, never "
        "that they liked or disliked it. Actions: show (item: everyone's entries on a title) · compare (media_type, "
        "text: what both logged, ratings 3+ apart, what only one has) · history (item) · edit (item; title, creator, "
        "year_released, genre, season: fixes the title for everyone's entries) · rate (item, or title + media_type "
        "for a new one; rating 0-10, notes, date_reviewed: the sender's own entry, added if they have none) · "
        "remove (item: takes back the sender's own entry; nobody removes another's). item = the # number from show "
        "or search_media, or the title. Pass words = their message as written."),
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ACTIONS},
        "item": {"type": "string", "description": "#<n> or the title"},
        "media_type": {"type": "string", "enum": TYPES},
        "title": {"type": "string", "description": "edit: the corrected title; rate: a title not yet logged"},
        "creator": {"type": "string"}, "year_released": {"type": "integer"}, "genre": {"type": "string"},
        "season": {"type": "string"},
        "rating": {"type": "number"}, "notes": {"type": "string", "description": "their words"},
        "date_reviewed": {"type": "string"},
        "text": {"type": "string", "description": "compare: words to narrow it"},
        "words": {"type": "string", "description": "their message, as they wrote it"}},
        "required": ["action"]},
}]


def chip_available():
    return WL.chip_available()


def run(name, a, sender, path=None):
    if name != "media_list":
        return f"unknown tool {name}"
    a = dict(a or {})
    person = WL.person_of(sender)
    if not person:
        return "The shared media catalog is for the household's adults; log_media and search_media still work."
    act = str(a.get("action") or "show").lower()
    if act not in ACTIONS:
        return f"unknown action {act}"
    if act == "edit" and a.get("title") and not a.get("item"):
        return "Not changed: say which title to fix (item = its # number or current title), and title = the new one."
    if act in WRITES:
        why = WL.gate(act, what="the media catalog", taint_ok=TAINT_OK)
        if why:
            return why
    try:
        con = MR.connect(path)
    except FileNotFoundError:
        return "The media catalog isn't set up."
    try:
        if act == "edit":
            out = edit(con, person, a)
        elif act == "rate":
            out = rate(con, person, a)
        elif act == "remove":
            out = remove(con, person, a)
        elif act == "show":
            out = show(con, a)
        elif act == "compare":
            out = compare(con, a)
        else:
            out = history(con, a)
        con.commit()
        return out
    except MediaError as e:
        con.rollback()
        return f"{'Not changed' if act in WRITES else 'Not found'}: {e}."
    finally:
        con.close()


async def chip_tool(name, tool_input, *, sender, tier, session):
    return await asyncio.to_thread(run, name, tool_input, sender)
