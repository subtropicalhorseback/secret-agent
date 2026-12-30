"""
skills/wine_list.py — the household's shared wine list (27 Dec 2026)
=====================================================================
The adults share one wine inventory and its palate notes. It tracks who entered what, and each
person's opinions stay their own beside the shared item. A list kept as one person's memory facts
can't be updated by anyone else.

The model (data/memory/chip_lists.db, CHIP_LISTS_DB for tests):
  * wines (C<n>): one shared item per label + vintage. Stock lives on it (on_hand unopened, opened,
    unconfirmed). Drinking a bottle changes the stock, never the item, so notes outlive the bottle;
    a wine tasted but never owned has stock 0. Either person changes stock and the shared fields.
  * wine_notes (N<n>): one person's words, verbatim, about a wine, about another note, or about
    nothing in particular (a palate note), with an optional verdict (likes | dislikes | mixed) and
    rating. Only the writer changes or voids their own notes. A missing opinion is said as missing
    ("<name> hasn't said"), never read as agreement or dislike.
  * changes: append-only, one row per write (who, when, before/after, their words). Nothing is
    deleted; a mistaken entry is marked removed, and that is refused while it carries the other
    person's notes.

Who: the people in config/lists.yaml (`people:`), admin tier (a child account never sees it); the
handler checks the person again. Writes run in the person's own untainted Signal turn
(provenance.memory_edit_allowed). A captioned photo or a web read taints the turn; there only add,
note and one stock change are allowed, one write a turn ("add this" under a label photo).
The on-hand list rides in the per-message context when the conversation is about wine
(context_block), marked as the record: rack photos and older notes are snapshots.
"""
import asyncio
import json
import os
import re
import sqlite3
import sys
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

COLOURS = ["red", "white", "rosé", "sparkling", "dessert", "orange", "other"]
VERDICTS = ["likes", "dislikes", "mixed"]
EVENTS = ["drank", "opened", "bought", "count", "confirm"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS wines (
    id INTEGER PRIMARY KEY,
    producer TEXT NOT NULL,                 -- the label's main name
    name TEXT,                              -- bottling / cuvee / grape
    vintage INTEGER,
    region TEXT,
    colour TEXT,
    detail TEXT,                            -- anything else on record (importer, "gift box")
    on_hand INTEGER NOT NULL DEFAULT 0,     -- unopened bottles
    opened INTEGER NOT NULL DEFAULT 0,      -- opened, not finished
    unconfirmed INTEGER NOT NULL DEFAULT 0, -- 1 = listed but not seen lately
    entered_by TEXT NOT NULL, entered_at TEXT NOT NULL,
    changed_by TEXT, changed_at TEXT,
    removed_by TEXT, removed_at TEXT, removed_why TEXT);
CREATE TABLE IF NOT EXISTS wine_notes (
    id INTEGER PRIMARY KEY,
    person TEXT NOT NULL,
    wine INTEGER,                           -- NULL = a palate note about no one wine
    on_note INTEGER,                        -- a reply to another note
    verdict TEXT, rating REAL,
    words TEXT NOT NULL,                    -- what they said, verbatim
    source TEXT NOT NULL,                   -- chat | fact #N
    created TEXT NOT NULL,
    void INTEGER NOT NULL DEFAULT 0, replaced_by INTEGER);
CREATE INDEX IF NOT EXISTS wine_notes_wine ON wine_notes (wine);
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY, at TEXT NOT NULL, person TEXT NOT NULL,
    kind TEXT NOT NULL,                     -- wine | note
    row INTEGER NOT NULL, action TEXT NOT NULL,
    n INTEGER,                              -- bottles, for stock events
    before TEXT, after TEXT, words TEXT);
