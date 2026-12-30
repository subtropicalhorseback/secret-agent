"""
skills/herd/store.py — the herd book: animals and their dated events
===================================================================
3 Dec 2026 (Phase 4). Until now the ranch's animals lived as free text in a
memory page and in loose facts, so an answer about an animal was only as good
as fuzzy recall. This table owns the roster and what happened to each animal.

    animals  tag (unique, normalised: "#41", "tag 41" -> "41"; "c2" -> "C2"),
             name, species, breed, sex, birth (YYYY, YYYY-MM or YYYY-MM-DD),
             dam, sire, tag_colour, status (active|sold|dead|other), notes
    events   date, tag, kind (weight|treatment|breeding|move|sale|death|note),
             value, unit, product, dose, note, created_at, source

Every write goes through add_animal / log_event / update_animal, which check
the input and refuse with a one-line reason (HerdError). The caller commits.
Nothing is ever deleted; a changed record leaves a dated note in its history.
DB: data/memory/chip_herd.db (CHIP_HERD_DB overrides it — tests use a temp path).
"""
import os
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from chip_config import WORKSPACE  # noqa: E402

KINDS = ("weight", "treatment", "breeding", "move", "sale", "death", "note")
STATUSES = ("active", "sold", "dead", "other")
SPECIES = ("cattle", "chicken", "goat", "sheep", "pig", "horse", "donkey", "dog", "turkey", "duck", "other")
_SPECIES_ALIAS = {"cow": "cattle", "cows": "cattle", "bovine": "cattle", "beef": "cattle", "bull": "cattle",
                  "steer": "cattle", "heifer": "cattle", "calf": "cattle", "hen": "chicken", "rooster": "chicken",
                  "chickens": "chicken", "poultry": "chicken", "goats": "goat", "hog": "pig", "pigs": "pig",
                  "swine": "pig", "horses": "horse", "dogs": "dog"}
SEXES = ("female", "male", "castrated", "bull", "steer", "heifer", "cow", "hen", "rooster", "unknown")
_SEX_ALIAS = {"f": "female", "m": "male", "intact male": "male", "bull calf": "bull", "heifer calf": "heifer",
              "wether": "castrated", "barrow": "castrated", "gelding": "castrated", "capon": "castrated",
              "doe": "female", "nanny": "female", "ewe": "female", "sow": "female", "gilt": "female",
              "mare": "female", "buck": "male", "billy": "male", "ram": "male", "boar": "male",
              "stallion": "male", "pullet": "hen", "cockerel": "rooster"}
FEMALE = {"female", "heifer", "cow", "hen"}
MALE = {"male", "castrated", "bull", "steer", "rooster"}
UNITS = {"lb": "lb", "lbs": "lb", "pound": "lb", "pounds": "lb", "kg": "kg", "kgs": "kg",
         "kilo": "kg", "kilos": "kg", "kilogram": "kg", "kilograms": "kg"}
MAX_WEIGHT = {"lb": 4000, "kg": 1800}
CAPS = {"name": 40, "breed": 60, "dam": 60, "sire": 60, "tag_colour": 20, "notes": 1000,
        "note": 500, "product": 80, "dose": 80, "unit": 12}
ANIMAL_FIELDS = ("name", "species", "breed", "sex", "birth", "dam", "sire", "tag_colour", "notes")

EMPTY = ("The herd book has no animals yet. A seed proposal built from the herd memory page is waiting "
         "for the admin's approval (data/herd/seed_proposal.json). Until it is applied, anything about "
         "the animals can only come from memory notes, which may be stale: say so when you answer.")

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS animals (
  tag TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', species TEXT NOT NULL, breed TEXT NOT NULL DEFAULT '',
  sex TEXT NOT NULL DEFAULT 'unknown', birth TEXT NOT NULL DEFAULT '', dam TEXT NOT NULL DEFAULT '',
  sire TEXT NOT NULL DEFAULT '', tag_colour TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN {STATUSES}),
  notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, source TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL, tag TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN {KINDS}), value REAL, unit TEXT NOT NULL DEFAULT '',
  product TEXT NOT NULL DEFAULT '', dose TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, source TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS events_tag ON events(tag, date);
