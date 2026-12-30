"""
skills/bar_list.py — the household's shared bar list: spirits and liqueurs (27 Dec 2026, FIX-0030)
=================================================================================================
Spirits get a copy of the wine system: the same shared list, the same per-person notes, the same
record of who entered what. So this mirrors skills/wine_list.py closely and
borrows its people, display names and write gate (as skills/media_list.py does); only the bottle's
fields and the words differ.

The model (its own tables in the shared lists DB, data/memory/chip_lists.db, CHIP_LISTS_DB for tests;
the wine tables are never read or written here):
  * spirits (S<n>): one shared item per bottling (producer + expression + age + cask). Fields: category
    (whiskey, gin, vodka, tequila/mezcal, rum, brandy, liqueur/amaro, vermouth/aperitif, other), age
    statement, ABV (proof = 2 x ABV), cask or finish, detail. Stock lives on it: on_hand unopened,
    opened, an optional rough fill level of the opened bottle (full, 3/4, half, 1/4), unconfirmed.
    Spirits are drunk slowly: an opened bottle stays on hand until someone says it's finished.
    Finishing a bottle changes the stock, never the item, so notes outlive the bottle.
  * spirit_notes (SN<n>): one person's words, verbatim, about a bottle, about another note, or about
    nothing in particular (a palate note), with an optional verdict (likes | dislikes | mixed) and a
    0-10 rating. Only the writer changes or voids their own notes. A missing opinion is said as
    missing ("<name> hasn't said"), never read as agreement or dislike.
  * spirit_changes: append-only, one row per write (who, when, before/after, their words). Nothing is
    deleted; a mistaken or duplicate entry is marked removed, refused while it carries the other
    person's notes.
IDs: S<n> and SN<n>, so a bar bottle is never confused with a wine (C<n>) or a wine note (N<n>).

Who and when: exactly as the wine list (config/lists.yaml `people:`, admin tier, writes in the person's
own untainted Signal turn; a photo or web-read turn allows one add / note / stock change, counted with
the wine and media lists' one).
context_block() builds BAR ON HAND for the per-message context the way wine_list builds WINE ON HAND;
the coordinator calls only the wine one today, so this block is not sent until it is wired in there.
"""
import asyncio
import json
import os
import re
import sqlite3
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from skills import wine_list as WL  # noqa: E402   people, display, the write gate (shared lists)

CATEGORIES = ["whiskey", "gin", "vodka", "tequila/mezcal", "rum", "brandy", "liqueur/amaro",
              "vermouth/aperitif", "other"]
_CATEGORY_ALIAS = {"whisky": "whiskey", "bourbon": "whiskey", "rye": "whiskey", "scotch": "whiskey",
                   "tequila": "tequila/mezcal", "mezcal": "tequila/mezcal", "agave": "tequila/mezcal",
                   "liqueur": "liqueur/amaro", "amaro": "liqueur/amaro", "bitters": "liqueur/amaro",
                   "vermouth": "vermouth/aperitif", "aperitif": "vermouth/aperitif",
                   "aperitivo": "vermouth/aperitif", "cognac": "brandy", "armagnac": "brandy"}
VERDICTS = WL.VERDICTS
EVENTS = ["finished", "opened", "bought", "count", "confirm"]
_EVENT_ALIAS = {"drank": "finished", "drunk": "finished", "emptied": "finished", "finish": "finished",
                "open": "opened", "buy": "bought", "confirmed": "confirm"}
FILLS = ["full", "3/4", "half", "1/4"]
_FILL_ALIAS = {"three quarters": "3/4", "3 4": "3/4", "0.75": "3/4", "75%": "3/4", "1/2": "half",
               "0.5": "half", "50%": "half", "quarter": "1/4", "a quarter": "1/4", "0.25": "1/4",
               "25%": "1/4", "nearly full": "full", "almost full": "full"}