CREATE INDEX IF NOT EXISTS changes_row ON changes (kind, row);
CREATE VIRTUAL TABLE IF NOT EXISTS wine_notes_fts USING fts5(words, content='wine_notes', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS wn_ai AFTER INSERT ON wine_notes BEGIN
    INSERT INTO wine_notes_fts(rowid, words) VALUES (new.id, new.words); END;
CREATE TRIGGER IF NOT EXISTS wn_ad AFTER DELETE ON wine_notes BEGIN
    INSERT INTO wine_notes_fts(wine_notes_fts, rowid, words) VALUES ('delete', old.id, old.words); END;
CREATE TRIGGER IF NOT EXISTS wn_au AFTER UPDATE OF words ON wine_notes BEGIN
    INSERT INTO wine_notes_fts(wine_notes_fts, rowid, words) VALUES ('delete', old.id, old.words);
    INSERT INTO wine_notes_fts(rowid, words) VALUES (new.id, new.words); END;
"""


class WineError(ValueError):
    pass


def db_path():
    return os.getenv("CHIP_LISTS_DB") or os.path.join(_ROOT, "data", "memory", "chip_lists.db")


def connect(path=None):
    p = path or db_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    c = sqlite3.connect(p, timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def _now():
    return datetime.now().isoformat(timespec="seconds")


# ─── who ──────────────────────────────────────────────────────────────────────

def config_path():
    return os.getenv("CHIP_LISTS_CONFIG") or os.path.join(_ROOT, "config", "lists.yaml")


def people():
    """The people the shared lists serve (lowercase names), from config/lists.yaml; [] without it."""
    try:
        import yaml
        with open(config_path()) as f:
            cfg = yaml.safe_load(f) or {}
        return [str(p).strip().lower() for p in (cfg.get("people") or []) if str(p).strip()]
    except Exception:
        return []


def person_of(sender):
    """The sender's lowercase name when the shared lists serve them, else ''."""
    try:
        from chip_config import name_by_phone
        p = (name_by_phone(sender, "") or "").lower()
    except Exception:
        return ""
    return p if p and p in people() else ""


def display(person):
    try:
        import chip_config
        for u in chip_config.USERS_FULL.values():
            if (u.get("name") or "").lower() == (person or "").lower():
                return u["name"]
    except Exception:
        pass
    return (person or "?").capitalize()


def _turn_sender():
    try:
        from skills import send_gate
        t = send_gate.raw()
        return t.sender if t is not None else None
    except Exception:
        return None


def chip_available():
    """Shown only in the turns of the people config/lists.yaml names (skill_loader)."""
    s = _turn_sender()
    return bool(s and person_of(s))


# ─── the write gate ───────────────────────────────────────────────────────────

TAINT_OK = {"add", "note", "stock"}
_TAINTED_WRITES = {}          # turn id -> writes made in that tainted turn (wine + media lists)


def _gate_state():
    """'ok' (an untainted turn of their own), 'tainted' (their own turn that read a photo or a web
    page), or 'no'."""
    try:
        from skills import provenance
        if provenance.memory_edit_allowed():
            return "ok"
        if provenance.memory_edit_allowed(allow_tainted=True):
            return "tainted"
    except Exception:
        pass
    return "no"


def _turn_id():
    try:
        from skills import send_gate
        t = send_gate.current()
        return t.id if t is not None else None
    except Exception:
        return None


def gate(act, state=None, turn_id=None, what="the wine list", taint_ok=None):
    """None when the write may run, else the refusal. Shared with media_list (its own taint_ok)."""
    state = state or GATE_STATE()
    taint_ok = TAINT_OK if taint_ok is None else taint_ok
    if state == "ok":
        return None
    if state == "tainted" and act in taint_ok:
        tid = turn_id if turn_id is not None else _turn_id()
        if _TAINTED_WRITES.get(tid, 0) < 1:
            _TAINTED_WRITES[tid] = _TAINTED_WRITES.get(tid, 0) + 1
            if len(_TAINTED_WRITES) > 500:
                for k in list(_TAINTED_WRITES)[:250]:
                    _TAINTED_WRITES.pop(k, None)
            return None
        return (f"Not changed: this turn read a photo or a web page, so it makes one change to {what} at "
                f"most, and that's done. The rest can be done in the next message.")
    if state == "tainted":
        return (f"Not changed: this turn read a photo or a web page, so {act} waits for a plain message. "
                f"It can be done in the next message.")
    return (f"Not changed: {what} only changes in a turn that starts with your own message. It can be "
            f"done in the next message.")


GATE_STATE = _gate_state      # tests replace it


# ─── finding a wine ───────────────────────────────────────────────────────────

def _norm(s):
    s = (s or "").lower()
    for a, b in (("é", "e"), ("è", "e"), ("ê", "e"), ("â", "a"), ("ô", "o"), ("û", "u"), ("ç", "c"),
                 ("ñ", "n"), ("ü", "u"), ("ö", "o"), ("ä", "a"), ("&", " and ")):
        s = s.replace(a, b)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


_STOP = {"the", "and", "of", "de", "du", "la", "le", "les", "des", "chateau", "ch", "domaine", "dom", "wine",
         "bottle", "red", "white", "a", "an", "our", "my", "that", "this", "one", "di", "del", "el"}


_ALIAS = {"cab": "cabernet", "cabs": "cabernet", "sauv": "sauvignon", "savvy": "sauvignon", "zin": "zinfandel",
          "chard": "chardonnay"}


def _tokens(s):
    return [_ALIAS.get(t, t) for t in _norm(s).split() if t not in _STOP and (len(t) >= 3 or t.isdigit())]


def _ptokens(w):
    """A wine's producer words: what names it, as against grape or region words."""
    return set(t for t in _tokens(w["producer"]) if not t.isdigit())


def q_set_hits(q, words):
    return sum(1 for t in q if t in words)


def _label(w):
    return " ".join(str(x) for x in (w["producer"], w["name"], w["vintage"]) if x)


def _haystack(w):
    return set(_tokens(" ".join(str(x) for x in (w["producer"], w["name"], w["vintage"], w["region"]) if x)))


def find_wine(c, ref, include_removed=False):
    """One wine row from 'C12', '12' or words off the label; WineError when none or several match."""
    ref = str(ref or "").strip()
    if not ref:
        raise WineError("say which wine (its C number or words from the label)")
    m = re.fullmatch(r"[cC]?\s*#?(\d+)", ref)
    if m:
        w = c.execute("SELECT * FROM wines WHERE id=?", (int(m.group(1)),)).fetchone()
        if w is None or (w["removed_at"] and not include_removed):
            raise WineError(f"there is no C{m.group(1)} on the list")
        return w
    q = _tokens(ref)
    if not q:
        raise WineError(f"can't tell which wine {ref!r} means; give its C number")
    rows = c.execute("SELECT * FROM wines" + ("" if include_removed else " WHERE removed_at IS NULL")).fetchall()
    scored = []
    for w in rows:
        hay = _haystack(w)
        hits = sum(1 for t in q if t in hay)
        # a match names the producer, or every word given fits this wine (grape or region words alone
        # would tie one Cabernet to another)
        if hits and (q_set_hits(q, _ptokens(w)) or all(t in hay for t in q)):
            scored.append((hits + q_set_hits(q, _ptokens(w)), w))
    if not scored:
        raise WineError(f"no wine on the list matches {ref!r}")
    best = max(h for h, _ in scored)
    top = [w for h, w in scored if h == best]
    if len(top) > 1:
        # a vintage given in the words decides between bottlings of one wine
        years = [int(t) for t in q if t.isdigit() and len(t) == 4]
        if years:
            top = [w for w in top if w["vintage"] in years] or top
    if len(top) > 1:
        raise WineError("several wines match: " + "; ".join(line(w) for w in top[:6]) + ". Say which (C number)")
    return top[0]


# ─── text ─────────────────────────────────────────────────────────────────────

def stock_text(w):
    parts = []
    if w["on_hand"]:
        parts.append(f"{w['on_hand']} unopened" if w["opened"] else f"×{w['on_hand']}")
    if w["opened"]:
        parts.append(f"{w['opened']} opened")
    if w["unconfirmed"]:
        parts.append("unconfirmed")
    if not parts:
        parts.append("none on hand")
    return ", ".join(parts)


def line(w):
    col = f" ({w['colour']})" if w["colour"] else ""
    gone = f" [removed: {w['removed_why'] or 'mistaken entry'}]" if w["removed_at"] else ""
    return f"C{w['id']} {_label(w)}{col}: {stock_text(w)}{gone}"


def note_line(n, with_wine=None):
    who = display(n["person"])
    bits = []
    if n["verdict"]:
        bits.append(n["verdict"])
    if n["rating"] is not None:
        bits.append(f"{n['rating']:g}/10")
    head = f"N{n['id']} {who}"
    if with_wine:
        head += f" on {with_wine}"
    elif n["wine"] is None and n["on_note"] is None:
        head += " (palate)"
    if n["on_note"]:
        head += f" (on N{n['on_note']})"
    return f"{head}{': ' + ', '.join(bits) if bits else ''}: \"{n['words']}\"" + \
        (f" [{n['source']}]" if n["source"] and n["source"] != "chat" else "")


def _day(iso):
    return (iso or "")[:10]


# ─── the change log ───────────────────────────────────────────────────────────

def _row(c, table, rid):
    r = c.execute(f"SELECT * FROM {table} WHERE id=?", (rid,)).fetchone()
    return dict(r) if r else None


def log_change(c, person, kind, rid, action, before=None, after=None, words="", n=None, at=None):
    c.execute("INSERT INTO changes (at, person, kind, row, action, n, before, after, words) "
              "VALUES (?,?,?,?,?,?,?,?,?)",
              (at or _now(), person, kind, rid, action, n,
               json.dumps(before, default=str) if before is not None else None,
               json.dumps(after, default=str) if after is not None else None, words or ""))


# ─── writes ───────────────────────────────────────────────────────────────────

def _int(v, name, lo=0, hi=10000):
    if v is None or v == "":
        return None
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        raise WineError(f"{name} must be a whole number, not {v!r}")
    if not lo <= n <= hi:
        raise WineError(f"{name} {v} is outside {lo}-{hi}")
    return n


def _vintage(v):
    if v in (None, "", 0, "0", "nv", "NV"):
        return None
    n = _int(v, "vintage", 1900, datetime.now().year + 1)
    return n


def _colour(v):
    if not v:
        return None
    s = str(v).strip().lower().replace("rose", "rosé").replace("roséé", "rosé")
    if s not in COLOURS:
        raise WineError(f"colour is one of {', '.join(COLOURS)}")
    return s


def _rating(v):
    if v is None or v == "":
        return None
    try:
        r = float(v)
    except (TypeError, ValueError):
        raise WineError(f"rating must be a number 0-10, not {v!r}")
    if not 0 <= r <= 10:
        raise WineError("rating is 0-10")
    return r


def _verdict(v):
    if not v:
        return None
    s = str(v).strip().lower()
    if s not in VERDICTS:
        raise WineError(f"verdict is one of {', '.join(VERDICTS)}")
    return s


def add(c, person, a, at=None, source="chat"):
    producer = " ".join(str(a.get("producer") or "").split())
    name = " ".join(str(a.get("name") or "").split()) or None
    if not producer and name:
        producer, name = name, None
    if not producer:
        raise WineError("say the wine's producer or name as the label gives it")
    vintage = _vintage(a.get("vintage"))
    bottles = _int(a.get("bottles"), "bottles", 0, 500)
    bottles = 1 if bottles is None else bottles
    key = (_norm(producer), _norm(name or ""), vintage)
    for w in c.execute("SELECT * FROM wines WHERE removed_at IS NULL"):
        if (_norm(w["producer"]), _norm(w["name"] or ""), w["vintage"]) == key:
            raise WineError(f"it's already on the list as {line(w)}; to add bottles use stock with event "
                            f"bought")
    at = at or _now()
    cur = c.execute(
        "INSERT INTO wines (producer, name, vintage, region, colour, detail, on_hand, opened, unconfirmed, "
        "entered_by, entered_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (producer, name, vintage, (a.get("region") or None), _colour(a.get("colour")),
         (a.get("detail") or None), bottles, _int(a.get("opened"), "opened", 0, 50) or 0,
         1 if a.get("unconfirmed") else 0, person, at))
    wid = cur.lastrowid
    log_change(c, person, "wine", wid, "add", None, _row(c, "wines", wid), a.get("words"), n=bottles, at=at)
    out = f"Added {line(_row_obj(c, wid))}, entered by {display(person)}."
    if str(a.get("note") or "").strip():
        nid = _note(c, person, wid, None, a, source=source, at=at)
        out += f" Note N{nid} saved as {display(person)}'s."
    return out


