"""
skills/training.py — the training log (25 Dec 2026)
====================================================
An accurate training history that memory never condenses; logged by text.

  training_log  one tool for every household member, their OWN sessions only (no person field: the person
                is the sender). log (what they did, their words kept verbatim) / as_planned ("did today's as
                written": code fills the row from the plan) / change / void / list / best / plan / week /
                export. Writes only in a turn that began with the person's own Signal message and hasn't read
                outside content (provenance.memory_edit_allowed, as the hours log and the herd book).
  plan          a person's plan workbook, read-only (config/training.yaml: plans: <name>: path). The Plan
                sheet has a header row starting "Week" with a "Monday" column and one column per training
                day ("Mon: swim", "Sat: ruck", ...); Lifts and Goals sheets are read when present. The
                workbook is never written (it lives in the synced folders).
  context_line  today's planned session and what's logged today, for the per-message context.
  command       the `train:` backstop, code only.

The record is append-only: a change adds a new row that points back at the one it replaces, a void is a
status; nothing is deleted and their words are never edited. Rows never go into memory facts: the
history IS this table (remember_fact and the thread writer are told so).
"""
import asyncio
import os
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

KINDS = ["run", "ruck", "lift", "calisthenics", "test", "other"]
STATUSES = ["done", "partial", "skipped"]
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
EARLIEST = date(2020, 1, 1)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY, person TEXT NOT NULL, day TEXT NOT NULL,
    kind TEXT NOT NULL, status TEXT NOT NULL,              -- done | partial | skipped | void
    plan_week INTEGER, planned TEXT,
    miles REAL, seconds INTEGER, load_lb REAL, laps REAL,
    words TEXT NOT NULL, note TEXT,                         -- words: what they said, verbatim
    source TEXT NOT NULL,                                   -- text | plan | command | watch
    replaces INTEGER, replaced_by INTEGER, created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS sessions_person ON sessions (person, day);
CREATE TABLE IF NOT EXISTS sets (
    id INTEGER PRIMARY KEY, session INTEGER NOT NULL, exercise TEXT NOT NULL, set_no INTEGER,
    reps INTEGER, weight_lb REAL, seconds INTEGER, miles REAL, note TEXT);
CREATE INDEX IF NOT EXISTS sets_session ON sets (session);
CREATE INDEX IF NOT EXISTS sets_exercise ON sets (exercise);
"""


class TrainingError(ValueError):
    pass


def db_path():
    return os.getenv("CHIP_TRAINING_DB") or os.path.join(_ROOT, "data", "memory", "chip_training.db")


def connect(path=None):
    p = path or db_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    c = sqlite3.connect(p, timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def person_of(sender):
    try:
        from chip_config import name_by_phone
        return (name_by_phone(sender, "") or "").lower()
    except Exception:
        return ""


# ─── numbers and times ────────────────────────────────────────────────────────

def parse_time(v):
    """Seconds from "31:40", "1:02:03", "47 min", 47 (minutes) or "45s"; None when empty."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return int(round(float(v) * 60))
    s = str(v).strip().lower()
    m = re.fullmatch(r"(\d+):(\d{1,2})(?::(\d{1,2}))?", s)
    if m:
        a, b, c_ = int(m.group(1)), int(m.group(2)), m.group(3)
        return a * 3600 + b * 60 + int(c_) if c_ is not None else a * 60 + b
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(h|hr|hrs|hours?|m|min|mins|minutes?|s|sec|secs|seconds?)", s)
    if m:
        n, u = float(m.group(1)), m.group(2)[0]
        return int(round(n * (3600 if u == "h" else 60 if u == "m" else 1)))
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return int(round(float(s) * 60))
    raise TrainingError(f"can't read the time {v!r} (say it like 31:40 or 47 min)")