_FILL_TEXT = {"full": "nearly full", "3/4": "about 3/4 left", "half": "about half left",
              "1/4": "about 1/4 left"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS spirits (
    id INTEGER PRIMARY KEY,
    producer TEXT NOT NULL,                 -- the label's main name (distillery / brand)
    name TEXT,                              -- expression / bottling
    category TEXT,
    age TEXT,                               -- age statement as given ("12 year", "NAS")
    abv REAL,                               -- percent; proof = 2 x abv
    cask TEXT,                              -- cask or finish ("cask 123", "rum finish")
    detail TEXT,                            -- anything else on record ("Canadian", "blended malt")
    on_hand INTEGER NOT NULL DEFAULT 0,     -- unopened bottles
    opened INTEGER NOT NULL DEFAULT 0,      -- opened, not finished
    fill TEXT,                              -- rough level of the opened bottle, when said
    unconfirmed INTEGER NOT NULL DEFAULT 0, -- 1 = listed but not seen lately
    entered_by TEXT NOT NULL, entered_at TEXT NOT NULL,
    changed_by TEXT, changed_at TEXT,
    removed_by TEXT, removed_at TEXT, removed_why TEXT);
CREATE TABLE IF NOT EXISTS spirit_notes (
    id INTEGER PRIMARY KEY,
    person TEXT NOT NULL,
    spirit INTEGER,                         -- NULL = a palate note about no one bottle
    on_note INTEGER,                        -- a reply to another note
    verdict TEXT, rating REAL,
    words TEXT NOT NULL,                    -- what they said, verbatim
    source TEXT NOT NULL,                   -- chat | fact #N
    created TEXT NOT NULL,
    void INTEGER NOT NULL DEFAULT 0, replaced_by INTEGER);
CREATE INDEX IF NOT EXISTS spirit_notes_spirit ON spirit_notes (spirit);
CREATE TABLE IF NOT EXISTS spirit_changes (
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, person TEXT NOT NULL,
    kind TEXT NOT NULL,                     -- spirit | note
    row INTEGER NOT NULL, action TEXT NOT NULL,
    n INTEGER,                              -- bottles, for stock events
    before TEXT, after TEXT, words TEXT);
CREATE INDEX IF NOT EXISTS spirit_changes_row ON spirit_changes (kind, row);
CREATE VIRTUAL TABLE IF NOT EXISTS spirit_notes_fts USING fts5(words, content='spirit_notes', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS sn_ai AFTER INSERT ON spirit_notes BEGIN
    INSERT INTO spirit_notes_fts(rowid, words) VALUES (new.id, new.words); END;
CREATE TRIGGER IF NOT EXISTS sn_ad AFTER DELETE ON spirit_notes BEGIN
    INSERT INTO spirit_notes_fts(spirit_notes_fts, rowid, words) VALUES ('delete', old.id, old.words); END;
CREATE TRIGGER IF NOT EXISTS sn_au AFTER UPDATE OF words ON spirit_notes BEGIN
    INSERT INTO spirit_notes_fts(spirit_notes_fts, rowid, words) VALUES ('delete', old.id, old.words);
    INSERT INTO spirit_notes_fts(rowid, words) VALUES (new.id, new.words); END;
"""


class BarError(ValueError):
    pass


def db_path():
    return WL.db_path()


def connect(path=None):
    p = path or db_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    c = sqlite3.connect(p, timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def _now():
    return WL._now()


people = WL.people
person_of = WL.person_of
display = WL.display


def chip_available():
    """Shown only in the turns of the people config/lists.yaml names, like the wine list."""
    return WL.chip_available()


def gate(act):
    """None when the write may run, else the refusal: the wine list's gate, shared budget."""
    return WL.gate(act, what="the bar list")


# ─── finding a bottle ─────────────────────────────────────────────────────────

_norm = WL._norm
_STOP = {"the", "and", "of", "de", "du", "la", "le", "les", "des", "a", "an", "our", "my", "that", "this",
         "one", "bottle", "bottles", "di", "del", "el", "co", "company", "distilling", "distillery",
         "distillers", "spirits", "liquor"}
_ALIAS = {"whisky": "whiskey", "whiskies": "whiskey", "whiskeys": "whiskey", "vermouths": "vermouth",
          "amari": "amaro", "ryes": "rye", "bourbons": "bourbon"}


def _tokens(s):
    return [_ALIAS.get(t, t) for t in _norm(s).split() if t not in _STOP and (len(t) >= 3 or t.isdigit())]


def _ptokens(s):
    """A bottle's producer words: what names it, as against category or style words."""
    return set(t for t in _tokens(s["producer"]) if not t.isdigit())


def _label(s):
    return " ".join(str(x) for x in (s["producer"], s["name"], s["age"]) if x)


def _haystack(s):
    return set(_tokens(" ".join(str(x) for x in (s["producer"], s["name"], s["age"], s["cask"], s["detail"],
                                                 s["category"]) if x)))


_OTHER_IDS = re.compile(r"(?:[cC]|[nN])\s*#?\d+")


def find_spirit(c, ref, include_removed=False):
    """One bottle row from 'S12', '12' or words off the label; BarError when none or several match.
    A bare number that is no bottle's id is read as label words ('1850')."""
    ref = str(ref or "").strip()
    if not ref:
        raise BarError("say which bottle (its S number or words from the label)")
    if _OTHER_IDS.fullmatch(ref) or re.fullmatch(r"[sS][nN]\s*#?\d+", ref):
        raise BarError(f"{ref} isn't a bar bottle: bottles are S<n> (C<n> is a wine, N<n>/SN<n> are notes)")
    m = re.fullmatch(r"[sS]\s*#?(\d+)", ref)
    if m:
        s = c.execute("SELECT * FROM spirits WHERE id=?", (int(m.group(1)),)).fetchone()
        if s is None or (s["removed_at"] and not include_removed):
            raise BarError(f"there is no S{m.group(1)} on the bar list")
        return s
    m = re.fullmatch(r"#?(\d+)", ref)
    if m:
        s = c.execute("SELECT * FROM spirits WHERE id=?", (int(m.group(1)),)).fetchone()
        if s is not None and (include_removed or not s["removed_at"]):
            return s
    q = _tokens(ref)
    if not q:
        raise BarError(f"can't tell which bottle {ref!r} means; give its S number")
    rows = c.execute("SELECT * FROM spirits" + ("" if include_removed else " WHERE removed_at IS NULL")).fetchall()
    scored = []
    for s in rows:
        hay = _haystack(s)
        hits = sum(1 for t in q if t in hay)
        # a match names the producer, or every word given fits this bottle (a category word alone would
        # tie one rye to another)
        ph = sum(1 for t in q if t in _ptokens(s))
        if hits and (ph or all(t in hay for t in q)):
            scored.append((hits + ph, s))
    if not scored:
        raise BarError(f"no bottle on the bar list matches {ref!r}")
    best = max(h for h, _ in scored)
    top = [s for h, s in scored if h == best]
    if len(top) > 1:
        raise BarError("several bottles match: " + "; ".join(line(s) for s in top[:6]) + ". Say which (S number)")
    return top[0]


# ─── text ─────────────────────────────────────────────────────────────────────

def stock_text(s):
    parts = []
    if s["on_hand"]:
        parts.append(f"{s['on_hand']} unopened" if s["opened"] else f"×{s['on_hand']}")
    if s["opened"]:
        fill = f" ({_FILL_TEXT.get(s['fill'], s['fill'])})" if s["fill"] else ""
        parts.append(f"{s['opened']} opened{fill}")
    if s["unconfirmed"]:
        parts.append("unconfirmed")
    if not parts:
        parts.append("none on hand")
    return ", ".join(parts)


def _abv_text(abv):
    return f"{abv:g}% ABV / {abv * 2:g} proof" if abv is not None else ""


def line(s, who=False):
    meta = [x for x in (s["category"], s["cask"], _abv_text(s["abv"])) if x]
    col = f" ({'; '.join(meta)})" if meta else ""
    gone = f" [removed: {s['removed_why'] or 'mistaken entry'}]" if s["removed_at"] else ""
    by = f"; entered by {display(s['entered_by'])}" if who else ""
    return f"S{s['id']} {_label(s)}{col}: {stock_text(s)}{by}{gone}"


def note_line(n, with_spirit=None):
    who = display(n["person"])
    bits = []
    if n["verdict"]:
        bits.append(n["verdict"])
    if n["rating"] is not None:
        bits.append(f"{n['rating']:g}/10")
    head = f"SN{n['id']} {who}"
    if with_spirit:
        head += f" on {with_spirit}"
    elif n["spirit"] is None and n["on_note"] is None:
        head += " (palate)"
    if n["on_note"]:
        head += f" (on SN{n['on_note']})"
    return f"{head}{': ' + ', '.join(bits) if bits else ''}: \"{n['words']}\"" + \
        (f" [{n['source']}]" if n["source"] and n["source"] != "chat" else "")


def _day(iso):
    return (iso or "")[:10]


# ─── the change log ───────────────────────────────────────────────────────────

def _row(c, table, rid):
    r = c.execute(f"SELECT * FROM {table} WHERE id=?", (rid,)).fetchone()
    return dict(r) if r else None


def log_change(c, person, kind, rid, action, before=None, after=None, words="", n=None, at=None):
    c.execute("INSERT INTO spirit_changes (at, person, kind, row, action, n, before, after, words) "
              "VALUES (?,?,?,?,?,?,?,?,?)",
              (at or _now(), person, kind, rid, action, n,
               json.dumps(before, default=str) if before is not None else None,
               json.dumps(after, default=str) if after is not None else None, words or ""))


# ─── field checks ─────────────────────────────────────────────────────────────

def _int(v, name, lo=0, hi=10000):
    if v is None or v == "":
        return None
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        raise BarError(f"{name} must be a whole number, not {v!r}")
    if not lo <= n <= hi:
        raise BarError(f"{name} {v} is outside {lo}-{hi}")
    return n


def _category(v):
    if not v:
        return None
    s = " ".join(str(v).strip().lower().split())
    s = _CATEGORY_ALIAS.get(s, s)
    if s not in CATEGORIES:
        raise BarError(f"category is one of {', '.join(CATEGORIES)}")
    return s


def _age(v):
    if v is None or v == "":
        return None
    s = " ".join(str(v).split())
    if re.fullmatch(r"\d+(\.\d+)?", s):
        n = float(s)
        if not 0 < n <= 100:
            raise BarError(f"age {v} is outside 1-100 years")
        return f"{n:g} year"
    if len(s) > 40:
        raise BarError("age is a short statement (e.g. 12 year, NAS)")
    return s


def _abv(a):
    """ABV in percent from abv or proof (US proof = 2 x ABV); None when neither is given."""
    abv, proof = a.get("abv"), a.get("proof")
    try:
        if abv not in (None, ""):
            x = float(str(abv).rstrip("%").strip())
        elif proof not in (None, ""):
            x = float(proof) / 2
        else:
            return None
    except (TypeError, ValueError):
        raise BarError(f"abv / proof must be a number, not {abv if abv not in (None, '') else proof!r}")
    if not 0 < x <= 100:
        raise BarError("abv is a percent (0-100); proof is 0-200")
    return round(x, 2)


def _fill(v):
    if v is None or v == "":
        return None
    s = " ".join(str(v).strip().lower().split())
    s = _FILL_ALIAS.get(s, s)
    if s not in FILLS:
        raise BarError(f"fill is one of {', '.join(FILLS)} (an empty bottle is event finished)")
    return s


def _rating(v):
    if v is None or v == "":
        return None
    try:
        r = float(v)
    except (TypeError, ValueError):
        raise BarError(f"rating must be a number 0-10, not {v!r}")
    if not 0 <= r <= 10:
        raise BarError("rating is 0-10")
    return r


def _verdict(v):
    if not v:
        return None
    s = str(v).strip().lower()
    if s not in VERDICTS:
        raise BarError(f"verdict is one of {', '.join(VERDICTS)}")
    return s


def _text(v):
    s = " ".join(str(v or "").split())
    return s or None


# ─── writes ───────────────────────────────────────────────────────────────────

def _key(producer, name, age, cask):
    return (_norm(producer), _norm(name or ""), _norm(age or ""), _norm(cask or ""))


def add(c, person, a, at=None, source="chat"):
    producer = _text(a.get("producer")) or ""
    name = _text(a.get("name"))
    if not producer and name:
        producer, name = name, None
    if not producer:
        raise BarError("say the bottle's producer or name as the label gives it")
    age, cask = _age(a.get("age")), _text(a.get("cask"))
    bottles = _int(a.get("bottles"), "bottles", 0, 500)
    opened = _int(a.get("opened"), "opened", 0, 50) or 0
    # bottles = unopened ones: an already-open bottle added alone is opened 1, bottles 0 (not two bottles)
    bottles = (0 if opened else 1) if bottles is None else bottles
    fill = _fill(a.get("fill"))
    if fill and not opened:
        raise BarError("fill is for an opened bottle; say opened 1 with it (bottles = the unopened ones)")
    key = _key(producer, name, age, cask)
    for s in c.execute("SELECT * FROM spirits WHERE removed_at IS NULL"):
        if _key(s["producer"], s["name"], s["age"], s["cask"]) == key:
            raise BarError(f"it's already on the bar list as {line(s)}; to add bottles use stock with event "
                           f"bought")
    at = at or _now()
    cur = c.execute(
        "INSERT INTO spirits (producer, name, category, age, abv, cask, detail, on_hand, opened, fill, "
        "unconfirmed, entered_by, entered_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (producer, name, _category(a.get("category")), age, _abv(a), cask, _text(a.get("detail")), bottles,
         opened, fill, 1 if a.get("unconfirmed") else 0, person, at))
    sid = cur.lastrowid
    log_change(c, person, "spirit", sid, "add", None, _row(c, "spirits", sid), a.get("words"), n=bottles, at=at)
    out = f"Added {line(_row_obj(c, sid))}, entered by {display(person)}."
    if str(a.get("note") or "").strip():
        nid = _note(c, person, sid, None, a, source=source, at=at)
        out += f" Note SN{nid} saved as {display(person)}'s."
    return out


def _row_obj(c, sid):
    return c.execute("SELECT * FROM spirits WHERE id=?", (sid,)).fetchone()


def stock(c, person, a, at=None):
    s = find_spirit(c, a.get("spirit"))
    ev = str(a.get("event") or "").strip().lower()
    ev = _EVENT_ALIAS.get(ev, ev)
    if ev not in EVENTS:
        raise BarError(f"event is one of {', '.join(EVENTS)}")
    n = _int(a.get("bottles"), "bottles", 0, 500)
    fill_in = _fill(a.get("fill"))
    before = dict(s)
    on_hand, opened, unconf, fill = s["on_hand"], s["opened"], s["unconfirmed"], s["fill"]
    if ev == "finished":
        n = 1 if n is None else n
        if n < 1:
            raise BarError("finished takes at least one bottle")
        if n > on_hand + opened:
            raise BarError(f"the bar list shows {stock_text(s)} for S{s['id']}; to fix the count use event count")
        from_open = min(opened, n)
        opened -= from_open
        on_hand -= n - from_open
        unconf = 0
        fill = None          # the level of whatever is still open is unknown until someone says
    elif ev == "opened":
        n = 1 if n is None else n
        if n < 1 or n > on_hand:
            raise BarError(f"the bar list shows {stock_text(s)} for S{s['id']}; to fix the count use event count")
        on_hand -= n
        opened += n
        unconf = 0
        fill = None
    elif ev == "bought":
        n = 1 if n is None else n
        if n < 1:
            raise BarError("bought takes at least one bottle")
        on_hand += n
        unconf = 0
    elif ev == "count":
        if n is None:
            raise BarError("count needs bottles (the unopened bottles there now)")
        on_hand = n
        op = _int(a.get("opened"), "opened", 0, 50)
        if op is not None and op != opened:
            opened, fill = op, None
        unconf = 0
    elif ev == "confirm":
        unconf = 0
    if fill_in:
        if not opened:
            raise BarError(f"fill is for an opened bottle, and S{s['id']} has none open after this")
        fill = fill_in
    if not opened:
        fill = None
    at = at or _now()
    c.execute("UPDATE spirits SET on_hand=?, opened=?, fill=?, unconfirmed=?, changed_by=?, changed_at=? WHERE id=?",
              (on_hand, opened, fill, unconf, person, at, s["id"]))
    log_change(c, person, "spirit", s["id"], ev, before, _row(c, "spirits", s["id"]), a.get("words"), n=n, at=at)
    s2 = _row_obj(c, s["id"])
    verb = {"finished": f"{n} finished", "opened": f"{n} opened", "bought": f"{n} added",
            "count": "recounted", "confirm": "confirmed on hand"}[ev]
    return f"{verb.capitalize()}: {line(s2)} (changed by {display(person)})."


EDIT_FIELDS = ("producer", "name", "category", "age", "abv", "cask", "detail")


def edit(c, person, a, at=None):
    s = find_spirit(c, a.get("spirit"))
    sets = {}
    for f in EDIT_FIELDS:
        if f == "abv":
            if a.get("abv") not in (None, "") or a.get("proof") not in (None, ""):
                v = _abv(a)
                if v != s["abv"]:
                    sets["abv"] = v
            continue
        if f in a and a[f] is not None and a[f] != "":
            v = a[f]
            if f == "category":
                v = _category(v)
            elif f == "age":
                v = _age(v)
            else:
                v = _text(v)
            if v != s[f]:
                sets[f] = v
    if not sets:
        return f"Nothing to change on {line(s)}."
    if "producer" in sets and not sets["producer"]:
        raise BarError("producer can't be empty")
    at = at or _now()
    before = dict(s)
    c.execute(f"UPDATE spirits SET {', '.join(k + '=?' for k in sets)}, changed_by=?, changed_at=? WHERE id=?",
              (*sets.values(), person, at, s["id"]))
    log_change(c, person, "spirit", s["id"], "edit", before, _row(c, "spirits", s["id"]), a.get("words"), at=at)
    return f"Changed {', '.join(sets)}: {line(_row_obj(c, s['id']))} (changed by {display(person)})."


def remove(c, person, a, at=None):
    s = find_spirit(c, a.get("spirit"))
    why = " ".join(str(a.get("why") or "").split())
    if not why:
        raise BarError("say why it comes off (a mistaken or duplicate entry). A bottle that was finished is a "
                       "stock change (event finished), not a removal")
    others = c.execute("SELECT DISTINCT person FROM spirit_notes WHERE spirit=? AND void=0 AND person<>?",
                       (s["id"], person)).fetchall()
    if others:
        names = ", ".join(display(r["person"]) for r in others)
        raise BarError(f"S{s['id']} carries {names}'s notes, so it stays on the bar list. If the bottle is gone, "
                       f"that's a stock change (event finished or count 0)")
    at = at or _now()
    before = dict(s)
    c.execute("UPDATE spirits SET removed_by=?, removed_at=?, removed_why=?, changed_by=?, changed_at=? WHERE id=?",
              (person, at, why, person, at, s["id"]))
    log_change(c, person, "spirit", s["id"], "remove", before, _row(c, "spirits", s["id"]), a.get("words"), at=at)
    return f"Removed S{s['id']} {_label(s)} as {why} (kept on record)."


def _note(c, person, spirit_id, on_note, a, source="chat", at=None):
    words = " ".join(str(a.get("note") or "").split())
    if not words:
        raise BarError("a note needs their words")
    if len(words) > 1500:
        raise BarError("a note is 1,500 characters at most")
    at = at or _now()
    cur = c.execute("INSERT INTO spirit_notes (person, spirit, on_note, verdict, rating, words, source, created) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (person, spirit_id, on_note, _verdict(a.get("verdict")), _rating(a.get("rating")), words,
                     source, at))
    nid = cur.lastrowid
    log_change(c, person, "note", nid, "note", None, _row(c, "spirit_notes", nid), a.get("words"), at=at)
    return nid