def _row_obj(c, wid):
    return c.execute("SELECT * FROM wines WHERE id=?", (wid,)).fetchone()


def stock(c, person, a, at=None):
    w = find_wine(c, a.get("wine"))
    ev = str(a.get("event") or "").strip().lower()
    if ev not in EVENTS:
        raise WineError(f"event is one of {', '.join(EVENTS)}")
    n = _int(a.get("bottles"), "bottles", 0, 500)
    before = dict(w)
    on_hand, opened, unconf = w["on_hand"], w["opened"], w["unconfirmed"]
    if ev == "drank":
        n = 1 if n is None else n
        if n < 1:
            raise WineError("drank takes at least one bottle")
        if n > on_hand + opened:
            raise WineError(f"the list shows {stock_text(w)} for C{w['id']}; to fix the count use event count")
        from_open = min(opened, n)
        opened -= from_open
        on_hand -= n - from_open
        unconf = 0
    elif ev == "opened":
        n = 1 if n is None else n
        if n < 1 or n > on_hand:
            raise WineError(f"the list shows {stock_text(w)} for C{w['id']}; to fix the count use event count")
        on_hand -= n
        opened += n
        unconf = 0
    elif ev == "bought":
        n = 1 if n is None else n
        if n < 1:
            raise WineError("bought takes at least one bottle")
        on_hand += n
        unconf = 0
    elif ev == "count":
        if n is None:
            raise WineError("count needs bottles (the unopened bottles there now)")
        on_hand = n
        op = _int(a.get("opened"), "opened", 0, 50)
        opened = opened if op is None else op
        unconf = 0
    elif ev == "confirm":
        unconf = 0
    at = at or _now()
    c.execute("UPDATE wines SET on_hand=?, opened=?, unconfirmed=?, changed_by=?, changed_at=? WHERE id=?",
              (on_hand, opened, unconf, person, at, w["id"]))
    log_change(c, person, "wine", w["id"], ev, before, _row(c, "wines", w["id"]), a.get("words"), n=n, at=at)
    w2 = _row_obj(c, w["id"])
    verb = {"drank": f"{n} drunk", "opened": f"{n} opened", "bought": f"{n} added",
            "count": "recounted", "confirm": "confirmed on hand"}[ev]
    return f"{verb.capitalize()}: {line(w2)} (changed by {display(person)})."