def clock(seconds):
    if seconds is None:
        return ""
    h, r = divmod(int(seconds), 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _num(v, name, lo, hi, integer=False):
    if v is None or v == "":
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        raise TrainingError(f"{name} must be a number, not {v!r}")
    if not lo <= n <= hi:
        raise TrainingError(f"{name} {v} is outside {lo}-{hi}")
    return int(round(n)) if integer else n


def parse_day(v, today, future_ok=False):
    if v in (None, "", "today"):
        return today
    s = str(v).strip().lower()
    if s == "yesterday":
        return today - timedelta(days=1)
    try:
        d = date.fromisoformat(s[:10])
    except ValueError:
        raise TrainingError(f"the date {v!r} should be YYYY-MM-DD")
    if d > today and not future_ok:
        raise TrainingError(f"{d} is in the future")
    if d < EARLIEST:
        raise TrainingError(f"{d} is too far back")
    return d


# ─── the plan workbook (read-only) ────────────────────────────────────────────

_PLAN_CACHE = {}


def plan_path(person):
    """The person's plan workbook from config/training.yaml (CHIP_TRAINING_CONFIG overrides), or ''."""
    cfg = os.getenv("CHIP_TRAINING_CONFIG") or os.path.join(_ROOT, "config", "training.yaml")
    try:
        import yaml
        with open(cfg) as f:
            plans = (yaml.safe_load(f) or {}).get("plans") or {}
    except Exception:
        return ""
    p = str(((plans.get(person) or {}).get("path")) or "")
    if p and not os.path.isabs(p):
        p = os.path.join(_ROOT, p)
    return p if p and os.path.isfile(p) else ""


def _cells(r):
    return [x for x in (r or ()) if x not in (None, "")]


def _tables(rows):
    """[(header, body rows)]: a header is a row of 2+ cells whose first is text; its body runs while rows
    have 2+ cells. A one-cell row (a note) or a blank row ends a table."""
    out, i = [], 0
    while i < len(rows):
        r = rows[i]
        if len(_cells(r)) >= 2 and isinstance(r[0], str) and r[0].strip():
            head = [str(x or "").strip() for x in r]
            body, j = [], i + 1
            while j < len(rows) and len(_cells(rows[j])) >= 2:
                body.append(list(rows[j]))
                j += 1
            out.append((head, body))
            i = j
        else:
            i += 1
    return out


def _as_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _rows_dicts(head, body):
    return [{head[i]: r[i] for i in range(min(len(head), len(r))) if head[i] and r[i] not in (None, "")}
            for r in body if r and r[0] not in (None, "")]


def load_plan(person):
    """The person's plan workbook, cached by modification time; None when there is no plan.
    {"weeks": [{week, monday, phase, focus, days: {"tue": (header, text)}, extra}],
     "lifts": [{Lift, Start, ...}], "lift_weeks": {week: {column: value}},
     "goals": [{Goal, Target, ...}], "tests": [{Test, Week, Aim, Day}]}"""
    path = plan_path(person)
    if not path:
        return None
    key = (path, os.path.getmtime(path))
    if key in _PLAN_CACHE:
        return _PLAN_CACHE[key]
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    out = {"weeks": [], "lifts": [], "lift_weeks": {}, "goals": [], "tests": [], "path": path}
    try:
        sheets = {ws.title.lower(): [list(r) for r in ws.iter_rows(values_only=True)] for ws in wb.worksheets}
    finally:
        wb.close()
    for head, body in _tables(sheets.get("plan", [])):
        low = [x.lower() for x in head]
        if low[0] != "week" or "monday" not in low:
            continue
        i_mon = low.index("monday")
        day_cols = {x[:3]: i for i, x in enumerate(low) if x[:3] in DAYS and ":" in x}
        for r in body:
            mon = _as_date(r[i_mon]) if i_mon < len(r) else None
            if mon is None:
                continue
            try:
                wk = {"week": int(float(r[0])), "monday": mon, "days": {}, "extra": {}}
            except (TypeError, ValueError):
                continue
            for i, x in enumerate(low):
                if i >= len(r) or r[i] in (None, ""):
                    continue
                if x in ("phase", "focus"):
                    wk[x] = str(r[i]).strip()
                elif i in day_cols.values():
                    wk["days"][x[:3]] = (head[i], str(r[i]).strip())
                elif i not in (0, i_mon):
                    wk["extra"][head[i]] = r[i]
            out["weeks"].append(wk)
        break
    for head, body in _tables(sheets.get("lifts", [])):
        first = head[0].lower()
        if first == "lift":
            out["lifts"] = _rows_dicts(head, body)
        elif first == "week":
            for d in _rows_dicts(head, body):
                try:
                    w = int(float(d.get(head[0])))
                except (TypeError, ValueError):
                    continue
                out["lift_weeks"][w] = {k: v for k, v in d.items() if k.lower() not in ("week", "monday")
                                        and not k.lower().startswith("missed") and v not in (True, False)}
    for head, body in _tables(sheets.get("goals", [])):
        first = head[0].lower()
        if first == "goal":
            out["goals"] = _rows_dicts(head, body)
        elif first == "test":
            out["tests"] = _rows_dicts(head, body)
    _PLAN_CACHE.clear()
    _PLAN_CACHE[key] = out
    return out


_LAP = re.compile(r"(\d+(?:\.\d+)?)\s*laps?\s*\((\d+(?:\.\d+)?)\s*mi", re.I)


def lap_miles(person):
    """A lap's distance as the plan writes it ("1 lap (2 miles)", "2 laps (4 miles)"): the most common
    per-lap figure across the plan's cells, or None."""
    plan = load_plan(person)
    if not plan:
        return None
    seen = {}
    for wk in plan["weeks"]:
        for _, text in wk["days"].values():
            for n, mi in _LAP.findall(_defrac(text)):
                if float(n) > 0:
                    per = round(float(mi) / float(n), 2)
                    seen[per] = seen.get(per, 0) + 1
    return max(seen, key=seen.get) if seen else None


DERIVED = "miles from the plan's "


def _lap_fill(person, kind, laps, miles, note):
    """A ruck given in laps with no miles takes the plan's lap distance, and the row says so. Rucks only: a
    'lap' of a run (a track) is another distance."""
    if kind == "ruck" and laps and not miles:
        per = lap_miles(person)
        if per:
            note = "; ".join(x for x in (note, f"{DERIVED}{per:g}-mile lap") if x)
            return round(laps * per, 2), note
    return miles, note


def _strip_derived(note):
    parts = [x for x in (note or "").split("; ") if x and not x.startswith(DERIVED)]
    return "; ".join(parts) or None


_FRACTIONS = {"½": ".5", "¼": ".25", "¾": ".75"}


def _defrac(t):
    """'1½ laps' -> '1.5 laps', '½ mile' -> '0.5 mile'."""
    t = t or ""
    for f, dec in _FRACTIONS.items():
        t = re.sub(r"(\d+)" + f, lambda m: m.group(1) + dec, t)
        t = t.replace(f, "0" + dec)
    return t


_CELL_LB = re.compile(r"(\d+(?:\.\d+)?)\s*lb\b", re.I)
_CELL_LAPS = re.compile(r"(\d+(?:\.\d+)?)\s*laps?\b", re.I)
_CELL_MI = re.compile(r"(\d+(?:\.\d+)?)\s*mi(?:les?)?\b", re.I)
_CELL_KM = re.compile(r"(\d+(?:\.\d+)?)\s*k\b(?!g)", re.I)
KM_MI = 0.621371


def _not_a_rep(t, m):
    """'4 x 2 miles at tempo' is a repeat's length, not the distance done."""
    return not re.search(r"x\s*$", t[:m.start()])


def cell_numbers(text):
    """Load, laps and miles a plan cell states outright ("20 lb (two bags), 1 lap (1.5 miles)",
    "Long run: 5 miles", "10k time trial"). The first figure of each is the one that counts (a load is written
    total first: "30 lb (a vest plus 5 lb of water)"). A target time ("aim under 40:00") is not what was
    done, so never read."""
    t = _defrac(text)
    lb, laps = _CELL_LB.search(t), _CELL_LAPS.search(t)
    mi = next((float(m.group(1)) for m in _CELL_MI.finditer(t) if _not_a_rep(t, m)), None)
    if mi is None:
        km = next((float(m.group(1)) for m in _CELL_KM.finditer(t) if _not_a_rep(t, m)), None)
        mi = round(km * KM_MI, 2) if km else None
    return {"load_lb": float(lb.group(1)) if lb else None,
            "laps": float(laps.group(1)) if laps and _not_a_rep(t, laps) else None, "miles": mi}


def plan_for(person, d):
    """(week dict, day key, (header, text) or None) for a date; (None, key, None) outside the plan."""
    plan = load_plan(person)
    k = DAYS[d.weekday()]
    if not plan:
        return None, k, None
    for wk in plan["weeks"]:
        if wk["monday"] <= d < wk["monday"] + timedelta(days=7):
            return wk, k, wk["days"].get(k)
    return None, k, None


def kind_of(header, text):
    """The session kind from the plan column ("Sat: ruck", "Tue: lift"). A "TEST:" cell keeps its column's
    kind (a ruck test is a ruck, so it counts in the fastest rucks); "test" only when the column names none."""
    h = (header or "").lower().split(":", 1)[-1]
    if "ruck" in h:
        return "ruck"
    if "run" in h:
        return "run"
    if any(w in h for w in ("leg", "upper", "lift", "strength", "body")):
        return "lift"
    if "calisthen" in h:
        return "calisthenics"
    return "test" if (text or "").strip().lower().startswith("test") else "other"


def _fmt(v):
    if isinstance(v, float) and 0 < v <= 1:
        return f"{v:.0%}"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (datetime, date)):
        return f"{v:%d %b}"
    return str(v).strip()