def _find_note(c, ref):
    ref = str(ref or "").strip()
    if re.fullmatch(r"[nN]\s*#?\d+", ref):
        raise BarError(f"{ref} is a wine note; bar notes are SN<n>")
    m = re.fullmatch(r"(?:[sS][nN])?\s*#?(\d+)", ref)
    if not m:
        raise BarError("say which note (its SN number)")
    n = c.execute("SELECT * FROM spirit_notes WHERE id=?", (int(m.group(1)),)).fetchone()
    if n is None:
        raise BarError(f"there is no SN{m.group(1)}")
    return n


def note(c, person, a, at=None):
    spirit_id = on_note = None
    if a.get("on_note"):
        parent = _find_note(c, a.get("on_note"))
        on_note, spirit_id = parent["id"], parent["spirit"]
    elif a.get("spirit") and not a.get("general"):
        spirit_id = find_spirit(c, a.get("spirit"))["id"]
    nid = _note(c, person, spirit_id, on_note, a, at=at)
    n = c.execute("SELECT * FROM spirit_notes WHERE id=?", (nid,)).fetchone()
    where = f"S{spirit_id}" if spirit_id else "their palate notes"
    return f"Saved {note_line(n)} ({display(person)}'s, on {where})."


def change_note(c, person, a, at=None):
    old = _find_note(c, a.get("note_id"))
    if old["person"] != person:
        raise BarError(f"SN{old['id']} is {display(old['person'])}'s; only they change it. Add your own note "
                       f"instead (on_note SN{old['id']} to answer it)")
    if old["void"]:
        raise BarError(f"SN{old['id']} was already replaced or voided")
    merged = {"note": a.get("note") or old["words"],
              "verdict": a.get("verdict") if a.get("verdict") is not None else old["verdict"],
              "rating": a.get("rating") if a.get("rating") is not None else old["rating"],
              "words": a.get("words")}
    at = at or _now()
    nid = _note(c, person, old["spirit"], old["on_note"], merged, source=old["source"], at=at)
    c.execute("UPDATE spirit_notes SET void=1, replaced_by=? WHERE id=?", (nid, old["id"]))
    log_change(c, person, "note", old["id"], "replace", dict(old), _row(c, "spirit_notes", old["id"]),
               a.get("words"), at=at)
    new = c.execute("SELECT * FROM spirit_notes WHERE id=?", (nid,)).fetchone()
    return f"SN{old['id']} replaced by {note_line(new)}."