EDIT_FIELDS = ("producer", "name", "vintage", "region", "colour", "detail")


def edit(c, person, a, at=None):
    w = find_wine(c, a.get("wine"))
    sets = {}
    for f in EDIT_FIELDS:
        if f in a and a[f] is not None and a[f] != "":
            v = a[f]
            if f == "vintage":
                v = _vintage(v)
            elif f == "colour":
                v = _colour(v)
            else:
                v = " ".join(str(v).split())
            if v != w[f]:
                sets[f] = v
    if not sets:
        return f"Nothing to change on {line(w)}."
    if "producer" in sets and not sets["producer"]:
        raise WineError("producer can't be empty")
    at = at or _now()
    before = dict(w)
    c.execute(f"UPDATE wines SET {', '.join(k + '=?' for k in sets)}, changed_by=?, changed_at=? WHERE id=?",
              (*sets.values(), person, at, w["id"]))
    log_change(c, person, "wine", w["id"], "edit", before, _row(c, "wines", w["id"]), a.get("words"), at=at)
    return f"Changed {', '.join(sets)}: {line(_row_obj(c, w['id']))} (changed by {display(person)})."


def remove(c, person, a, at=None):
    w = find_wine(c, a.get("wine"))
    why = " ".join(str(a.get("why") or "").split())
    if not why:
        raise WineError("say why it comes off (a mistaken or duplicate entry). A bottle that was drunk is a "
                        "stock change (event drank), not a removal")
    others = c.execute("SELECT DISTINCT person FROM wine_notes WHERE wine=? AND void=0 AND person<>?",
                       (w["id"], person)).fetchall()
    if others:
        names = ", ".join(display(r["person"]) for r in others)
        raise WineError(f"C{w['id']} carries {names}'s notes, so it stays on the list. If the bottles are gone, "
                        f"that's a stock change (event drank or count 0)")
    at = at or _now()
    before = dict(w)
    c.execute("UPDATE wines SET removed_by=?, removed_at=?, removed_why=?, changed_by=?, changed_at=? WHERE id=?",
              (person, at, why, person, at, w["id"]))
    log_change(c, person, "wine", w["id"], "remove", before, _row(c, "wines", w["id"]), a.get("words"), at=at)
    return f"Removed C{w['id']} {_label(w)} as {why} (kept on record)."