def plan_text(person, d, full=False):
    """What the plan has for a date, one line ('' outside the plan). full adds the week's lift numbers on a
    lifting day, the week's other columns (e.g. a percentage column) and any test dated that day."""
    wk, k, cell = plan_for(person, d)
    if wk is None:
        return ""
    head = f"Week {wk['week']}" + (f", {wk['phase']}" if wk.get("phase") else "")
    if cell is None:
        return f"{d:%a %d %b}: rest day ({head})."
    text = f"{d:%a %d %b} ({head}): {cell[1]}"
    if not full:
        return text
    plan = load_plan(person)
    extra = []
    if kind_of(cell[0], "") == "lift":           # by the column (Tue: lift), not a TEST: prefix
        lw = plan["lift_weeks"].get(wk["week"])
        if lw:
            extra.append("Lifts this week: " + "; ".join(f"{c} {_fmt(v)}" for c, v in lw.items()))
    for c, v in wk["extra"].items():
        extra.append(f"{c}: {_fmt(v)}")
    for t in plan["tests"]:
        if _as_date(t.get("Day")) == d:
            items = list(t.items())
            rest = "; ".join(f"{c.lower()}: {_fmt(v)}" for c, v in items[1:] if c.lower() not in ("day", "week"))
            extra.append(f"Test: {_fmt(items[0][1])}" + (f" ({rest})" if rest else ""))
    if wk.get("focus"):
        extra.append(f"Week focus: {wk['focus']}")
    return text + ("\n" + "\n".join(extra) if extra else "")