def void_note(c, person, a, at=None):
    old = _find_note(c, a.get("note_id"))
    if old["person"] != person:
        raise BarError(f"SN{old['id']} is {display(old['person'])}'s; only they can take it back")
    if old["void"]:
        return f"SN{old['id']} was already voided."
    c.execute("UPDATE spirit_notes SET void=1 WHERE id=?", (old["id"],))
    log_change(c, person, "note", old["id"], "void", dict(old), _row(c, "spirit_notes", old["id"]),
               a.get("words"), at=at)
    return f"SN{old['id']} voided (kept on record)."


# ─── reads ────────────────────────────────────────────────────────────────────

_ON_HAND = ("SELECT * FROM spirits WHERE removed_at IS NULL AND (on_hand>0 OR opened>0 OR unconfirmed=1) "
            "ORDER BY category, producer, name")


def on_hand(c, a=None):
    a = a or {}
    cat = _category(a.get("category")) if a.get("category") else None
    rows = [s for s in c.execute(_ON_HAND).fetchall() if not cat or s["category"] == cat]
    if not rows:
        return "Nothing on hand on the bar list" + (f" ({cat})" if cat else "") + "."
    o = sum(s["opened"] for s in rows)
    n = sum(s["on_hand"] for s in rows) + o
    u = sum(1 for s in rows if s["unconfirmed"])
    # bottles, not "unopened bottles": a listed bottle nobody has called opened may still be open
    extra = "".join([f", {o} of them opened" if o else "",
                     f"; {u} of the {len(rows)} bottlings unconfirmed (listed, not seen lately)" if u else ""])
    return (f"Bar on hand ({n} bottles{extra}; the list is the record):\n"
            + "\n".join(line(s, who=True) for s in rows))