CREATE TABLE IF NOT EXISTS drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, who TEXT NOT NULL DEFAULT '',
  phone TEXT NOT NULL DEFAULT '', payload TEXT NOT NULL, line TEXT NOT NULL,
  first_line TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','logged','dropped','refused')),
  listed_at TEXT NOT NULL DEFAULT '', decided_at TEXT NOT NULL DEFAULT '', decided_by TEXT NOT NULL DEFAULT '',
  result TEXT NOT NULL DEFAULT '');
"""


class HerdError(ValueError):
    """A refused write; str(e) is the one-line reason."""


def db_path():
    return os.getenv("CHIP_HERD_DB") or f"{WORKSPACE}/data/memory/chip_herd.db"


def connect(path=None):
    p = path or db_path()
    if p != ":memory:":
        os.makedirs(os.path.dirname(p), exist_ok=True)
    conn = sqlite3.connect(p)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    if "first_line" not in {r[1] for r in conn.execute("PRAGMA table_info(drafts)")}:
        try:
            conn.execute("ALTER TABLE drafts ADD COLUMN first_line TEXT NOT NULL DEFAULT ''")
            conn.commit()
        except sqlite3.OperationalError as e:
            # Parallel herd_log calls can race on the first write after an upgrade: one adds
            # the column and the others fail here. Another connection adding it first is fine.
            if "duplicate column" not in str(e):
                raise
    return conn


def _read_only(path=None):
    """A read-only connection, or None when the book doesn't exist yet (never creates it)."""
    p = path or db_path()
    if not os.path.exists(p):
        return None
    try:
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("SELECT 1 FROM animals LIMIT 1")
        return conn
    except sqlite3.Error:
        return None


def has_animals(path=None):
    conn = _read_only(path)
    if conn is None:
        return False
    try:
        return conn.execute("SELECT count(*) FROM animals").fetchone()[0] > 0
    finally:
        conn.close()


def _now():
    return datetime.now().isoformat(timespec="seconds")


# ─── checks ──────────────────────────────────────────────────────────────────

def norm_tag(raw):
    t = re.sub(r"^(?:ear\s*)?tag\s*(?:no\.?|number)?\s*", "", str(raw or "").strip(), flags=re.I)
    t = re.sub(r"\s+", "", t.lstrip("#").strip()).upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,11}", t):
        raise HerdError(f"'{raw}' is not a tag: give the ear tag as letters and digits, e.g. 41 or C2.")
    return t


def _tag_key(t):
    return (0, int(t), "") if t.isdigit() else (1, 0, t)