# ─── writing ──────────────────────────────────────────────────────────────────

def _inbound_words(given):
    """Their message verbatim: the turn's own text when there is one (so the record is what they
    typed, not the model's paraphrase), else what the model passed."""
    try:
        from skills import send_gate
        t = send_gate.raw()
        if t is not None and (t.text or "").strip() and getattr(t, "origin", None) == "signal":
            return t.text.strip()
    except Exception:
        pass
    return (given or "").strip()


def _sets(c, sid, sets):
    n = 0
    for i, s in enumerate(sets or []):
        s = dict(s or {})
        ex = str(s.get("exercise") or "").strip()
        if not ex:
            raise TrainingError("every set needs its exercise")
        count = _num(s.get("sets"), "sets", 1, 50, True) or 1
        for _ in range(count):
            n += 1
            c.execute("INSERT INTO sets (session, exercise, set_no, reps, weight_lb, seconds, miles, note) "
                      "VALUES (?,?,?,?,?,?,?,?)",
                      (sid, ex.lower(), n, _num(s.get("reps"), "reps", 0, 1000, True),
                       _num(s.get("weight_lb"), "weight", 0, 2000), parse_time(s.get("time")),
                       _num(s.get("miles"), "miles", 0, 100), (s.get("note") or None)))
    return n


def _insert(c, person, d, kind, status, words, source, plan_week=None, planned=None, miles=None,
            seconds=None, load_lb=None, laps=None, note=None, replaces=None):
    cur = c.execute(
        "INSERT INTO sessions (person, day, kind, status, plan_week, planned, miles, seconds, load_lb, laps, "
        "words, note, source, replaces, created) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (person, d.isoformat(), kind, status, plan_week, planned, miles, seconds, load_lb, laps, words, note,
         source, replaces, datetime.now().isoformat(timespec="seconds")))
    return cur.lastrowid


def _check_kind_status(kind, status):
    kind = (kind or "other").lower()
    if kind not in KINDS:
        raise TrainingError(f"kind must be one of {', '.join(KINDS)}")
    status = (status or "done").lower()
    if status not in STATUSES:
        raise TrainingError(f"status must be one of {', '.join(STATUSES)}")
    return kind, status


def log(c, person, a, now=None, source="text"):
    today = (now or datetime.now()).date()
    d = parse_day(a.get("date"), today)
    kind, status = _check_kind_status(a.get("kind"), a.get("status"))
    words = _inbound_words(a.get("words"))
    if not words:
        raise TrainingError("say what was done")
    wk, _, cell = plan_for(person, d)
    miles, laps = _num(a.get("miles"), "miles", 0, 100), _num(a.get("laps"), "laps", 0, 100)
    miles, note = _lap_fill(person, kind, laps, miles, a.get("note"))
    sid = _insert(c, person, d, kind, status, words, source,
                  plan_week=wk["week"] if wk else None, planned=cell[1] if cell else None,
                  miles=miles, seconds=parse_time(a.get("time")),
                  load_lb=_num(a.get("load_lb"), "load", 0, 300), laps=laps, note=note or None)
    n = _sets(c, sid, a.get("sets"))
    c.commit()
    return f"Logged W{sid}: {_summary(c, sid)}" + (f" ({n} set{'s' if n != 1 else ''})" if n else "") + "."


def as_planned(c, person, a, now=None):
    today = (now or datetime.now()).date()
    d = parse_day(a.get("date"), today)
    wk, k, cell = plan_for(person, d)
    if wk is None:
        raise TrainingError(f"there's no plan session for {d} (the plan doesn't cover that date)")
    if cell is None:
        raise TrainingError(f"{d:%a %d %b} is a rest day in the plan")
    changes = (a.get("changes") or "").strip()
    words = _inbound_words(a.get("words")) or "as planned"
    status = "partial" if changes else "done"
    kind = kind_of(cell[0], cell[1])
    given = {"miles": _num(a.get("miles"), "miles", 0, 100), "load_lb": _num(a.get("load_lb"), "load", 0, 300),
             "laps": _num(a.get("laps"), "laps", 0, 100)}
    if not changes:                      # as written: the cell's own numbers, unless they said otherwise
        for k_, v in cell_numbers(cell[1]).items():
            if given[k_] is None and v is not None:
                given[k_] = v
    if kind_of(cell[0], "") == "lift" and not a.get("sets"):
        lw = (load_plan(person) or {}).get("lift_weeks", {}).get(wk["week"])
        if lw:
            raise TrainingError(
                "a lifting day needs its sets. This week's plan: " +
                "; ".join(f"{c_} {_fmt(v)}" for c_, v in lw.items()) +
                ". Call as_planned again with sets [{exercise, sets, reps, weight_lb}] for what they did today")
    miles, note = (given["miles"], changes or None)
    if kind == "ruck":
        miles, note = _lap_fill(person, kind, given["laps"], given["miles"], note)
    sid = _insert(c, person, d, kind, status, words, "plan",
                  plan_week=wk["week"], planned=plan_text(person, d, full=True), note=note,
                  miles=miles, seconds=parse_time(a.get("time")), load_lb=given["load_lb"], laps=given["laps"])
    n = _sets(c, sid, a.get("sets"))
    c.commit()
    return (f"Logged W{sid} as planned ({status}): {_summary(c, sid)}" + (f" ({n} set{'s' if n != 1 else ''})"
            if n else "") + f". Plan: Week {wk['week']}: {cell[1]}" + (f" Changes: {changes}" if changes else "") + ".")