def _note(c, person, wine_id, on_note, a, source="chat", at=None):
    words = " ".join(str(a.get("note") or "").split())
    if not words:
        raise WineError("a note needs their words")
    if len(words) > 1500:
        raise WineError("a note is 1,500 characters at most")
    at = at or _now()
    cur = c.execute("INSERT INTO wine_notes (person, wine, on_note, verdict, rating, words, source, created) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (person, wine_id, on_note, _verdict(a.get("verdict")), _rating(a.get("rating")), words,
                     source, at))
    nid = cur.lastrowid
    log_change(c, person, "note", nid, "note", None, _row(c, "wine_notes", nid), a.get("words"), at=at)
    return nid


def _find_note(c, ref):
    m = re.fullmatch(r"[nN]?\s*#?(\d+)", str(ref or "").strip())
    if not m:
        raise WineError("say which note (its N number)")
    n = c.execute("SELECT * FROM wine_notes WHERE id=?", (int(m.group(1)),)).fetchone()
    if n is None:
        raise WineError(f"there is no N{m.group(1)}")
    return n


def note(c, person, a, at=None):
    wine_id = on_note = None
    if a.get("on_note"):
        parent = _find_note(c, a.get("on_note"))
        on_note, wine_id = parent["id"], parent["wine"]
    elif a.get("wine") and not a.get("general"):
        wine_id = find_wine(c, a.get("wine"))["id"]
    nid = _note(c, person, wine_id, on_note, a, at=at)
    n = c.execute("SELECT * FROM wine_notes WHERE id=?", (nid,)).fetchone()
    where = f"C{wine_id}" if wine_id else "their palate notes"
    return f"Saved {note_line(n)} ({display(person)}'s, on {where})."


def change_note(c, person, a, at=None):
    old = _find_note(c, a.get("note_id"))
    if old["person"] != person:
        raise WineError(f"N{old['id']} is {display(old['person'])}'s; only they change it. Add your own note "
                        f"instead (on_note N{old['id']} to answer it)")
    if old["void"]:
        raise WineError(f"N{old['id']} was already replaced or voided")
    merged = {"note": a.get("note") or old["words"],
              "verdict": a.get("verdict") if a.get("verdict") is not None else old["verdict"],
              "rating": a.get("rating") if a.get("rating") is not None else old["rating"],
              "words": a.get("words")}
    at = at or _now()
    nid = _note(c, person, old["wine"], old["on_note"], merged, source=old["source"], at=at)
    c.execute("UPDATE wine_notes SET void=1, replaced_by=? WHERE id=?", (nid, old["id"]))
    log_change(c, person, "note", old["id"], "replace", dict(old), _row(c, "wine_notes", old["id"]),
               a.get("words"), at=at)
    return f"N{old['id']} replaced by {note_line(c.execute('SELECT * FROM wine_notes WHERE id=?', (nid,)).fetchone())}."