def _iso(s, what):
    s = str(s or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        raise HerdError(f"The {what} must be written YYYY-MM-DD (got '{s}').")
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise HerdError(f"{s} is not a real date.")


def check_date(s, today=None, what="date"):
    d = _iso(s, what)
    if d > (today or date.today()):
        raise HerdError(f"{d.isoformat()} is in the future: log things once they have happened.")
    if d.year < 1990:
        raise HerdError(f"{d.isoformat()} is too far back to be right.")
    return d.isoformat()


def check_birth(s, today=None):
    """'' (unknown), YYYY, YYYY-MM or YYYY-MM-DD; never in the future. The
    precision given is kept as given (no day is invented)."""
    s = str(s or "").strip()
    if not s:
        return ""
    today = today or date.today()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return check_date(s, today, "birth date")
    m = re.fullmatch(r"(\d{4})(?:-(\d{2}))?", s)
    if not m:
        raise HerdError(f"Birth must be YYYY-MM-DD, YYYY-MM or YYYY (got '{s}').")
    y, mo = int(m.group(1)), int(m.group(2) or 1)
    if not 1 <= mo <= 12:
        raise HerdError(f"{s} is not a real month.")
    if (y, mo if m.group(2) else 1) > (today.year, today.month) or y < 1990:
        raise HerdError(f"Birth {s} can't be right (in the future or too far back).")
    return s


def _species(v, required=True):
    s = str(v or "").strip().lower()
    s = _SPECIES_ALIAS.get(s, s)
    if not s and not required:
        return ""
    if s not in SPECIES:
        raise HerdError(f"Species must be one of: {', '.join(SPECIES)} (got '{v}').")
    return s


def _sex(v):
    s = re.sub(r"\s+", " ", str(v or "").strip().lower())
    s = _SEX_ALIAS.get(s, s) or "unknown"
    if s not in SEXES:
        raise HerdError(f"Sex must be one of: {', '.join(SEXES)} (got '{v}').")
    return s


def _text(field, v):
    s = re.sub(r"\s+", " ", str(v if v is not None else "").strip())
    if len(s) > CAPS.get(field, 200):
        raise HerdError(f"The {field} is too long ({len(s)} characters; {CAPS.get(field, 200)} at most).")
    return s


def _number(v):
    """None when absent; a float when a plain number; HerdError otherwise."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, bool):
        raise HerdError("value must be a number.")
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "")
    if not re.fullmatch(r"\d+(?:\.\d+)?", s):
        raise HerdError(f"value must be a plain number (got '{v}').")
    return float(s)


def _field(f, v, today):
    if f == "species":
        return _species(v)
    if f == "sex":
        return _sex(v)
    if f == "birth":
        return check_birth(v, today)
    return _text(f, v)


# ─── reads ───────────────────────────────────────────────────────────────────

def get(conn, tag):
    return conn.execute("SELECT * FROM animals WHERE tag=?", (tag,)).fetchone()


def _known(conn, raw):
    """The animal for a tag — or, when no tag matches, for a name that exactly one
    active animal has (people at the chute say 'Daisy', not 41)."""
    try:
        t = norm_tag(raw)
        row = get(conn, t)
    except HerdError:
        t, row = str(raw or "").strip(), None
    if row is None and str(raw or "").strip():
        named = conn.execute("SELECT * FROM animals WHERE lower(name)=lower(?) AND name != '' "
                             "AND status='active'", (str(raw).strip().lstrip("#"),)).fetchall()
        if len(named) == 1:
            return named[0]
        if len(named) > 1:
            raise HerdError(f"More than one active animal is called {raw}: give the tag "
                            f"({', '.join(r['tag'] for r in named)}).")
    if row is None:
        raise HerdError(f"No animal with tag {t} in the herd book. Check the tag with herd_lookup, "
                        f"or add the animal with herd_add first.")
    return row


def _name_taken(conn, name, tag=""):
    if not name:
        return None
    return conn.execute("SELECT tag FROM animals WHERE lower(name)=lower(?) AND tag != ? AND status='active'",
                        (name, tag)).fetchone()


def _end(conn, tag):
    return conn.execute("SELECT max(date) FROM events WHERE tag=? AND kind IN ('sale','death')",
                        (tag,)).fetchone()[0]


# ─── writes (the caller commits) ─────────────────────────────────────────────

def add_animal(conn, a, source, today=None):
    today = today or date.today()
    a = dict(a or {})
    tag = norm_tag(a.get("tag"))
    old = get(conn, tag)
    if old is not None:
        raise HerdError(f"Tag {tag} is already in the herd book ({describe(old)}). Use herd_update to "
                        f"correct it or herd_log for something that happened.")
    if not str(a.get("species") or "").strip():
        raise HerdError("A new animal needs its species (e.g. cattle).")
    rec = {f: _field(f, a.get(f), today) for f in ANIMAL_FIELDS}
    status = str(a.get("status") or "active").strip().lower()
    if status not in ("active", "other"):
        raise HerdError("A new animal starts active (or other); log a sale or death with herd_log so it has a date.")
    taken = _name_taken(conn, rec["name"])
    if taken:
        raise HerdError(f"The name {rec['name']} is already on tag {taken[0]}.")
    now = _now()
    conn.execute("INSERT INTO animals (tag, name, species, breed, sex, birth, dam, sire, tag_colour, status, notes, "
                 "created_at, updated_at, source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (tag, rec["name"], rec["species"], rec["breed"], rec["sex"], rec["birth"], rec["dam"], rec["sire"],
                  rec["tag_colour"], status, rec["notes"], now, now, str(source or "")))
    return get(conn, tag)


def log_event(conn, e, source, today=None):
    today = today or date.today()
    e = dict(e or {})
    a = _known(conn, e.get("tag"))
    tag = a["tag"]
    kind = str(e.get("kind") or "").strip().lower()
    if kind not in KINDS:
        raise HerdError(f"kind must be one of: {', '.join(KINDS)} (got '{e.get('kind')}').")
    d = check_date(e.get("date"), today)
    if a["birth"] and d[:len(a["birth"])] < a["birth"]:
        raise HerdError(f"{d} is before tag {tag} was born ({a['birth']}).")
    if a["status"] in ("sold", "dead"):
        end = _end(conn, tag)
        if kind in ("sale", "death"):
            raise HerdError(f"Tag {tag} is already {a['status']}" + (f" (on {end})" if end else "") + ".")
        if kind != "note" and end and d > end:
            raise HerdError(f"Tag {tag} was {a['status']} on {end}; only a note can be logged after that.")
    value = _number(e.get("value"))
    unit = _text("unit", e.get("unit"))
    product, dose, note = _text("product", e.get("product")), _text("dose", e.get("dose")), _text("note", e.get("note"))
    if kind == "weight":
        if value is None or value <= 0:
            raise HerdError("A weight needs the number (value), greater than zero.")
        unit = UNITS.get(unit.lower().rstrip("."))
        if not unit:
            raise HerdError("A weight needs its unit: lb or kg.")
        if value > MAX_WEIGHT[unit]:
            raise HerdError(f"{value:g} {unit} is more than any animal here weighs; check the number and unit.")
    elif kind == "treatment":
        if not product:
            raise HerdError("A treatment needs the product (what was given or done).")
        if not dose:
            raise HerdError("A treatment needs the dose (how much, e.g. 5 ml or 1 ml/110 lb).")
    elif kind in ("breeding", "move", "note") and not note:
        raise HerdError({"breeding": "A breeding event needs a note: the bull or semen and what happened "
                                     "(exposed, AI, preg check result).",
                         "move": "A move needs a note saying where to.",
                         "note": "A note needs its text."}[kind])
    elif kind in ("sale", "death") and value is not None and value < 0:
        raise HerdError("value can't be negative.")
    if kind == "sale" and value is not None and not unit:
        unit = "USD"
    cur = conn.execute("INSERT INTO events (date, tag, kind, value, unit, product, dose, note, created_at, source) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (d, tag, kind, value, unit, product, dose, note, _now(), str(source or "")))
    if kind in ("sale", "death"):
        conn.execute("UPDATE animals SET status=?, updated_at=? WHERE tag=?",
                     ("sold" if kind == "sale" else "dead", _now(), tag))
    return conn.execute("SELECT * FROM events WHERE id=?", (cur.lastrowid,)).fetchone()


def update_animal(conn, raw_tag, changes, source, today=None):
    """Correct a known animal's record. Returns (row, [change strings]); each
    change is also kept as a dated note in the animal's history."""
    today = today or date.today()
    a = _known(conn, raw_tag)
    changes = dict(changes or {})
    new = {}
    for f in ANIMAL_FIELDS:
        if f in changes and changes[f] is not None:
            v = _field(f, changes[f], today)
            if v != a[f]:
                new[f] = v
    if changes.get("status"):
        s = str(changes["status"]).strip().lower()
        if s in ("sold", "dead"):
            raise HerdError("A sale or death goes through herd_log, so it has its date.")
        if s not in STATUSES:
            raise HerdError(f"status must be active or other here (got '{changes['status']}').")
        if s != a["status"]:
            new["status"] = s
    new_tag = None
    if changes.get("new_tag"):
        new_tag = norm_tag(changes["new_tag"])
        if new_tag == a["tag"]:
            new_tag = None
        elif get(conn, new_tag) is not None:
            raise HerdError(f"Tag {new_tag} is already in use ({describe(get(conn, new_tag))}).")
    if "name" in new:
        taken = _name_taken(conn, new["name"], a["tag"])
        if taken:
            raise HerdError(f"The name {new['name']} is already on tag {taken[0]}.")
    if not new and not new_tag:
        raise HerdError(f"Nothing to change: tag {a['tag']} already reads that way.")
    said = [f"{f} '{a[f]}' -> '{v}'" for f, v in new.items()]
    tag = a["tag"]
    if new:
        conn.execute(f"UPDATE animals SET {', '.join(f'{f}=?' for f in new)}, updated_at=? WHERE tag=?",
                     list(new.values()) + [_now(), tag])
    if new_tag:
        conn.execute("UPDATE animals SET tag=?, updated_at=? WHERE tag=?", (new_tag, _now(), tag))
        conn.execute("UPDATE events SET tag=? WHERE tag=?", (new_tag, tag))
        said.append(f"tag {tag} -> {new_tag}")
        tag = new_tag
    conn.execute("INSERT INTO events (date, tag, kind, value, unit, product, dose, note, created_at, source) "
                 "VALUES (?,?,'note',NULL,'','','',?,?,?)",
                 (today.isoformat(), tag, _text("note", "Record changed: " + "; ".join(said))[:500], _now(),
                  str(source or "")))
    return get(conn, tag), said


# ─── text for Chip (plain, no markdown) ──────────────────────────────────────

def describe(r):
    bits = [f"tag {r['tag']}"] + ([r["name"]] if r["name"] else []) + \
        [x for x in (r["sex"] if r["sex"] != "unknown" else "", r["species"], r["breed"]) if x]
    if r["birth"]:
        bits.append(f"born {r['birth']}")
    bits.append(r["status"])
    return " · ".join(bits)


def event_line(e):
    s = f"{e['date']} {e['kind']}"
    if e["value"] is not None:
        s += f" {e['value']:g}" + (f" {e['unit']}" if e["unit"] else "")
    if e["product"]:
        s += f" {e['product']}" + (f", {e['dose']}" if e["dose"] else "")
    if e["note"]:
        s += f" - {e['note']}"
    return s


def _age(birth, today):
    if not birth or len(birth) < 7:
        return ""
    y, m = int(birth[:4]), int(birth[5:7])
    months = (today.year - y) * 12 + today.month - m
    if len(birth) == 10 and today.day < int(birth[8:10]):
        months -= 1
    return f" (about {months} months old)" if months < 36 else f" (about {months // 12} years old)"


def animal_text(conn, r, kind=None, since=None, limit=20, today=None):
    today = today or date.today()
    out = [f"Tag {r['tag']}: " + " · ".join(x for x in (r["name"] or "no name recorded",
                                                         r["sex"], r["species"], r["breed"], r["status"]) if x)]
    out.append(f"Born: {r['birth'] or 'not recorded'}{_age(r['birth'], today)}")
    if r["dam"] or r["sire"]:
        out.append(f"Dam: {r['dam'] or 'not recorded'}. Sire: {r['sire'] or 'not recorded'}.")
    if r["tag_colour"]:
        out.append(f"Ear tag colour: {r['tag_colour']}")
    if r["notes"]:
        out.append(f"Notes: {r['notes']}")
    w = conn.execute("SELECT * FROM events WHERE tag=? AND kind='weight' ORDER BY date DESC, id DESC LIMIT 1",
                     (r["tag"],)).fetchone()
    out.append(f"Latest weight: {w['value']:g} {w['unit']} on {w['date']}" + (f" ({w['note']})" if w["note"] else "")
               if w else "Weight: none recorded in the herd book (do not give an estimate as a weight).")
    q, args = "SELECT * FROM events WHERE tag=?", [r["tag"]]
    if kind:
        q, args = q + " AND kind=?", args + [kind]
    if since:
        q, args = q + " AND date>=?", args + [since]
    n = conn.execute(q.replace("SELECT *", "SELECT count(*)"), args).fetchone()[0]
    evs = conn.execute(q + " ORDER BY date DESC, id DESC LIMIT ?", args + [limit]).fetchall()
    if evs:
        out.append(f"History, newest first ({len(evs)} of {n}):")
        out += [f"  {event_line(e)}" for e in evs]
    else:
        out.append("History: nothing logged" + (" matching that" if kind or since else "") + ".")
    return "\n".join(out)


def lookup(conn, a, today=None):
    """herd_lookup: one animal (tag or name), events across the herd (kind /
    since), or the roster (filters species, sex, status; default active)."""
    today = today or date.today()
    a = dict(a or {})
    if conn.execute("SELECT count(*) FROM animals").fetchone()[0] == 0:
        return EMPTY
    try:
        limit = max(1, min(int(a.get("limit") or 20), 200))
        kind = str(a.get("kind") or "").strip().lower() or None
        if kind and kind not in KINDS:
            raise HerdError(f"kind must be one of: {', '.join(KINDS)}.")
        since = _iso(a["since"], "since date").isoformat() if a.get("since") else None
        if a.get("tag"):
            t = norm_tag(a["tag"])
            r = get(conn, t)
            if r is None:
                tags = sorted((x[0] for x in conn.execute("SELECT tag FROM animals")), key=_tag_key)
                return f"No animal with tag {t} in the herd book. Tags in it: {', '.join(tags)}."
            return animal_text(conn, r, kind, since, limit, today)
        if a.get("name"):
            nm = str(a["name"]).strip()
            rows = conn.execute("SELECT * FROM animals WHERE lower(name)=lower(?)", (nm,)).fetchall() or \
                conn.execute("SELECT * FROM animals WHERE name != '' AND instr(lower(name), lower(?)) > 0",
                             (nm,)).fetchall()
            if not rows:
                named = [f"{x['name']} ({x['tag']})" for x in conn.execute(
                    "SELECT tag, name FROM animals WHERE name != '' ORDER BY name")]
                return (f"No animal named {nm} in the herd book. Names in it: {', '.join(named) or 'none'}; "
                        f"other animals are known by tag only.")
            if len(rows) == 1:
                return animal_text(conn, rows[0], kind, since, limit, today)
            return "Several animals match:\n" + "\n".join(describe(r) for r in rows)
        status = str(a.get("status") or "active").strip().lower()
        if status not in STATUSES + ("all",):
            raise HerdError(f"status must be one of: {', '.join(STATUSES)} or all.")
        species = _species(a.get("species"), required=False) if a.get("species") else ""
        sex = str(a.get("sex") or "").strip().lower()
        sexes = FEMALE if sex == "female" else MALE if sex == "male" else {_sex(sex)} if sex else None
        rows = [r for r in conn.execute("SELECT * FROM animals").fetchall()
                if (status == "all" or r["status"] == status) and (not species or r["species"] == species)
                and (sexes is None or r["sex"] in sexes)]
        rows.sort(key=lambda r: _tag_key(r["tag"]))
        label = ", ".join(x for x in ((status if status != "all" else "any status"), species, sex) if x)
        if kind or since:
            tags = [r["tag"] for r in rows]
            if not tags:
                return f"No animals match ({label})."
            q = f"SELECT * FROM events WHERE tag IN ({','.join('?' * len(tags))})"
            args = list(tags)
            if kind:
                q, args = q + " AND kind=?", args + [kind]
            if since:
                q, args = q + " AND date>=?", args + [since]
            evs = conn.execute(q + " ORDER BY date DESC, id DESC LIMIT ?", args + [limit]).fetchall()
            head = f"Herd book events ({kind or 'all kinds'}{', since ' + since if since else ''}; {label}): {len(evs)}"
            return head + ("\n" + "\n".join(f"  tag {e['tag']}: {event_line(e)}" for e in evs) if evs else
                           "\nNothing logged matching that.")
        counts = {}
        for r in rows:
            counts[r["species"]] = counts.get(r["species"], 0) + 1
        head = f"Herd book ({label}): {len(rows)} animal{'s' if len(rows) != 1 else ''}" + \
            (" (" + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) + ")" if counts else "")
        return head + ("\n" + "\n".join(describe(r) for r in rows[:limit]) if rows else "") + \
            (f"\n...and {len(rows) - limit} more" if len(rows) > limit else "")
    except HerdError as e:
        return str(e)