def _own(c, person, ref):
    m = re.fullmatch(r"\s*[Ww]?(\d+)\s*", str(ref or ""))
    if not m:
        raise TrainingError("name the entry as W<n>")
    r = c.execute("SELECT * FROM sessions WHERE id=?", (int(m.group(1)),)).fetchone()
    if r is None or r["person"] != person:
        raise TrainingError(f"there's no W{m.group(1)} of yours")
    if r["replaced_by"]:
        raise TrainingError(f"W{r['id']} was already replaced by W{r['replaced_by']}; change that one")
    return r


def change(c, person, a, now=None):
    old = _own(c, person, a.get("id"))
    if a.get("void"):
        if old["status"] == "void":
            return f"W{old['id']} was already void."
        c.execute("UPDATE sessions SET status='void' WHERE id=?", (old["id"],))
        c.commit()
        return f"Voided W{old['id']} (kept on record, left out of totals)."
    today = (now or datetime.now()).date()
    d = parse_day(a.get("date"), today) if a.get("date") else date.fromisoformat(old["day"])
    kind, status = _check_kind_status(a.get("kind") or old["kind"], a.get("status") or
                                      (old["status"] if old["status"] != "void" else "done"))
    words = _inbound_words(a.get("words")) or old["words"]
    pick = lambda k, conv: conv(a.get(k)) if a.get(k) not in (None, "") else old[k if k != "time" else "seconds"]
    laps = pick("laps", lambda v: _num(v, "laps", 0, 100))
    miles = pick("miles", lambda v: _num(v, "miles", 0, 100))
    note = a.get("note") or old["note"]
    derived = DERIVED in (old["note"] or "")
    if derived and a.get("miles") in (None, "") and (laps != old["laps"] or kind != old["kind"]):
        miles, note = _lap_fill(person, kind, laps, None, _strip_derived(note))   # the old miles came from laps
    elif a.get("miles") not in (None, ""):
        note = _strip_derived(note)
    elif derived and a.get("note"):
        kept = [x for x in (old["note"] or "").split("; ") if x.startswith(DERIVED)]
        note = "; ".join([a.get("note")] + kept)
    sid = _insert(c, person, d, kind, status, f"{old['words']}  [changed: {words}]" if words != old["words"]
                  else old["words"], "text",
                  plan_week=old["plan_week"], planned=old["planned"],
                  miles=miles, seconds=pick("time", parse_time),
                  load_lb=pick("load_lb", lambda v: _num(v, "load", 0, 300)),
                  laps=laps, note=note, replaces=old["id"])
    if a.get("sets"):
        _sets(c, sid, a.get("sets"))
    else:
        for s in c.execute("SELECT * FROM sets WHERE session=? ORDER BY set_no", (old["id"],)).fetchall():
            c.execute("INSERT INTO sets (session, exercise, set_no, reps, weight_lb, seconds, miles, note) "
                      "VALUES (?,?,?,?,?,?,?,?)", (sid, s["exercise"], s["set_no"], s["reps"], s["weight_lb"],
                                                  s["seconds"], s["miles"], s["note"]))
    c.execute("UPDATE sessions SET replaced_by=? WHERE id=?", (sid, old["id"]))
    c.commit()
    return f"W{old['id']} is replaced by W{sid} (the old row is kept): {_summary(c, sid)}."


# ─── reading ──────────────────────────────────────────────────────────────────

LIVE = "status != 'void' AND replaced_by IS NULL"