def void_note(c, person, a, at=None):
    old = _find_note(c, a.get("note_id"))
    if old["person"] != person:
        raise WineError(f"N{old['id']} is {display(old['person'])}'s; only they can take it back")
    if old["void"]:
        return f"N{old['id']} was already voided."
    c.execute("UPDATE wine_notes SET void=1 WHERE id=?", (old["id"],))
    log_change(c, person, "note", old["id"], "void", dict(old), _row(c, "wine_notes", old["id"]), a.get("words"),
               at=at)
    return f"N{old['id']} voided (kept on record)."


# ─── reads ────────────────────────────────────────────────────────────────────

def on_hand(c, a=None):
    a = a or {}
    col = _colour(a.get("colour")) if a.get("colour") else None
    rows = c.execute("SELECT * FROM wines WHERE removed_at IS NULL AND (on_hand>0 OR opened>0 OR unconfirmed=1) "
                     "ORDER BY colour, producer").fetchall()
    rows = [w for w in rows if not col or w["colour"] == col]
    if not rows:
        return "Nothing on hand on the list" + (f" ({col})" if col else "") + "."
    n = sum(w["on_hand"] for w in rows if not w["unconfirmed"])
    u = sum(1 for w in rows if w["unconfirmed"])
    o = sum(w["opened"] for w in rows)
    extra = "".join([f", {o} opened" if o else "", f", {u} unconfirmed" if u else ""])
    return (f"On hand ({n} unopened bottles{extra}; the list is the record):\n" + "\n".join(line(w) for w in rows))


def _notes_for(c, wine_id):
    return c.execute("SELECT * FROM wine_notes WHERE wine=? AND void=0 ORDER BY created", (wine_id,)).fetchall()


def show(c, a):
    w = find_wine(c, a.get("wine"), include_removed=True)
    out = [line(w)]
    meta = [x for x in (w["region"], w["detail"]) if x]
    if meta:
        out.append("; ".join(meta))
    out.append(f"Entered by {display(w['entered_by'])} {_day(w['entered_at'])}"
               + (f"; last changed by {display(w['changed_by'])} {_day(w['changed_at'])}" if w["changed_by"] else ""))
    notes = _notes_for(c, w["id"])
    for p in people() or sorted({n["person"] for n in notes}):
        mine = [n for n in notes if n["person"] == p]
        if mine:
            out += [note_line(n) for n in mine]
        else:
            out.append(f"{display(p)} hasn't said.")
    hist = c.execute("SELECT * FROM changes WHERE kind='wine' AND row=? AND action<>'edit' ORDER BY at DESC, id DESC "
                     "LIMIT 8", (w["id"],)).fetchall()
    if hist:
        out.append("Stock: " + "; ".join(f"{_day(h['at'])} {h['action']}"
                                        + (f" {h['n']}" if h["n"] is not None and h["action"] != "confirm" else "")
                                        + f" ({display(h['person'])})" for h in hist))
    return "\n".join(out)


def find(c, a):
    q = _tokens(a.get("text") or a.get("wine") or "")
    rows = c.execute("SELECT * FROM wines WHERE removed_at IS NULL ORDER BY producer").fetchall()
    if q:
        rows = [w for w in rows if any(t in _haystack(w) for t in q)]
    col = _colour(a.get("colour")) if a.get("colour") else None
    if col:
        rows = [w for w in rows if w["colour"] == col]
    if not rows:
        return "No wine on the list matches."
    return "\n".join(line(w) for w in rows[:40])


def drunk(c, a=None):
    rows = c.execute("SELECT ch.*, w.producer, w.name, w.vintage FROM changes ch JOIN wines w ON w.id=ch.row "
                     "WHERE ch.kind='wine' AND ch.action='drank' ORDER BY ch.at DESC, ch.id DESC LIMIT 30").fetchall()
    if not rows:
        return "No bottles recorded as drunk yet."
    return "Drunk (newest first):\n" + "\n".join(
        f"{_day(r['at'])} C{r['row']} {_label(r)}" + (f" ×{r['n']}" if (r["n"] or 1) > 1 else "")
        + f" (recorded by {display(r['person'])})" for r in rows)


def _latest_verdicts(c):
    """{wine id: {person: (verdict, rating)}} from each person's latest live note with a verdict or rating."""
    out = {}
    for n in c.execute("SELECT * FROM wine_notes WHERE void=0 AND wine IS NOT NULL AND "
                       "(verdict IS NOT NULL OR rating IS NOT NULL) ORDER BY created"):
        out.setdefault(n["wine"], {})[n["person"]] = (n["verdict"], n["rating"])
    return out


