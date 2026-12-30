"""
skills/job_search/store.py — the job search's record (27 Dec 2026)
==================================================================
data/memory/chip_job_search.db (CHIP_JOB_SEARCH_DB for tests). Everything is keyed by the PERSON
(the sender's name, lower case), so nobody reads or changes another's profile, searches, matches or
verdicts (the hours-log rule). Boards and postings are one shared pool, fetched once.

Profiles: one per person, every change a new version with the person's words verbatim and its source
(form F<n> | words | draft). Searches: named, per person, terms + profile overrides + a cadence; a change
is a new row in search_edits; nothing is deleted (status off / removed).
"""
import json
import os
import re
import sqlite3
import time
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))

LEVELS = ["Entry", "Mid", "Senior", "Staff / Lead", "Principal", "Manager", "Senior manager",
          "Director", "VP / Head of"]
EMPLOYMENT = ["Full-time", "Part-time", "Contract", "Internship"]
CADENCES = ("weekly", "daily", "off")

# name -> (kind, label). kind: text | bool | list | money | number | int | multi:<options>
FIELDS = {
    "looking_for": ("text", "What you're looking for, in your own words (the scoring reads this)"),
    "remote_ok": ("bool", "Fully remote roles"),
    "hybrid_ok": ("bool", "Hybrid roles inside your zone"),
    "onsite_ok": ("bool", "Onsite roles inside your zone"),
    "zone": ("list", "Places you'd go in for hybrid or onsite (towns or metros, comma separated)"),
    "excluded_states": ("list", "States to never consider (two letters, comma separated)"),
    "floor_remote": ("money", "Base pay floor, fully remote ($ a year)"),
    "floor_hybrid": ("money", "Base pay floor, hybrid or onsite ($ a year)"),
    "preferred_base": ("money", "Preferred base pay ($ a year)"),
    "current_tc": ("money", "Current total comp (optional; stays on the Pi)"),
    "tc_cut_ok_pct": ("number", "Largest pay cut you'd consider for the right role (%)"),
    "levels": ("multi:levels", "Levels to consider (none ticked = any)"),
    "title_terms": ("list", "Role words to look for (comma separated)"),
    "exclude_terms": ("list", "Title words that rule a role out (comma separated)"),
    "max_age_days": ("int", "Oldest posting to consider (days)"),
    "employment": ("multi:employment", "Employment types"),
    "strengths": ("text", "What you bring: the strengths roles should be matched to"),
    "avoid": ("text", "Red flags to weigh against a role (heavy travel, on-call, clearance, hours...)"),
    "comp_notes": ("text", "Pay factors to weigh, not filters (equity, bonus, sign-on)"),
    "rules": ("text", "Standing rules for Chip (for example: list remote roles first)"),
}
LIST_FIELDS = {k for k, v in FIELDS.items() if v[0] in ("list",) or v[0].startswith("multi:")}
OPTIONS = {"levels": LEVELS, "employment": EMPLOYMENT}

DEFAULTS = {"looking_for": "", "remote_ok": True, "hybrid_ok": True, "onsite_ok": False, "zone": [],
            "excluded_states": [], "floor_remote": None, "floor_hybrid": None, "preferred_base": None,
            "current_tc": None, "tc_cut_ok_pct": None, "levels": [], "title_terms": [], "exclude_terms": [],
            "max_age_days": 30, "employment": ["Full-time"], "strengths": "", "avoid": "", "comp_notes": "",
            "rules": ""}


class JobError(ValueError):
    pass


def db_path():
    return os.getenv("CHIP_JOB_SEARCH_DB") or os.path.join(_ROOT, "data", "memory", "chip_job_search.db")