def _summary(c, sid):
    r = c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    bits = [f"{date.fromisoformat(r['day']):%a %d %b}", r["kind"]]
    if r["status"] != "done":
        bits.append(r["status"])
    if r["load_lb"]:
        bits.append(f"{r['load_lb']:g} lb")
    if r["laps"]:
        bits.append(f"{r['laps']:g} lap{'s' if r['laps'] != 1 else ''}")
    if r["miles"]:
        bits.append(f"{r['miles']:g} mi")
    if r["seconds"]:
        bits.append(clock(r["seconds"]))
        if r["miles"]:
            bits.append(f"{clock(r['seconds'] / r['miles'])}/mi")
    sets = c.execute("SELECT exercise, reps, weight_lb, seconds FROM sets WHERE session=? ORDER BY set_no",
                     (sid,)).fetchall()
    groups = []
    for s in sets:
        one = (f"{s['weight_lb']:g}x{s['reps']}" if s["weight_lb"] and s["reps"] is not None else
               f"{s['reps']}" if s["reps"] is not None else clock(s["seconds"]) if s["seconds"] else "1")
        if groups and groups[-1][0] == s["exercise"]:
            groups[-1][1].append(one)
        else:
            groups.append((s["exercise"], [one]))
    for ex, ones in groups:
        bits.append(f"{ex} {', '.join(ones)}")
    if r["note"]:
        bits.append(f"note: {r['note']}")
    return " · ".join(bits)


def list_text(c, person, a, now=None):
    q, args = f"SELECT id FROM sessions WHERE person=? AND {LIVE}", [person]
    if a.get("kind"):
        q += " AND kind=?"; args.append(str(a["kind"]).lower())
    if a.get("start"):
        q += " AND day>=?"; args.append(str(a["start"])[:10])
    if a.get("end"):
        q += " AND day<=?"; args.append(str(a["end"])[:10])
    if a.get("exercise"):
        q += " AND id IN (SELECT session FROM sets WHERE exercise LIKE ?)"
        args.append(f"%{str(a['exercise']).lower()}%")
    n = int(_num(a.get("n"), "n", 1, 200, True) or 12)
    ids = [r[0] for r in c.execute(q + " ORDER BY day DESC, id DESC LIMIT ?", args + [n]).fetchall()]
    if not ids:
        return "Nothing logged that matches."
    return "\n".join(f"W{i}: {_summary(c, i)}" for i in ids)


def best(c, person, a):
    ex = str(a.get("exercise") or "").strip().lower()
    if ex:
        rows = c.execute(
            f"SELECT s.*, x.day, x.id AS sid FROM sets s JOIN sessions x ON x.id=s.session WHERE x.person=? "
            f"AND x.status != 'void' AND x.replaced_by IS NULL "
            f"AND s.exercise LIKE ? ORDER BY s.weight_lb DESC, s.reps DESC, x.day LIMIT 3",
            (person, f"%{ex}%")).fetchall()
        if not rows:
            return f"No sets of {ex} logged." + _sheet_best(person, ex)
        return f"Best {rows[0]['exercise']} sets: " + "; ".join(
            f"{(r['weight_lb'] or 0):g} lb x {r['reps']} on {r['day']} (W{r['sid']})" for r in rows)
    kind = str(a.get("kind") or "run").lower()
    rows = c.execute(f"SELECT * FROM sessions WHERE person=? AND {LIVE} AND kind=? AND miles>0 AND seconds>0 "
                     f"ORDER BY CAST(seconds AS REAL)/miles LIMIT 3", (person, kind)).fetchall()
    if not rows:
        return f"No timed {kind}s logged."
    return f"Fastest {kind}s by pace: " + "; ".join(
        f"{r['miles']:g} mi in {clock(r['seconds'])} ({clock(r['seconds'] / r['miles'])}/mi"
        f"{', ' + format(r['load_lb'], 'g') + ' lb' if r['load_lb'] else ''}) on {r['day']} (W{r['id']})"
        for r in rows)


def _sheet_best(person, ex):
    """The plan workbook's own best-before-this-log for a lift (Lifts sheet), when it has one."""
    try:
        plan = load_plan(person) or {}
    except Exception:
        return ""
    for r in plan.get("lifts", []):
        items = list(r.items())
        if items and ex in str(items[0][1]).lower():
            best = next((_fmt(v) for c, v in items if "best" in c.lower()), "")
            if best:
                return f" Your plan sheet lists {best} as your best {items[0][1].lower()} before this log."
    return ""


def logged_on(c, person, d):
    return [r[0] for r in c.execute(f"SELECT id FROM sessions WHERE person=? AND day=? AND {LIVE} ORDER BY id",
                                    (person, d.isoformat())).fetchall()]


def week_text(c, person, a, now=None):
    today = (now or datetime.now()).date()
    d = parse_day(a.get("date"), today, future_ok=True) if a.get("date") else today
    wk, _, _ = plan_for(person, d)
    if wk is None:
        start = d - timedelta(days=d.weekday())
        lines = [f"Week of {start:%d %b} (no plan week):"]
    else:
        start = wk["monday"]
        lines = [f"Week {wk['week']}" + (f", {wk['phase']}" if wk.get("phase") else "") +
                 (f": {wk['focus']}" if wk.get("focus") else "")]
    for i in range(7):
        day = start + timedelta(days=i)
        cell = wk["days"].get(DAYS[i]) if wk else None
        ids = logged_on(c, person, day)
        did = "; ".join(f"W{x} {_summary(c, x)}" for x in ids)
        sts = {r[0] for r in c.execute(f"SELECT status FROM sessions WHERE person=? AND day=? AND {LIVE}",
                                       (person, day.isoformat()))}
        mark = next((m for m in ("done", "partial", "skipped") if m in sts), None) or \
            ("missed" if cell and day < today else "to do" if cell else "rest")
        lines.append(f"- {day:%a %d %b}: {cell[1] if cell else 'rest'} -> {mark}{': ' + did if did else ''}")
    return "\n".join(lines)