def compare(c, a=None):
    ppl = people()
    if len(ppl) < 2:
        return "Compare needs two people in the lists config."
    p1, p2 = ppl[0], ppl[1]
    n1, n2 = display(p1), display(p2)
    groups = {"both like": [], f"{n1} likes, {n2} hasn't said": [], f"{n2} likes, {n1} hasn't said": [],
              "they differ": [], "both dislike": [], "other notes": []}
    for wid, by in _latest_verdicts(c).items():
        w = _row_obj(c, wid)
        if w is None or w["removed_at"]:
            continue
        v1, v2 = by.get(p1), by.get(p2)

        def say(p, v):
            return f"{display(p)} {v[0] or ''}{' ' if v[0] and v[1] is not None else ''}" \
                   f"{(str(f'{v[1]:g}') + '/10') if v[1] is not None else ''}".strip()
        label = f"C{wid} {_label(w)}"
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
        return "No verdicts on any wine yet."
    return ("Wine verdicts (a missing verdict means they haven't said, not that they agree or dislike it):\n"
            + "\n".join(out))


def notes(c, a=None):
    a = a or {}
    who = str(a.get("who") or "").strip().lower()
    rows = c.execute("SELECT * FROM wine_notes WHERE void=0 AND wine IS NULL ORDER BY person, created").fetchall()
    if who and who not in ("both", "all"):
        rows = [n for n in rows if n["person"] == who]
    q = _tokens(a.get("text") or "")
    if q:
        rows = [n for n in rows if any(t in _norm(n["words"]).split() for t in q)]
    if not rows:
        return "No palate notes" + (f" from {display(who)}" if who and who not in ("both", "all") else "") + " yet."
    return "Palate notes:\n" + "\n".join(note_line(n) for n in rows[:40])


def history(c, a=None):
    a = a or {}
    if a.get("wine"):
        w = find_wine(c, a.get("wine"), include_removed=True)
        rows = c.execute("SELECT * FROM changes WHERE (kind='wine' AND row=?) OR (kind='note' AND row IN "
                         "(SELECT id FROM wine_notes WHERE wine=?)) ORDER BY at DESC, id DESC LIMIT 25",
                         (w["id"], w["id"])).fetchall()
    else:
        rows = c.execute("SELECT * FROM changes ORDER BY at DESC, id DESC LIMIT 25").fetchall()
    if not rows:
        return "No changes recorded."
    return "Changes (newest first):\n" + "\n".join(
        f"{r['at'][:16].replace('T', ' ')} {display(r['person'])} {r['action']} "
        f"{'C' if r['kind'] == 'wine' else 'N'}{r['row']}" + (f" ({r['n']})" if r["n"] is not None else "")
        for r in rows)


# ─── the tool ─────────────────────────────────────────────────────────────────

ACTIONS = ["on_hand", "show", "find", "drunk", "compare", "notes", "history",
           "add", "stock", "edit", "note", "change_note", "void_note", "remove"]
WRITES = {"add", "stock", "edit", "note", "change_note", "void_note", "remove"}

CHIP_TOOLS = [{
    "name": "wine_list",
    "description": (
        "The household's shared wine list: the bottles on hand (the record of what's in the house: never "
        "infer stock from rack photos, vault documents or older notes) and each person's own notes on wines. "
        "Either person may add wines, change stock and fix a wine's details; notes are each person's own, "
        "in their words, and only the writer changes theirs. A missing opinion means they haven't said, never "
        "that they agree or dislike it. Wine bottles, stock and tasting notes go here, never into memory facts. "
        "Actions: on_hand (colour) · show (wine: the wine, everyone's notes, its stock history) · find (text) · "
        "drunk · compare (what they both like, only one likes, differ on) · notes (palate notes; who, text) · "
        "history (wine) · add (producer, name, vintage, region, colour, detail, bottles default 1 or 0 for a "
        "wine tasted but not owned; note + verdict to add the sender's note at once) · stock (wine, event: "
        "drank | opened | bought | count | confirm, bottles; 'we drank it, take it off' = drank) · edit (wine, "
        "the fields to fix) · note (wine, or general true for a palate note, or on_note N<n> to answer a "
        "note; note = their words as they said them; verdict likes|dislikes|mixed when they say so; rating) · "
        "change_note / void_note (note_id, their own only) · remove (wine, why: only a mistaken or duplicate "
        "entry). wine = C<n> or words from the label. Pass words = their message as written."),
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ACTIONS},
        "wine": {"type": "string", "description": "C<n> or words from the label"},
        "producer": {"type": "string"}, "name": {"type": "string", "description": "bottling, cuvée or grape"},
        "vintage": {"type": "integer"}, "region": {"type": "string"},
        "colour": {"type": "string", "enum": COLOURS}, "detail": {"type": "string"},
        "bottles": {"type": "integer"},
        "opened": {"type": "integer", "description": "count: opened bottles there now"},
        "event": {"type": "string", "enum": EVENTS},
        "note": {"type": "string", "description": "the person's words, as they said them"},
        "verdict": {"type": "string", "enum": VERDICTS},
        "rating": {"type": "number", "description": "0-10, only when they give one"},
        "general": {"type": "boolean", "description": "note: a palate note about no one wine"},
        "on_note": {"type": "string", "description": "N<n>: a note answering another note"},
        "note_id": {"type": "string", "description": "N<n>"},
        "why": {"type": "string"}, "text": {"type": "string"},
        "who": {"type": "string", "description": "notes: a person's name, or both"},
        "words": {"type": "string", "description": "their message, as they wrote it"}},
        "required": ["action"]},
}]