SCHEMA = """
CREATE TABLE IF NOT EXISTS profiles (person TEXT NOT NULL, version INTEGER NOT NULL, data TEXT NOT NULL,
    words TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', at TEXT NOT NULL,
    PRIMARY KEY (person, version));
CREATE TABLE IF NOT EXISTS searches (id INTEGER PRIMARY KEY AUTOINCREMENT, person TEXT NOT NULL,
    name TEXT NOT NULL, terms TEXT NOT NULL DEFAULT '[]', overrides TEXT NOT NULL DEFAULT '{}',
    cadence TEXT NOT NULL DEFAULT 'weekly', status TEXT NOT NULL DEFAULT 'on', created TEXT NOT NULL,
    changed TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS search_edits (id INTEGER PRIMARY KEY AUTOINCREMENT, search_id INTEGER NOT NULL,
    before TEXT, after TEXT, words TEXT NOT NULL DEFAULT '', at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS boards (id INTEGER PRIMARY KEY AUTOINCREMENT, ats TEXT NOT NULL, slug TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', query TEXT NOT NULL DEFAULT '',
    added TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'on', last_ok TEXT, last_count INTEGER,
    fails INTEGER NOT NULL DEFAULT 0, last_error TEXT, extra TEXT NOT NULL DEFAULT '{}',
    UNIQUE (ats, slug));
CREATE TABLE IF NOT EXISTS postings (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE,
    ats TEXT NOT NULL, board TEXT NOT NULL DEFAULT '', ext_id TEXT NOT NULL DEFAULT '', url TEXT NOT NULL,
    title TEXT NOT NULL, company TEXT NOT NULL DEFAULT '', location TEXT NOT NULL DEFAULT '',
    loc_kind TEXT NOT NULL DEFAULT '', city TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '', employment TEXT NOT NULL DEFAULT '', pay_min INTEGER, pay_max INTEGER,
    pay_src TEXT NOT NULL DEFAULT '', posted TEXT, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
    closed TEXT, description TEXT NOT NULL DEFAULT '', dedupe TEXT NOT NULL DEFAULT '',
    also TEXT NOT NULL DEFAULT '[]');
CREATE INDEX IF NOT EXISTS postings_dedupe ON postings (dedupe);
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, started TEXT NOT NULL,
    finished TEXT, counts TEXT NOT NULL DEFAULT '{}', cost REAL NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS drops (run_id INTEGER NOT NULL, person TEXT NOT NULL, search_id INTEGER NOT NULL,
    posting_id INTEGER NOT NULL, reason TEXT NOT NULL, PRIMARY KEY (run_id, person, search_id, posting_id));
CREATE TABLE IF NOT EXISTS matches (person TEXT NOT NULL, posting_id INTEGER NOT NULL, search_id INTEGER NOT NULL,
    run_id INTEGER, score INTEGER, fit TEXT NOT NULL DEFAULT '{}', comp TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'new', first_matched TEXT NOT NULL, sent TEXT, verdict TEXT, why TEXT,
    verdict_at TEXT, PRIMARY KEY (person, posting_id));
CREATE TABLE IF NOT EXISTS seen (person TEXT NOT NULL, req TEXT NOT NULL, url TEXT NOT NULL DEFAULT '',
    dedupe TEXT NOT NULL DEFAULT '', why TEXT NOT NULL DEFAULT '', posting_id INTEGER, added TEXT NOT NULL,
    PRIMARY KEY (person, req));
CREATE INDEX IF NOT EXISTS seen_url ON seen (person, url);
CREATE INDEX IF NOT EXISTS seen_dedupe ON seen (person, dedupe);
CREATE TABLE IF NOT EXISTS robots (origin TEXT PRIMARY KEY, status INTEGER NOT NULL, body TEXT NOT NULL DEFAULT '',
    fetched TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS mail_seen (source TEXT NOT NULL, msg_id TEXT NOT NULL, subject TEXT NOT NULL DEFAULT '',
    roles INTEGER NOT NULL DEFAULT 0, at TEXT NOT NULL, PRIMARY KEY (source, msg_id));
CREATE TABLE IF NOT EXISTS page_opened (key TEXT PRIMARY KEY, outcome TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS digests (id INTEGER PRIMARY KEY AUTOINCREMENT, person TEXT NOT NULL,
    run_id INTEGER, text TEXT NOT NULL, posting_ids TEXT NOT NULL DEFAULT '[]', created TEXT NOT NULL,
    claimed TEXT, sent TEXT, outcome TEXT);
"""