def _notes_for(c, spirit_id):
    return c.execute("SELECT * FROM spirit_notes WHERE spirit=? AND void=0 ORDER BY created", (spirit_id,)).fetchall()


def show(c, a):
    s = find_spirit(c, a.get("spirit"), include_removed=True)
    out = [line(s)]
    if s["detail"]:
        out.append(s["detail"])
    out.append(f"Entered by {display(s['entered_by'])} {_day(s['entered_at'])}"
               + (f"; last changed by {display(s['changed_by'])} {_day(s['changed_at'])}" if s["changed_by"] else ""))
    notes_ = _notes_for(c, s["id"])
    for p in people() or sorted({n["person"] for n in notes_}):
        mine = [n for n in notes_ if n["person"] == p]
        if mine:
            out += [note_line(n) for n in mine]
        else:
            out.append(f"{display(p)} hasn't said.")
    hist = c.execute("SELECT * FROM spirit_changes WHERE kind='spirit' AND row=? AND action<>'edit' "
                     "ORDER BY at DESC, id DESC LIMIT 8", (s["id"],)).fetchall()
    if hist:
        out.append("Stock: " + "; ".join(f"{_day(h['at'])} {h['action']}"
                                        + (f" {h['n']}" if h["n"] is not None and h["action"] != "confirm" else "")
                                        + f" ({display(h['person'])})" for h in hist))
    return "\n".join(out)