def goals_text(c, person, now=None):
    """The plan's goals as the sheet states them, then each dated test with what was logged that day."""
    plan = load_plan(person)
    if not plan:
        return "No plan on file, so no goals."
    today = (now or datetime.now()).date()
    lines = []
    for g in plan["goals"]:
        items = list(g.items())
        if items:
            lines.append(f"- {_fmt(items[0][1])}: " + "; ".join(f"{k.lower()} {_fmt(v)}" for k, v in items[1:]))
    if plan["tests"]:
        lines.append("Tests:")
    for t in plan["tests"]:
        d = _as_date(t.get("Day"))
        items = list(t.items())
        rest = "; ".join(f"{k.lower()}: {_fmt(v)}" for k, v in items[1:] if k.lower() not in ("day", "week"))
        did = ""
        if d:
            ids = logged_on(c, person, d)
            did = (" -> " + "; ".join(f"W{i} {_summary(c, i)}" for i in ids) if ids else
                   " -> nothing logged" if d < today else "")
        lines.append(f"- {d:%a %d %b}: {_fmt(items[0][1])} ({rest}){did}" if d else f"- {_fmt(items[0][1])} ({rest})")
    return "\n".join(lines) or "The plan lists no goals."


def export(c, person, now=None):
    import openpyxl
    out_dir = os.getenv("CHIP_TRAINING_EXPORT_DIR") or os.path.join(_ROOT, "data", "documents")
    os.makedirs(out_dir, exist_ok=True)
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    path = os.path.join(out_dir, f"{stamp}_training-log-{person}.xlsx")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sessions"
    cols = ["id", "day", "kind", "status", "plan_week", "planned", "miles", "seconds", "load_lb", "laps",
            "words", "note", "source", "replaces", "replaced_by", "created"]
    ws.append(cols)
    for r in c.execute("SELECT * FROM sessions WHERE person=? ORDER BY day, id", (person,)):
        ws.append([r[k] for k in cols])
    ws2 = wb.create_sheet("Sets")
    scols = ["session", "exercise", "set_no", "reps", "weight_lb", "seconds", "miles", "note"]
    ws2.append(scols)
    for r in c.execute("SELECT s.* FROM sets s JOIN sessions x ON x.id=s.session WHERE x.person=? "
                       "ORDER BY s.session, s.set_no", (person,)):
        ws2.append([r[k] for k in scols])
    wb.save(path)
    return path


# ─── the tool (found by skills/skill_loader.py) ───────────────────────────────

SET = {"type": "object", "properties": {
    "exercise": {"type": "string", "description": "e.g. squat, deadlift, pull-ups, push-ups"},
    "sets": {"type": "integer", "description": "how many sets like this (default 1)"},
    "reps": {"type": "integer"}, "weight_lb": {"type": "number"},
    "time": {"type": "string", "description": "for a timed set, like 1:30"},
    "miles": {"type": "number"}, "note": {"type": "string"}}, "required": ["exercise"]}
CHIP_TOOLS = [
    {"name": "training_log",
     "description": (
         "The training log: the workouts of the person you're talking with, kept as dated rows that are never "
         "condensed. Always THEIR OWN (there is no person field). Workout numbers go HERE, never into "
         "remember_fact. action: log (a session they did: kind, date, miles, time like 31:40, load_lb, laps, "
         "sets [{exercise, sets, reps, weight_lb}], status done|partial|skipped; their message is kept word for "
         "word); as_planned (\"did today's as written\": code fills it from their plan for that date; put what "
         "they changed in changes); change (fix their entry W<n>: the fields that change; the old row is kept) "
         "or void true; list (their entries; filter by kind, exercise, start, end); best (best sets for an "
         "exercise, or fastest runs/rucks by pace); plan (what their plan has for a date); week (that plan week, "
         "day by day, done or missed); goals (their plan's goals and each dated test with what was logged that day); export (a spreadsheet of everything, sent as a file). Dates are "
         "YYYY-MM-DD from the current date. Code checks every field and refuses with a reason: never say it was "
         "logged unless the reply says so."),
     "any_user": True,
     "input_schema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["log", "as_planned", "change", "list", "best", "plan", "week",
                                               "goals", "export"]},
         "date": {"type": "string", "description": "YYYY-MM-DD (or 'yesterday'); leave out for today."},
         "kind": {"type": "string", "enum": KINDS},
         "status": {"type": "string", "enum": STATUSES},
         "miles": {"type": "number"},
         "time": {"type": "string", "description": "total time, like 31:40 or 1:02:03"},
         "load_lb": {"type": "number", "description": "ruck weight in pounds"},
         "laps": {"type": "number"},
         "sets": {"type": "array", "items": SET},
         "changes": {"type": "string", "description": "as_planned: what they did differently"},
         "note": {"type": "string"},
         "words": {"type": "string", "description": "their words, as they wrote them"},
         "id": {"type": "string", "description": "change: W<n>"},
         "void": {"type": "boolean"},
         "exercise": {"type": "string", "description": "list/best: an exercise name"},
         "start": {"type": "string"}, "end": {"type": "string"},
         "n": {"type": "integer"}},
         "required": ["action"]}},
]