def run(name, a, sender, path=None):
    if name != "wine_list":
        return f"unknown tool {name}"
    a = dict(a or {})
    person = person_of(sender)
    if not person:
        return "The wine list is shared by the household's adults only."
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
    except WineError as e:
        c.rollback()
        return f"{'Not changed' if act in WRITES else 'Not found'}: {e}."
    finally:
        c.close()


async def chip_tool(name, tool_input, *, sender, tier, session):
    return await asyncio.to_thread(run, name, tool_input, sender)


# ─── per-message context ──────────────────────────────────────────────────────

WINE_WORDS = re.compile(
    r"\b(wines?|bottles?|vino|cellar|vintages?|varietals?|sommelier|decant\w*|uncork\w*|corkage|"
    r"pair(s|ed|ing|ings)?|cab(ernet)?s?|merlot|pinot|noir|syrah|shiraz|malbec|zinfandel|zin|chardonnay|"
    r"sauvignon|riesling|sancerre|bordeaux|burgundy|bourgogne|rioja|chianti|champagne|prosecco|cava|"
    r"ros[eé]|carmen[eè]re|tempranillo|grenache|beaujolais|barolo|chablis|claret|sangiovese|nebbiolo|"
    r"viognier|albari[nñ]o|vermentino|moscato|port wine|tasting notes?)\b", re.I)
WINE_STRONG = re.compile(r"\b(wines?|bottles? of|vintages?|varietals?|cellar)\b", re.I)


def wants_wine(text, prev_user="", last_chip="", names=()):
    """About wine? This message and the person's previous one by the word list or a producer on the list;
    Chip's last reply only by clearly wine words (it says "pair" about anything)."""
    t = f"{text or ''}\n{prev_user or ''}"
    if WINE_WORDS.search(t) or WINE_STRONG.search(last_chip or ""):
        return True
    toks = set(_tokens(t))
    return any(n in toks for n in names)


def _producer_names(c):
    out = set()
    for w in c.execute("SELECT producer, name FROM wines WHERE removed_at IS NULL"):
        out.update(t for t in _tokens(f"{w['producer']} {w['name'] or ''}") if not t.isdigit() and len(t) >= 4)
    return out


MAX_BLOCK_NOTES = 8


def context_block(sender, text, prev_user="", last_chip="", path=None):
    """The on-hand list (and the notes on wines the message names, plus a few matching palate notes) for the
    per-message context, when the conversation is about wine. '' for anyone else or any other subject."""
    if not person_of(sender):
        return ""
    p = path or db_path()
    if not os.path.exists(p):
        return ""
    c = connect(p)
    try:
        if not wants_wine(text, prev_user, last_chip, _producer_names(c)):
            return ""
        rows = c.execute("SELECT * FROM wines WHERE removed_at IS NULL AND (on_hand>0 OR opened>0 OR unconfirmed=1) "
                         "ORDER BY colour, producer").fetchall()
        names = ", ".join(display(x) for x in people())
        out = [f"WINE ON HAND (the shared list, {names}; it is the record of what's in the house: rack photos, "
               f"vault documents and older notes or facts are snapshots, never stock. Use wine_list to change it "
               f"or to read notes, history and what's been drunk):"]
        out += [line(w) for w in rows] or ["(nothing on hand)"]
        q = set(_tokens(f"{text or ''} {prev_user or ''}"))
        named = [w for w in c.execute("SELECT * FROM wines WHERE removed_at IS NULL")
                 if q & {t for t in _haystack(w) if not t.isdigit()}]
        lines = []
        for w in named[:4]:
            for n in _notes_for(c, w["id"])[-3:]:
                lines.append(note_line(n, with_wine=f"C{w['id']}"))
        if q and len(lines) < MAX_BLOCK_NOTES:
            try:
                fts = " OR ".join(f'"{t}"' for t in sorted(q) if not t.isdigit())
                if fts:
                    for n in c.execute("SELECT n.* FROM wine_notes_fts f JOIN wine_notes n ON n.id=f.rowid "
                                       "WHERE wine_notes_fts MATCH ? AND n.void=0 AND n.wine IS NULL "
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


def _on_wine_notes_form(owner, answers, spec):
    from skills import lists_migrate      # imported on use: it imports this module
    return lists_migrate.on_wine_notes_form(owner, answers, spec)


try:   # the stage-2 migration form (skills/lists_migrate.py): the owner's ticks are applied by code
    from skills import forms as _forms
    _forms.register_handler("wine_notes", _on_wine_notes_form)
except Exception as _e:
    print(f"⚠️ wine_list: wine_notes form handler not registered: {_e}")