def find(c, a):
    q = _tokens(a.get("text") or a.get("spirit") or "")
    rows = c.execute("SELECT * FROM spirits WHERE removed_at IS NULL ORDER BY producer, name").fetchall()
    if q:
        rows = [s for s in rows if any(t in _haystack(s) for t in q)]
    cat = _category(a.get("category")) if a.get("category") else None
    if cat:
        rows = [s for s in rows if s["category"] == cat]
    if not rows:
        return "No bottle on the bar list matches."
    return "\n".join(line(s) for s in rows[:40])


def drunk(c, a=None):
    """Finished bottles, newest first (the wine list's 'drunk' action)."""
    rows = c.execute("SELECT ch.*, s.producer, s.name, s.age FROM spirit_changes ch JOIN spirits s ON s.id=ch.row "
                     "WHERE ch.kind='spirit' AND ch.action='finished' ORDER BY ch.at DESC, ch.id DESC LIMIT 30"
                     ).fetchall()
    if not rows:
        return "No bottles recorded as finished yet."
    return "Finished (newest first):\n" + "\n".join(
        f"{_day(r['at'])} S{r['row']} {_label(r)}" + (f" ×{r['n']}" if (r["n"] or 1) > 1 else "")
        + f" (recorded by {display(r['person'])})" for r in rows)


def _latest_verdicts(c):
    """{spirit id: {person: (verdict, rating)}} from each person's latest live note with a verdict or rating."""
    out = {}
    for n in c.execute("SELECT * FROM spirit_notes WHERE void=0 AND spirit IS NOT NULL AND "
                       "(verdict IS NOT NULL OR rating IS NOT NULL) ORDER BY created, id"):
        out.setdefault(n["spirit"], {})[n["person"]] = (n["verdict"], n["rating"])
    return out


def compare(c, a=None):
    ppl = people()
    if len(ppl) < 2:
        return "Compare needs two people in the lists config."
    p1, p2 = ppl[0], ppl[1]
    n1, n2 = display(p1), display(p2)
    groups = {"both like": [], f"{n1} likes, {n2} hasn't said": [], f"{n2} likes, {n1} hasn't said": [],
              "they differ": [], "both dislike": [], "other notes": []}

    def say(p, v):
        return f"{display(p)} {v[0] or ''}{' ' if v[0] and v[1] is not None else ''}" \
               f"{(str(f'{v[1]:g}') + '/10') if v[1] is not None else ''}".strip()

    for sid, by in _latest_verdicts(c).items():
        s = _row_obj(c, sid)
        if s is None or s["removed_at"]:
            continue
        v1, v2 = by.get(p1), by.get(p2)
        label = f"S{sid} {_label(s)}"
        if v1 and v2:
            if v1[0] == "likes" and v2[0] == "likes":
                key = "both like"
            elif v1[0] == "dislikes" and v2[0] == "dislikes":
                key = "both dislike"
            elif v1[0] and v2[0] and v1[0] != v2[0]:
                key = "they differ"
            else:
                key = "other notes"
            groups[key].append(f"{label} ({say(p1, v1)}; {say(p2, v2)})")
        elif v1 or v2:
            p, v = (p1, v1) if v1 else (p2, v2)
            other = n2 if v1 else n1
            if v[0] == "likes":
                groups[f"{display(p)} likes, {other} hasn't said"].append(f"{label} ({say(p, v)})")
            else:
                groups["other notes"].append(f"{label} ({say(p, v)}; {other} hasn't said)")
    out = [f"{k}:\n  " + "\n  ".join(v) for k, v in groups.items() if v]
    if not out:
        return "No verdicts on any bottle yet."
    return ("Bar verdicts (a missing verdict means they haven't said, not that they agree or dislike it):\n"
            + "\n".join(out))


def notes(c, a=None):
    a = a or {}
    who = str(a.get("who") or "").strip().lower()
    rows = c.execute("SELECT * FROM spirit_notes WHERE void=0 AND spirit IS NULL ORDER BY person, created").fetchall()
    if who and who not in ("both", "all"):
        rows = [n for n in rows if n["person"] == who]
    q = _tokens(a.get("text") or "")
    if q:
        rows = [n for n in rows if any(t in _tokens(n["words"]) for t in q)]
    if not rows:
        return "No palate notes on spirits" + (f" from {display(who)}" if who and who not in ("both", "all") else "") \
            + " yet."
    return "Palate notes (spirits):\n" + "\n".join(note_line(n) for n in rows[:40])