REFUSED = ("Not saved: the training log only changes in a turn that starts with your own Signal message and "
           "hasn't read outside content (web pages, mail). It can be done in the next message.")
WRITES = {"log", "as_planned", "change"}


def _writes_ok():
    try:
        from skills import provenance
        return provenance.memory_edit_allowed()
    except Exception:
        return False


WRITES_OK = _writes_ok          # the gate; tests replace it


def run(name, a, sender="", now=None, path=None):
    if name != "training_log":
        return f"unknown tool {name}"
    a = dict(a or {})
    person = person_of(sender)
    if not person:
        return "The training log is for household members only."
    act = (a.get("action") or "list").lower()
    if act in WRITES and not WRITES_OK():
        return REFUSED
    now = now or datetime.now()
    c = connect(path)
    try:
        if act == "log":
            return log(c, person, a, now)
        if act == "as_planned":
            return as_planned(c, person, a, now)
        if act == "change":
            return change(c, person, a, now)
        if act == "list":
            return list_text(c, person, a, now)
        if act == "best":
            return best(c, person, a)
        if act == "plan":
            d = parse_day(a.get("date"), now.date(), future_ok=True) if a.get("date") else now.date()
            return plan_text(person, d, full=True) or "No plan covers that date."
        if act == "week":
            return week_text(c, person, a, now)
        if act == "goals":
            return goals_text(c, person, now)
        if act == "export":
            return ("EXPORT", export(c, person, now))
        return f"unknown action {act}"
    except TrainingError as e:
        c.rollback()
        return f"Not saved: {e}."
    finally:
        c.close()


SEND_FILE = None            # tests replace it; else coordinator.send_signal_file


async def chip_tool(name, tool_input, *, sender, tier, session):
    res = await asyncio.to_thread(run, name, tool_input, sender)
    if not isinstance(res, tuple):
        return res
    path = res[1]
    send = SEND_FILE
    if send is None:
        from coordinator import send_signal_file as send
    sent = await send(session, path, "[Chip] Your training log", sender)
    if sent is True:
        return f"Sent the training log as a file ({os.path.basename(path)}). Say one short line."
    return f"The file did not go through; it is saved as {os.path.basename(path)} in the documents folder."


# ─── per-message context and the backstop ─────────────────────────────────────

def context_line(sender, now=None, path=None):
    """Today's planned session and what's logged today, one line; '' with no plan for today."""
    person = person_of(sender)
    if not person:
        return ""
    now = now or datetime.now()
    try:
        today = plan_text(person, now.date())
    except Exception:
        return ""
    if not today:
        return ""
    try:
        c = connect(path)
        try:
            done = ", ".join(f"W{r['id']} {r['kind']}" for r in c.execute(
                f"SELECT id, kind FROM sessions WHERE person=? AND day=? AND {LIVE} ORDER BY id",
                (person, now.date().isoformat())))
        finally:
            c.close()
    except Exception:
        done = ""
    return (f"TRAINING TODAY: {today} Logged today: {done or 'nothing yet'}. Workouts they report go in "
            f"training_log (\"as written\" = as_planned), never into memory facts.")


HELP = "train: today | week | goals | list | best <exercise> | void W<n>"


def command(payload, sender, now=None, path=None):
    """The `train:` backstop, code only."""
    now = now or datetime.now()
    person = person_of(sender)
    if not person:
        return "The training log is for household members only."
    words = (payload or "").split()
    low = [w.lower() for w in words]
    c = connect(path)
    try:
        if not words or low[0] == "today":
            ids = logged_on(c, person, now.date())
            return ((plan_text(person, now.date()) or "No plan session today.") + "\nLogged: " +
                    ("; ".join(f"W{i} {_summary(c, i)}" for i in ids) or "nothing yet"))
        if low[0] == "week":
            return week_text(c, person, {}, now)
        if low[0] == "list":
            return list_text(c, person, {}, now)
        if low[0] == "goals":
            return goals_text(c, person, now)
        if low[0] == "best":
            return best(c, person, {"exercise": " ".join(words[1:])})
        if low[0] == "void" and len(words) == 2:
            return change(c, person, {"id": words[1], "void": True}, now)
        return HELP
    except TrainingError as e:
        return f"Not saved: {e}."
    finally:
        c.close()