# ─── memory ownership (skills/memory_pages.py consolidate) ───────────────────

_RECORD = re.compile(
    r"\b(weigh(?:s|ed|ing)?|\d[\d,.]*\s*(?:lb|lbs|kg)|treated|vaccinated|dewormed|wormed|drenched|injected|dosed|"
    r"\d+\s*(?:ml|cc)|castrated|banded|sold|died|dead|put down|euthani[sz]ed|born|calved|tagged|retagged|moved|"
    r"turned (?:out|in)|exposed|preg[- ]?checked|bred)\b", re.I)
_FUTURE = re.compile(r"\b(will|plans?|planned|to be|scheduled|going to|intends?|should|next|tomorrow|due)\b", re.I)


def owned_facts(facts, path=None, before_days=3, after_days=1):
    """Fact ids the herd book already holds, from [(id, 'YYYY-MM-DD', text)].
    A fact counts only when all three hold: it names an animal in the book (by
    tag or name), it reads as a past per-animal record (a weight, treatment,
    birth, move, sale, death...; plans are never counted), and the book has an
    event for that animal recorded within a few days of the fact. So nothing
    is dropped from the memory page that the book doesn't hold. Read-only;
    an empty or missing book gives an empty set."""
    conn = _read_only(path)
    if conn is None or not facts:
        return set()
    try:
        animals = conn.execute("SELECT tag, name FROM animals").fetchall()
        pats = []
        for r in animals:
            t = re.escape(r["tag"])
            p = rf"(?:#|\btag\s*#?\s*){t}\b" if r["tag"].isdigit() else rf"\b{t}\b"
            if r["name"]:
                p += rf"|\b{re.escape(r['name'])}\b"
            pats.append((r["tag"], re.compile(p)))
        out = set()
        for fid, day, text in facts:
            text = str(text or "")
            if not _RECORD.search(text) or _FUTURE.search(text):
                continue
            tags = [t for t, p in pats if p.search(text)]
            if not tags:
                continue
            try:
                d = date.fromisoformat(str(day)[:10])
            except ValueError:
                continue
            lo, hi = (d - timedelta(days=before_days)).isoformat(), (d + timedelta(days=after_days)).isoformat()
            q = (f"SELECT 1 FROM events WHERE tag IN ({','.join('?' * len(tags))}) AND substr(created_at,1,10) "
                 f"BETWEEN ? AND ? AND source NOT LIKE 'seed:%' AND NOT (kind='note' AND note LIKE "
                 f"'Record changed:%') LIMIT 1")
            if conn.execute(q, tags + [lo, hi]).fetchone():
                out.add(fid)
        return out
    finally:
        conn.close()