def history(c, a=None):
    a = a or {}
    if a.get("spirit"):
        s = find_spirit(c, a.get("spirit"), include_removed=True)
        rows = c.execute("SELECT * FROM spirit_changes WHERE (kind='spirit' AND row=?) OR (kind='note' AND row IN "
                         "(SELECT id FROM spirit_notes WHERE spirit=?)) ORDER BY at DESC, id DESC LIMIT 25",
                         (s["id"], s["id"])).fetchall()
    else:
        rows = c.execute("SELECT * FROM spirit_changes ORDER BY at DESC, id DESC LIMIT 25").fetchall()
    if not rows:
        return "No changes recorded."
    return "Changes (newest first):\n" + "\n".join(
        f"{r['at'][:16].replace('T', ' ')} {display(r['person'])} {r['action']} "
        f"{'S' if r['kind'] == 'spirit' else 'SN'}{r['row']}" + (f" ({r['n']})" if r["n"] is not None else "")
        for r in rows)


# ─── the tool ─────────────────────────────────────────────────────────────────

ACTIONS = ["on_hand", "show", "find", "drunk", "compare", "notes", "history",
           "add", "stock", "edit", "note", "change_note", "void_note", "remove"]
WRITES = {"add", "stock", "edit", "note", "change_note", "void_note", "remove"}

CHIP_TOOLS = [{
    "name": "bar_list",
    "description": (
        "The household's shared bar list: the liquor / spirits inventory (whiskey, bourbon, rye, scotch, gin, "
        "vodka, tequila, mezcal, rum, brandy, liqueur, amaro, vermouth, aperitif; what's in the home bar for "
        "cocktails) and each person's own tasting notes on them. It is the record of the spirits in the "
        "house: never infer stock from photos, receipts, vault documents or older memory notes. Spirit "
        "bottles, stock and tasting notes go here, never into memory facts (wine goes in wine_list). Either "
        "person may add bottles, change stock and fix a bottle's details; notes are each person's own, in "
        "their words, and only the writer changes theirs. A missing opinion means they haven't said, never "
        "that they agree or dislike it. An opened bottle stays on hand until it is finished. "
        "Actions: on_hand (category) · show (spirit: the bottle, everyone's notes, its stock history) · find "
        "(text, category) · drunk (finished bottles) · compare (what they both like, only one likes, differ "
        "on) · notes (palate notes; who, text) · history (spirit) · add (producer, name = the expression, "
        "category, age, abv or proof, cask = cask or finish, detail, bottles = UNOPENED bottles, default 1, "
        "or 0 for one tasted but not owned; an already-open bottle is opened 1, bottles 0, fill; note + "
        "verdict to add the sender's note at once) · stock (spirit, event: finished | "
        "opened | bought | count | confirm, bottles; fill = the opened bottle's rough level full|3/4|half|1/4; "
        "'we killed the bottle' = finished) · edit (spirit, the fields to fix) · note (spirit, or general "
        "true for a palate note, or on_note SN<n> to answer a note; note = their words as they said them; "
        "verdict likes|dislikes|mixed when they say so; rating) · change_note / void_note (note_id SN<n>, "
        "their own only) · remove (spirit, why: only a mistaken or duplicate entry). spirit = S<n> or words "
        "from the label. Pass words = their message as written."),
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ACTIONS},
        "spirit": {"type": "string", "description": "S<n> or words from the label"},
        "producer": {"type": "string", "description": "distillery or brand"},
        "name": {"type": "string", "description": "the expression / bottling"},
        "category": {"type": "string", "enum": CATEGORIES},
        "age": {"type": "string", "description": "age statement as on the label, e.g. 12 year"},
        "abv": {"type": "number", "description": "percent alcohol"},
        "proof": {"type": "number", "description": "US proof (2 x ABV), instead of abv"},
        "cask": {"type": "string", "description": "cask or finish detail"},
        "detail": {"type": "string"},
        "bottles": {"type": "integer", "description": "unopened bottles (an open one goes in opened)"},
        "opened": {"type": "integer", "description": "add / count: opened bottles there now"},
        "fill": {"type": "string", "enum": FILLS, "description": "rough level of the opened bottle"},
        "event": {"type": "string", "enum": EVENTS},
        "note": {"type": "string", "description": "the person's words, as they said them"},
        "verdict": {"type": "string", "enum": VERDICTS},
        "rating": {"type": "number", "description": "0-10, only when they give one"},
        "general": {"type": "boolean", "description": "note: a palate note about no one bottle"},
        "on_note": {"type": "string", "description": "SN<n>: a note answering another note"},
        "note_id": {"type": "string", "description": "SN<n>"},
        "why": {"type": "string"}, "text": {"type": "string"},
        "who": {"type": "string", "description": "notes: a person's name, or both"},
        "words": {"type": "string", "description": "their message, as they wrote it"}},
        "required": ["action"]},
}]


def run(name, a, sender, path=None):
    if name != "bar_list":
        return f"unknown tool {name}"
    a = dict(a or {})
    person = person_of(sender)
    if not person:
        return "The bar list is shared by the household's adults only."
    act = str(a.get("action") or "on_hand").lower()
    if act not in ACTIONS:
        return f"unknown action {act}"
    if act in WRITES:
        why = gate(act)
        if why:
            return why
    c = connect(path)
    try:
        fn = {"on_hand": lambda: on_hand(c, a), "show": lambda: show(c, a), "find": lambda: find(c, a),
              "drunk": lambda: drunk(c, a), "compare": lambda: compare(c, a), "notes": lambda: notes(c, a),
              "history": lambda: history(c, a), "add": lambda: add(c, person, a),
              "stock": lambda: stock(c, person, a), "edit": lambda: edit(c, person, a),
              "note": lambda: note(c, person, a), "change_note": lambda: change_note(c, person, a),
              "void_note": lambda: void_note(c, person, a), "remove": lambda: remove(c, person, a)}[act]
        out = fn()
        c.commit()
        return out
    except BarError as e:
        c.rollback()
        return f"{'Not changed' if act in WRITES else 'Not found'}: {e}."
    finally:
        c.close()