def connect(path=None):
    p = path or db_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    c = sqlite3.connect(p, timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def person_of(sender):
    try:
        from chip_config import name_by_phone
        return (name_by_phone(sender, "") or "").lower()
    except Exception:
        return ""


# ─── values ───────────────────────────────────────────────────────────────────

def parse_money(v):
    """140000 from 140000, "140k", "$140,000", "1.2m"; None for empty; JobError otherwise."""
    if v is None or str(v).strip() in ("", "none", "null", "-"):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip().lower().replace(",", "").replace("$", "").replace(" ", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(k|m)?(?:/?(?:yr|year|a year))?", s)
    if not m:
        raise JobError(f"'{v}' is not an amount")
    n = float(m.group(1)) * {"k": 1000, "m": 1_000_000, None: 1}[m.group(2)]
    return int(round(n))


def parse_bool(v):
    if isinstance(v, bool):
        return v
    s = str(v or "").strip().lower()
    if s in ("yes", "y", "true", "1", "on", "ok"):
        return True
    if s in ("no", "n", "false", "0", "off"):
        return False
    raise JobError(f"'{v}' is not yes or no")


def parse_list(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        items = [str(x) for x in v]
    else:
        items = re.split(r"[,;\n]+", str(v))
    out = []
    for x in items:
        x = re.sub(r"\s+", " ", x).strip()
        if x and x.lower() not in [o.lower() for o in out]:
            out.append(x[:80])
    return out[:60]


def coerce(field, v):
    if field not in FIELDS:
        raise JobError(f"no profile field '{field}' (fields: {', '.join(FIELDS)})")
    kind = FIELDS[field][0]
    if kind == "text":
        return str(v or "").strip()[:2000]
    if kind == "bool":
        return parse_bool(v)
    if kind == "money":
        return parse_money(v)
    if kind == "number":
        if v in (None, ""):
            return None
        try:
            return float(str(v).replace("%", "").strip())
        except ValueError:
            raise JobError(f"'{v}' is not a number")
    if kind == "int":
        if v in (None, ""):
            return None
        try:
            return int(float(str(v).strip()))
        except ValueError:
            raise JobError(f"'{v}' is not a whole number")
    if kind == "list":
        items = parse_list(v)
        if field == "excluded_states":
            bad = [x for x in items if not re.fullmatch(r"[A-Za-z]{2}", x)]
            if bad:
                raise JobError(f"states are two letters ({', '.join(bad)})")
            items = [x.upper() for x in items]
        return items
    if kind.startswith("multi:"):
        opts = OPTIONS[kind.split(":", 1)[1]]
        got = []
        for x in parse_list(v):
            hit = next((o for o in opts if o.lower() == x.lower()), None)
            if hit is None:
                raise JobError(f"'{x}' is not one of: {', '.join(opts)}")
            if hit not in got:
                got.append(hit)
        return got
    raise JobError(f"unknown kind {kind}")


# ─── profiles ─────────────────────────────────────────────────────────────────

def profile(c, person):
    """(data with defaults filled, version or 0)."""
    r = c.execute("SELECT data, version FROM profiles WHERE person=? ORDER BY version DESC LIMIT 1",
                  (person,)).fetchone()
    data = dict(DEFAULTS)
    if r:
        data.update(json.loads(r["data"]))
        return data, r["version"]
    return data, 0


def save_profile(c, person, data, words="", source=""):
    _, ver = profile(c, person)
    clean = {k: data.get(k, DEFAULTS[k]) for k in FIELDS}
    c.execute("INSERT INTO profiles (person, version, data, words, source, at) VALUES (?,?,?,?,?,?)",
              (person, ver + 1, json.dumps(clean), (words or "")[:2000], source, now_iso()))
    c.commit()
    return ver + 1


def apply_changes(data, changes):
    """[{field, op: set|add|remove, value}] onto a copy of data; JobError on anything wrong."""
    out = dict(data)
    if not isinstance(changes, list) or not changes:
        raise JobError("say what to change (field and value)")
    done = []
    for ch in changes:
        if not isinstance(ch, dict):
            raise JobError("each change needs a field and a value")
        f = str(ch.get("field") or "").strip().lower()
        op = str(ch.get("op") or "set").strip().lower()
        if f not in FIELDS:
            raise JobError(f"no profile field '{f}' (fields: {', '.join(FIELDS)})")
        if op in ("add", "remove"):
            if f not in LIST_FIELDS:
                raise JobError(f"{f} is not a list; use set")
            vals = coerce(f, ch.get("value"))
            cur = list(out.get(f) or [])
            low = [x.lower() for x in cur]
            if op == "add":
                cur += [v for v in vals if v.lower() not in low]
            else:
                rm = {v.lower() for v in vals}
                missing = [v for v in vals if v.lower() not in low]
                if missing:
                    raise JobError(f"{', '.join(missing)} not in {f}")
                cur = [x for x in cur if x.lower() not in rm]
            out[f] = cur
        elif op == "set":
            out[f] = coerce(f, ch.get("value"))
        else:
            raise JobError(f"op is set, add or remove (got {op})")
        done.append(f)
    return out, done


def show_value(field, v):
    kind = FIELDS[field][0]
    if v in (None, "", []):
        return "(not set)"
    if kind == "bool":
        return "yes" if v else "no"
    if kind == "money":
        return f"${int(v):,}"
    if kind == "number":
        return f"{v:g}"
    if isinstance(v, list):
        return ", ".join(str(x) for x in v)
    return str(v)


def profile_text(data, version):
    head = f"Job profile (version {version}):" if version else "No job profile yet. Defaults:"
    return head + "\n" + "\n".join(f"- {k}: {show_value(k, data.get(k))}" for k in FIELDS)


# ─── searches ─────────────────────────────────────────────────────────────────

def searches(c, person, include_off=True):
    q = "SELECT * FROM searches WHERE person=? AND status!='removed'"
    if not include_off:
        q += " AND status='on' AND cadence!='off'"
    return c.execute(q + " ORDER BY id", (person,)).fetchall()


def find_search(c, person, ref):
    ref = str(ref or "").strip()
    m = re.fullmatch(r"[Ss]?(\d+)", ref)
    if m:
        r = c.execute("SELECT * FROM searches WHERE id=? AND person=? AND status!='removed'",
                      (int(m.group(1)), person)).fetchone()
        if r:
            return r
    rows = [r for r in searches(c, person) if r["name"].lower() == ref.lower()]
    if not rows:
        rows = [r for r in searches(c, person) if ref and ref.lower() in r["name"].lower()]
    if len(rows) == 1:
        return rows[0]
    if not rows:
        raise JobError(f"no search '{ref}' of yours")
    raise JobError(f"'{ref}' matches {', '.join('S%d %s' % (r['id'], r['name']) for r in rows)}; say which")


def _search_row_json(r):
    return json.dumps({k: r[k] for k in ("name", "terms", "overrides", "cadence", "status")})


def add_search(c, person, name, terms, cadence="weekly", overrides=None, words=""):
    name = re.sub(r"\s+", " ", str(name or "")).strip()[:60]
    if not name:
        raise JobError("a search needs a name")
    if any(r["name"].lower() == name.lower() for r in searches(c, person)):
        raise JobError(f"you already have a search called '{name}'")
    terms = parse_list(terms)
    if not terms:
        raise JobError("a search needs at least one term")
    cadence = (cadence or "weekly").lower()
    if cadence not in CADENCES:
        raise JobError(f"cadence is {', '.join(CADENCES)}")
    ov = {}
    if overrides:
        _, _ = apply_changes(DEFAULTS, overrides)        # validates
        for ch in overrides:
            ov[str(ch["field"]).lower()] = coerce(str(ch["field"]).lower(), ch.get("value"))
    t = now_iso()
    cur = c.execute("INSERT INTO searches (person, name, terms, overrides, cadence, status, created, changed) "
                    "VALUES (?,?,?,?,?,?,?,?)", (person, name, json.dumps(terms), json.dumps(ov), cadence,
                                                 "on", t, t))
    sid = cur.lastrowid
    r = c.execute("SELECT * FROM searches WHERE id=?", (sid,)).fetchone()
    c.execute("INSERT INTO search_edits (search_id, before, after, words, at) VALUES (?,?,?,?,?)",
              (sid, None, _search_row_json(r), words[:2000], t))
    c.commit()
    return sid


def change_search(c, person, ref, *, name=None, terms=None, add_terms=None, remove_terms=None,
                  cadence=None, overrides=None, clear_overrides=None, status=None, words=""):
    r = find_search(c, person, ref)
    before = _search_row_json(r)
    new = {"name": r["name"], "terms": json.loads(r["terms"]), "overrides": json.loads(r["overrides"]),
           "cadence": r["cadence"], "status": r["status"]}
    if name:
        new["name"] = re.sub(r"\s+", " ", str(name)).strip()[:60]
    if terms is not None:
        new["terms"] = parse_list(terms)
    if add_terms:
        low = [x.lower() for x in new["terms"]]
        new["terms"] += [x for x in parse_list(add_terms) if x.lower() not in low]
    if remove_terms:
        rm = {x.lower() for x in parse_list(remove_terms)}
        new["terms"] = [x for x in new["terms"] if x.lower() not in rm]
    if not new["terms"]:
        raise JobError("a search needs at least one term")
    if cadence:
        if cadence.lower() not in CADENCES:
            raise JobError(f"cadence is {', '.join(CADENCES)}")
        new["cadence"] = cadence.lower()
    if overrides:
        base = dict(DEFAULTS)
        base.update(new["overrides"])
        changed, fields = apply_changes(base, overrides)
        for f in fields:
            new["overrides"][f] = changed[f]
    for f in clear_overrides or []:
        new["overrides"].pop(str(f).lower(), None)
    if status:
        if status not in ("on", "off", "removed"):
            raise JobError("status is on, off or removed")
        new["status"] = status
    t = now_iso()
    c.execute("UPDATE searches SET name=?, terms=?, overrides=?, cadence=?, status=?, changed=? WHERE id=?",
              (new["name"], json.dumps(new["terms"]), json.dumps(new["overrides"]), new["cadence"],
               new["status"], t, r["id"]))
    r2 = c.execute("SELECT * FROM searches WHERE id=?", (r["id"],)).fetchone()
    c.execute("INSERT INTO search_edits (search_id, before, after, words, at) VALUES (?,?,?,?,?)",
              (r["id"], before, _search_row_json(r2), (words or "")[:2000], t))
    c.commit()
    return r2


def effective(c, person, search_row):
    """The profile with this search's overrides on top."""
    data, _ = profile(c, person)
    data.update(json.loads(search_row["overrides"] or "{}"))
    return data


def search_text(r):
    ov = json.loads(r["overrides"] or "{}")
    bits = [f"S{r['id']} {r['name']} ({r['cadence']}{'' if r['status'] == 'on' else ', ' + r['status']})",
            "  terms: " + ", ".join(json.loads(r["terms"]))]
    if ov:
        bits.append("  overrides: " + "; ".join(f"{k} = {show_value(k, v)}" for k, v in ov.items()))
    return "\n".join(bits)


# ─── the "already seen" list: canceled / no-interest roles are not re-scored; entries expire after seen_days ──
# Every role scored for a person goes on their list, keyed three ways: the board's req id (ats:board:id), the URL
# without its query string, and company + title + kind. A repost under a new req id or URL is then not scored
# again. His verdicts update the entry (and restart its clock). Entries older than seen_days (config, 90) are
# dropped at the start of each run. A role that was scored keeps its matches row either way, so the SAME posting
# is never scored twice; the list is what catches reposts.

# Query parameters that only track where a click came from. Everything else in a query is kept: many boards
# name the role there (a company page's ?gh_jid=, a ?sID=), and dropping the whole query once made all of one
# board's roles a single URL (27 Dec: 722 of one board's roles on one address). An unknown tracker kept costs
# one re-score; a role id dropped would hide every other role on that page.
TRACKING = re.compile(r"^(utm_.*|gh_src|source|src|ref|referrer|refid|trk|trackingid|fbclid|gclid|mc_cid|mc_eid|"
                      r"_hsenc|_hsmi|lever-source|lever-origin|lever-via|uid)$", re.I)


def norm_url(u):
    """host + path + the query without trackers (sorted), for matching the same role across runs."""
    from urllib.parse import parse_qsl, urlencode, urlsplit
    try:
        x = urlsplit(str(u or "").strip())
    except ValueError:
        return ""
    if not x.netloc:
        return ""
    q = sorted((k, v) for k, v in parse_qsl(x.query, keep_blank_values=True) if not TRACKING.match(k))
    return f"{x.netloc.lower()}{x.path.rstrip('/')}" + (f"?{urlencode(q)}" if q else "")


def mark_seen(c, person, posting, why):
    """Put a posting row on the person's list (or refresh it with a new reason)."""
    c.execute("INSERT OR REPLACE INTO seen (person, req, url, dedupe, why, posting_id, added) VALUES (?,?,?,?,?,?,?)",
              (person, posting["key"], norm_url(posting["url"]), posting["dedupe"] or "", str(why)[:120],
               posting["id"], now_iso()))


def seen_hit(c, person, posting):
    """The list entry a posting matches (by req id, URL or company+title+kind), else None."""
    u = norm_url(posting["url"])
    return c.execute("SELECT * FROM seen WHERE person=? AND (req=? OR (url!='' AND url=?) OR (dedupe!='' AND "
                     "dedupe=?)) LIMIT 1", (person, posting["key"], u, posting["dedupe"] or "")).fetchone()


def prune_seen(c, days):
    cut = datetime.fromtimestamp(time.time() - float(days) * 86400).isoformat(timespec="seconds")
    n = c.execute("DELETE FROM seen WHERE added < ?", (cut,)).rowcount
    c.execute("DELETE FROM page_opened WHERE at < ?", (cut,))
    c.commit()
    return n