async def chip_tool(name, tool_input, *, sender, tier, session):
    return await asyncio.to_thread(run, name, tool_input, sender)


# ─── per-message context (BAR ON HAND) ────────────────────────────────────────
# Not sent yet: coordinator._wine_block calls wine_list.context_block only. Wiring this in is a change to
# the coordinator (the order allowed new files only).

# Words that are bar talk on their own. Left out on purpose: "rye" (a grazing crop), "proof", "old fashioned"
# and "manhattan" (everyday words and a place), "spirits" after good/high/low.
BAR_WORDS = re.compile(
    r"\b(liquor|(?<!good )(?<!high )(?<!low )spirits|whiske?ys?|whiskies|bourbons?|scotch|single malt|gin|vodka|"
    r"tequila|mezcal|rum|brandy|cognac|armagnac|liqueurs?|amaro|amari|vermouth|aperitif|aperitivo|digestif|"
    r"negronis?|martinis?|boulevardier|hanky panky|highballs?|cocktails?|nightcap|dram|home bar|bar cart|"
    r"bar list|cask strength|barrel proof)\b", re.I)
BAR_STRONG = re.compile(r"\b(liquor|whiske?y|whiskies|bourbon|cocktails?|bar list|home bar)\b", re.I)

# Label words too ordinary to mean a bottle when they turn up in a message ("I finished the book", "silver");
# config/lists.yaml bar_generic_words adds the household's own (words on its bottles that are everyday words).
_GENERIC = {"finished", "finish", "label", "gold", "silver", "black", "white", "single", "double", "triple",
            "straight", "port", "barrel", "cask", "reserve", "select", "small", "batch",
            "special", "original", "classic", "proof", "year", "years", "aged", "old", "rye", "bourbon",
            "whiskey", "gin", "vodka", "rum", "malt", "irish", "blend", "blended", "dry", "sweet", "extra",
            "strength", "navy"}


def _extra_generic():
    try:
        import yaml
        with open(os.getenv("CHIP_LISTS_CONFIG") or os.path.join(_ROOT, "config", "lists.yaml")) as f:
            return {str(w).strip().lower() for w in ((yaml.safe_load(f) or {}).get("bar_generic_words") or [])}
    except Exception:
        return set()


_GENERIC |= _extra_generic()


def _name_words(s):
    """The words that name this bottle in a message: producer and expression, less ordinary label words."""
    return {t for t in _tokens(f"{s['producer']} {s['name'] or ''}")
            if not t.isdigit() and len(t) >= 4 and t not in _GENERIC}


def wants_bar(text, prev_user="", last_chip="", names=()):
    """About the bar? This message and the person's previous one by the word list or a producer on the list;
    Chip's last reply only by clearly bar words."""
    t = f"{text or ''}\n{prev_user or ''}"
    if BAR_WORDS.search(t) or BAR_STRONG.search(last_chip or ""):
        return True
    toks = set(_tokens(t))
    return any(n in toks for n in names)


def _producer_names(c):
    out = set()
    for s in c.execute("SELECT producer, name FROM spirits WHERE removed_at IS NULL"):
        out.update(_name_words(s))
    return out


MAX_BLOCK_NOTES = 8


def context_block(sender, text, prev_user="", last_chip="", path=None):
    """The bar's on-hand list (and the notes on bottles the message names, plus a few matching palate notes)
    for the per-message context, when the conversation is about spirits. '' for anyone else or any other
    subject."""
    if not person_of(sender):
        return ""
    p = path or db_path()
    if not os.path.exists(p):
        return ""
    c = connect(p)
    try:
        if not wants_bar(text, prev_user, last_chip, _producer_names(c)):
            return ""
        rows = c.execute(_ON_HAND).fetchall()
        names = ", ".join(display(x) for x in people())
        out = [f"BAR ON HAND (the shared bar list, {names}; it is the record of the spirits in the house: "
               f"photos, receipts, vault documents and older notes or memory facts are snapshots, never stock. "
               f"Use bar_list to change it or to read notes, history and what's been finished):"]
        out += [line(s) for s in rows] or ["(nothing on hand)"]
        q = set(_tokens(f"{text or ''} {prev_user or ''}"))
        named = [s for s in c.execute("SELECT * FROM spirits WHERE removed_at IS NULL") if q & _name_words(s)]
        lines = []
        for s in named[:4]:
            for n in _notes_for(c, s["id"])[-3:]:
                lines.append(note_line(n, with_spirit=f"S{s['id']}"))
        if q and len(lines) < MAX_BLOCK_NOTES:
            try:
                fts = " OR ".join(f'"{t}"' for t in sorted(q) if not t.isdigit())
                if fts:
                    for n in c.execute("SELECT n.* FROM spirit_notes_fts f JOIN spirit_notes n ON n.id=f.rowid "
                                       "WHERE spirit_notes_fts MATCH ? AND n.void=0 AND n.spirit IS NULL "
                                       "ORDER BY rank LIMIT 5", (fts,)):
                        lines.append(note_line(n))
            except sqlite3.Error:
                pass
        if lines:
            out.append("Notes on record (each person's own words):")
            out += lines[:MAX_BLOCK_NOTES]
        return "\n".join(out)
    finally:
        c.close()
