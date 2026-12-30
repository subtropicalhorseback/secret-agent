"""
skills/hours.py — the ranch hours log (Build 3a, 4 Dec 2026)
============================================================
Everyone logs their own hours in natural language through a tool, with a follow-up prompt every two
hours until the session is closed; equipment hour meters too. The hours are the time-and-effort record
for the books.

  ranch_hours   one tool for every household member: start / stop / log / meter / change / list.
                The person is ALWAYS the sender: the schema has no person field, so nobody can log,
                close or change someone else's hours. Writes run only in a turn that began with the
                user's own Signal message and hasn't read outside content (provenance.memory_edit_allowed,
                as the herd book and update_memory), so a line in a web page or mail can't log hours.
  prompts_due   called from the coordinator's 60-second beat: an open session gets "still on it?" once
                2 h have passed since its start or the last prompt, again every 2 h until it is closed,
                none 21:00-07:00. The prompt is CLAIMED in the database before it is sent, so a restart or
                a refused send never repeats it.
  context_line  the sender's open session, for the per-message context (never the cached system prompt),
                so a bare "done" closes it.
  command       the `hours:` backstop, code only.
  report_text   books_report what=hours (the admin): by person, month and enterprise; meter hours by month.

Guards that keep the record honest (code, not the model):
  * one open session per person; a second start names the open one (start with switch closes it first);
  * no time in the future; a stop after its start; a session over MAX_SESSION_H is refused;
  * a bare stop (no time given) only within BARE_STOP_H of the start: a session left open overnight
    must say when it stopped, so a forgotten 3 pm start answered "done" at 7 am never books 16 hours;
  * a meter never goes back and never gains more than 24 h a day.
Tables live in chip_receipts.db (ranch_hours, equipment_hours); nothing is deleted (void is a status).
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

from skills import books as B  # noqa: E402
from skills import receipts as R  # noqa: E402

PROMPT_EVERY = timedelta(hours=2)
QUIET_FROM, QUIET_UNTIL = 21, 7         # no prompts 21:00-07:00
BARE_STOP_H = 10                         # longer than this, a stop must say when
MAX_SESSION_H = 16
FUTURE_SLACK = timedelta(minutes=5)
ENTERPRISES = [e for e in B.ENTERPRISES if e not in B.CLOSED_ENTERPRISES]     # closed enterprises are history

SCHEMA = """
CREATE TABLE IF NOT EXISTS ranch_hours (
    id INTEGER PRIMARY KEY, person TEXT NOT NULL, task TEXT NOT NULL, enterprise TEXT,
    day TEXT NOT NULL, started TEXT, ended TEXT, minutes INTEGER,
    status TEXT NOT NULL,                                -- open | closed | void
    source TEXT NOT NULL, last_prompt TEXT, prompts INTEGER NOT NULL DEFAULT 0,
    notes TEXT, created TEXT NOT NULL, updated TEXT);
CREATE INDEX IF NOT EXISTS ranch_hours_person ON ranch_hours (person, status);
CREATE TABLE IF NOT EXISTS equipment_hours (
    id INTEGER PRIMARY KEY, equipment TEXT NOT NULL, key TEXT NOT NULL, reading REAL NOT NULL,
    day TEXT NOT NULL, person TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'ok',
    source TEXT NOT NULL, notes TEXT, created TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS equipment_hours_key ON equipment_hours (key, status);
"""


class HoursError(ValueError):
    pass


def ensure(c):
    c.executescript(SCHEMA)


def connect(path=None):
    p = path or R.db_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    c = sqlite3.connect(p, timeout=30)
    c.row_factory = sqlite3.Row
    ensure(c)
    return c


# ─── people and times ─────────────────────────────────────────────────────────

def person_of(sender):
    try:
        from chip_config import name_by_phone
        return name_by_phone(sender, "") or ""
    except Exception:
        return ""


def phone_of(person):
    try:
        from chip_config import phone_by_name
        return phone_by_name(person) or ""
    except Exception:
        return ""


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M")


def _dt(s):
    return datetime.fromisoformat(s) if s else None


def clock(dt, now):
    """3:10 PM today / 3:10 PM yesterday / 3:10 PM Tue 2 Dec."""
    t = dt.strftime("%-I:%M %p")
    if dt.date() == now.date():
        return f"{t} today"
    if dt.date() == now.date() - timedelta(days=1):
        return f"{t} yesterday"
    return f"{t} {dt:%a %-d %b}"


def span(minutes):
    h, m = divmod(int(minutes), 60)
    return f"{h} h {m:02d} m" if h else f"{m} m"


def hours_words(minutes):
    return f"{minutes / 60:.2f}".rstrip("0").rstrip(".") + " h"


_TIME = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*([ap]\.?m\.?)?\s*$", re.I)


def parse_when(s, now):
    """'2030-03-06T09:10', '2030-03-06 09:10', '09:10', '9:10 am', '3 pm' -> datetime. A bare time is
    today; one later than now is refused (the model must give the date)."""
    s = str(s or "").strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace(" ", "T", 1) if re.match(r"\d{4}-\d\d-\d\d \d", s) else s)
    except ValueError:
        pass
    m = _TIME.match(s)
    if not m:
        raise HoursError(f"can't read the time '{s}'; give it as YYYY-MM-DDTHH:MM")
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if ap.startswith("p") and h < 12:
        h += 12
    elif ap.startswith("a") and h == 12:
        h = 0
    if not (0 <= h < 24 and 0 <= mi < 60):
        raise HoursError(f"can't read the time '{s}'")
    dt = now.replace(hour=h, minute=mi, second=0, microsecond=0)
    if dt > now + FUTURE_SLACK:
        raise HoursError(f"{dt:%-I:%M %p} today hasn't happened yet; give the date (YYYY-MM-DDTHH:MM)")
    return dt


def parse_day(s, now):
    s = str(s or "").strip().lower()
    if not s or s == "today":
        return now.date()
    if s == "yesterday":
        return now.date() - timedelta(days=1)
    try:
        d = date.fromisoformat(s[:10])
    except ValueError:
        raise HoursError(f"can't read the date '{s}'; give it as YYYY-MM-DD")
    if d > now.date():
        raise HoursError(f"{d:%-d %b %Y} is in the future; log hours after they're worked")
    return d


def _enterprise(e):
    if e in (None, ""):
        return None
    for x in ENTERPRISES:
        if str(e).strip().lower() == x.lower():
            return x
    raise HoursError(f"unknown enterprise '{e}'; one of: {', '.join(ENTERPRISES)}")


def equipment_key(name):
    k = re.sub(r"[^a-z0-9 ]+", " ", str(name or "").lower())
    k = re.sub(r"^\s*(the|my|our)\s+", "", k)
    return re.sub(r"\s+", " ", k).strip()


# ─── the record ───────────────────────────────────────────────────────────────

def open_session(c, person):
    return c.execute("SELECT * FROM ranch_hours WHERE person=? AND status='open' ORDER BY id DESC LIMIT 1",
                     (person,)).fetchone()


def _line(r, now):
    ent = f", {r['enterprise']}" if r["enterprise"] else ""
    if r["status"] == "open":
        return f"T{r['id']} {r['task']}{ent}: open since {clock(_dt(r['started']), now)}"
    when = f"{date.fromisoformat(r['day']):%a %-d %b}"
    if r["started"] and r["ended"]:
        when += f" {_dt(r['started']):%-I:%M %p}-{_dt(r['ended']):%-I:%M %p}"
    tail = " (void)" if r["status"] == "void" else ""
    return f"T{r['id']} {r['task']}{ent}: {hours_words(r['minutes'] or 0)}, {when}{tail}"


def _close(c, r, ended, now, given):
    started = _dt(r["started"])
    if not given and now - started > timedelta(hours=BARE_STOP_H):
        raise HoursError(
            f"{r['task']} has been open since {clock(started, now)} ({span((now - started).total_seconds() // 60)}); "
            f"ask when they stopped and pass ended. Don't guess")
    if ended > now + FUTURE_SLACK:
        raise HoursError("that stop time hasn't happened yet")
    if ended <= started:
        raise HoursError(f"the stop ({clock(ended, now)}) isn't after the start ({clock(started, now)})")
    mins = int((ended - started).total_seconds() // 60)
    if mins > MAX_SESSION_H * 60:
        raise HoursError(f"that makes {span(mins)} in one go; check the stop time (or log it as separate days)")
    c.execute("UPDATE ranch_hours SET ended=?, minutes=?, status='closed', updated=? WHERE id=? AND status='open'",
              (_iso(ended), mins, _iso(now), r["id"]))
    return mins


def start(c, person, task, enterprise=None, started=None, switch=False, source="tool", now=None):
    now = now or datetime.now()
    task = str(task or "").strip()
    if not task:
        raise HoursError("say what the work is (task)")
    ent = _enterprise(enterprise)
    st = parse_when(started, now) if started else now.replace(second=0, microsecond=0)
    if st > now + FUTURE_SLACK:
        raise HoursError("that start time hasn't happened yet")
    if now - st > timedelta(hours=MAX_SESSION_H):
        raise HoursError("that start is over 16 hours ago; log it after the fact instead (log, with hours and date)")
    said = []
    r = open_session(c, person)
    if r:
        if not switch:
            raise HoursError(f"{person} already has {r['task']} open since {clock(_dt(r['started']), now)} (T{r['id']}); "
                             "close it first, or start with switch true to end it when this starts")
        mins = _close(c, r, st, now, given=True)
        said.append(f"Closed T{r['id']} {r['task']}: {hours_words(mins)}.")
    cur = c.execute("INSERT INTO ranch_hours (person, task, enterprise, day, started, status, source, created) "
                    "VALUES (?,?,?,?,?, 'open', ?, ?)", (person, task[:120], ent, st.date().isoformat(), _iso(st),
                                                         source, _iso(now)))
    c.commit()
    said.append(f"Started T{cur.lastrowid} {task}{', ' + ent if ent else ''} at {clock(st, now)}.")
    return " ".join(said)


def stop(c, person, ended=None, source="tool", now=None):
    now = now or datetime.now()
    r = open_session(c, person)
    if not r:
        raise HoursError(f"{person} has no open session; to record time already worked use log (hours, task, date)")
    en = parse_when(ended, now) if ended else now.replace(second=0, microsecond=0)
    mins = _close(c, r, en, now, given=bool(ended))
    c.commit()
    return f"Closed T{r['id']} {r['task']}: {hours_words(mins)} ({clock(_dt(r['started']), now)} to {clock(en, now)})."


def log(c, person, task, hours, day=None, enterprise=None, source="tool", now=None):
    now = now or datetime.now()
    task = str(task or "").strip()
    if not task:
        raise HoursError("say what the work was (task)")
    try:
        h = float(hours)
    except (TypeError, ValueError):
        raise HoursError("give the hours as a number")
    if not 0 < h <= MAX_SESSION_H:
        raise HoursError(f"hours must be more than 0 and at most {MAX_SESSION_H} for one entry")
    d = parse_day(day, now)
    ent = _enterprise(enterprise)
    mins = int(round(h * 60))
    cur = c.execute("INSERT INTO ranch_hours (person, task, enterprise, day, minutes, status, source, created) "
                    "VALUES (?,?,?,?,?, 'closed', ?, ?)", (person, task[:120], ent, d.isoformat(), mins, source,
                                                           _iso(now)))
    c.commit()
    return f"Logged T{cur.lastrowid} {task}{', ' + ent if ent else ''}: {hours_words(mins)} on {d:%a %-d %b}."


def meter(c, person, equipment, reading, day=None, source="tool", now=None):
    now = now or datetime.now()
    key = equipment_key(equipment)
    if not key:
        raise HoursError("say which machine (equipment)")
    try:
        v = round(float(reading), 1)
    except (TypeError, ValueError):
        raise HoursError("give the meter reading as a number")
    if not 0 <= v < 100000:
        raise HoursError("that isn't a meter reading")
    d = parse_day(day, now)
    last = c.execute("SELECT * FROM equipment_hours WHERE key=? AND status='ok' AND day<=? ORDER BY day DESC, id DESC "
                     "LIMIT 1", (key, d.isoformat())).fetchone()
    if last:
        if v < last["reading"]:
            raise HoursError(f"lower than the last {last['equipment']} reading ({last['reading']:g} on "
                             f"{date.fromisoformat(last['day']):%-d %b}, M{last['id']}); a meter doesn't go back. If "
                             f"that one was wrong, void it (change M{last['id']} void) first")
        days = max(1, (d - date.fromisoformat(last["day"])).days)
        if v - last["reading"] > 24 * days:
            raise HoursError(f"that's {v - last['reading']:g} h since {last['reading']:g} on "
                             f"{date.fromisoformat(last['day']):%-d %b}, more than the clock allows; check the reading")
    later = c.execute("SELECT * FROM equipment_hours WHERE key=? AND status='ok' AND day>? ORDER BY day, id LIMIT 1",
                      (key, d.isoformat())).fetchone()
    if later and v > later["reading"]:
        raise HoursError(f"higher than the later reading {later['reading']:g} on "
                         f"{date.fromisoformat(later['day']):%-d %b} (M{later['id']})")
    cur = c.execute("INSERT INTO equipment_hours (equipment, key, reading, day, person, source, created) "
                    "VALUES (?,?,?,?,?,?,?)", (str(equipment).strip()[:80], key, v, d.isoformat(), person, source,
                                               _iso(now)))
    c.commit()
    gain = f" (+{v - last['reading']:g} h since {date.fromisoformat(last['day']):%-d %b})" if last else " (first reading)"
    return f"Meter M{cur.lastrowid}: {str(equipment).strip()} at {v:g} h on {d:%a %-d %b}{gain}."


def change(c, person, ref, task=None, enterprise=None, hours=None, day=None, started=None, ended=None,
           void=False, now=None):
    now = now or datetime.now()
    m = re.fullmatch(r"\s*([TtMm])\s*(\d+)\s*", str(ref or ""))
    if not m:
        raise HoursError("give the entry as T<n> (hours) or M<n> (meter)")
    kind, rid = m.group(1).upper(), int(m.group(2))
    table = "ranch_hours" if kind == "T" else "equipment_hours"
    r = c.execute(f"SELECT * FROM {table} WHERE id=?", (rid,)).fetchone()
    if not r or r["person"] != person:
        raise HoursError(f"{kind}{rid} isn't one of {person}'s entries")
    if r["status"] == "void":
        raise HoursError(f"{kind}{rid} is already void")
    if void:
        c.execute(f"UPDATE {table} SET status='void', notes=COALESCE(notes||'; ','')||? WHERE id=?",
                  (f"voided {_iso(now)}", rid))
        c.commit()
        return f"{kind}{rid} voided."
    if kind == "M":
        raise HoursError("a meter reading can only be voided; void it and give the right reading")
    sets, said = {}, []
    if task:
        sets["task"] = str(task).strip()[:120]; said.append(f"task {sets['task']}")
    if enterprise not in (None, ""):
        sets["enterprise"] = _enterprise(enterprise); said.append(f"enterprise {sets['enterprise']}")
    if day:
        sets["day"] = parse_day(day, now).isoformat(); said.append(f"date {sets['day']}")
    if hours not in (None, ""):
        if r["started"]:
            raise HoursError(f"T{rid} has start and stop times; change those instead")
        try:
            h = float(hours)
        except (TypeError, ValueError):
            raise HoursError("give the hours as a number")
        if not 0 < h <= MAX_SESSION_H:
            raise HoursError(f"hours must be more than 0 and at most {MAX_SESSION_H}")
        sets["minutes"] = int(round(h * 60)); said.append(f"{hours_words(sets['minutes'])}")
    if started or ended:
        if not r["started"]:
            raise HoursError(f"T{rid} was logged as hours; change hours instead")
        if r["status"] == "open" and ended:
            raise HoursError(f"T{rid} is still open; close it with stop")
        st = parse_when(started, now) if started else _dt(r["started"])
        en = parse_when(ended, now) if ended else _dt(r["ended"])
        if st > now + FUTURE_SLACK:
            raise HoursError("that start time hasn't happened yet")
        sets["started"], sets["day"] = _iso(st), st.date().isoformat()
        if en:
            if en <= st:
                raise HoursError("the stop isn't after the start")
            mins = int((en - st).total_seconds() // 60)
            if mins > MAX_SESSION_H * 60:
                raise HoursError(f"that makes {span(mins)} in one go")
            sets["ended"], sets["minutes"] = _iso(en), mins
        said.append(f"{st:%-I:%M %p}" + (f"-{en:%-I:%M %p}" if en else ""))
    if not sets:
        raise HoursError("nothing to change")
    sets["updated"] = _iso(now)
    c.execute(f"UPDATE ranch_hours SET {', '.join(k + '=?' for k in sets)} WHERE id=?", (*sets.values(), rid))
    c.commit()
    r = c.execute("SELECT * FROM ranch_hours WHERE id=?", (rid,)).fetchone()
    return f"Changed T{rid} ({'; '.join(said)}). Now: {_line(r, now)}."


def list_text(c, person, now=None, n=8):
    now = now or datetime.now()
    out = []
    r = open_session(c, person)
    if r:
        out.append(f"Open: {_line(r, now)} ({span((now - _dt(r['started'])).total_seconds() // 60)} so far).")
    rows = c.execute("SELECT * FROM ranch_hours WHERE person=? AND status='closed' ORDER BY day DESC, id DESC LIMIT ?",
                     (person, n)).fetchall()
    if rows:
        out.append(f"{person}'s last {len(rows)}:")
        out += [f"  {_line(x, now)}" for x in rows]
    month = now.date().replace(day=1).isoformat()
    tot = c.execute("SELECT COALESCE(enterprise,'Not tagged') e, SUM(minutes) m FROM ranch_hours WHERE person=? AND "
                    "status='closed' AND day>=? GROUP BY e ORDER BY m DESC", (person, month)).fetchall()
    if tot:
        out.append(f"{now:%B} so far: {hours_words(sum(x['m'] for x in tot))} ("
                   + "; ".join(f"{x['e']} {hours_words(x['m'])}" for x in tot) + ").")
    meters = c.execute("SELECT * FROM equipment_hours e WHERE status='ok' AND id=(SELECT id FROM equipment_hours "
                       "WHERE key=e.key AND status='ok' ORDER BY day DESC, id DESC LIMIT 1) ORDER BY equipment").fetchall()
    if meters:
        out.append("Meters: " + "; ".join(f"{m['equipment']} {m['reading']:g} h ({date.fromisoformat(m['day']):%-d %b}, "
                                          f"M{m['id']})" for m in meters) + ".")
    return "\n".join(out) or f"No hours logged for {person} yet."


# ─── the beat, the context, the command ───────────────────────────────────────

def quiet(now):
    return now.hour >= QUIET_FROM or now.hour < QUIET_UNTIL


def prompt_text(r, now):
    st = _dt(r["started"])
    if now - st > timedelta(hours=BARE_STOP_H):
        return (f"Your {r['task']} time has been open since {clock(st, now)}. When did you stop? "
                f"(For example \"stopped at 5:30 yesterday\".)")
    return f"Still on {r['task']} (since {clock(st, now)})? Say done when you stop."


def prompts_due(now=None, path=None):
    """[(phone, text)] for open sessions due a follow-up, each CLAIMED (last_prompt set) before it is
    returned, so the caller's send happens at most once per 2 h whatever becomes of it."""
    now = now or datetime.now()
    if quiet(now):
        return []
    out = []
    c = connect(path)
    try:
        for r in c.execute("SELECT * FROM ranch_hours WHERE status='open'").fetchall():
            since = _dt(r["last_prompt"]) or _dt(r["started"])
            if now - since < PROMPT_EVERY:
                continue
            cur = c.execute("UPDATE ranch_hours SET last_prompt=?, prompts=prompts+1 WHERE id=? AND status='open' "
                            "AND COALESCE(last_prompt,'')=?", (_iso(now), r["id"], r["last_prompt"] or ""))
            c.commit()
            if cur.rowcount != 1:
                continue            # someone else claimed it, or it closed meanwhile
            phone = phone_of(r["person"])
            if phone:
                out.append((phone, prompt_text(r, now)))
            else:
                print(f"⚠️ hours: no phone for {r['person']} (T{r['id']}); prompt skipped")
    finally:
        c.close()
    return out


def context_line(sender, now=None, path=None):
    """The sender's open session, one line for the per-message context; '' when none."""
    person = person_of(sender)
    if not person:
        return ""
    now = now or datetime.now()
    try:
        c = connect(path)
    except Exception:
        return ""
    try:
        r = open_session(c, person)
    finally:
        c.close()
    if not r:
        return ""
    st = _dt(r["started"])
    long_open = now - st > timedelta(hours=BARE_STOP_H)
    return (f"RANCH HOURS: {person} has an open session T{r['id']}: {r['task']}"
            f"{' (' + r['enterprise'] + ')' if r['enterprise'] else ''}, since {clock(st, now)} "
            f"({span((now - st).total_seconds() // 60)} so far). If they say they're done or stopped, close it "
            f"with ranch_hours stop" + (" with the time they stopped; it has been open too long for a bare stop, so "
                                        "ask when if they don't say" if long_open else
                                        " (ended = the time they give, else now)")
            + ". Don't bring it up otherwise.")


HELP = ("hours: start <task> | done [at 3:30 pm] | <hours> <task> [yesterday|YYYY-MM-DD] | <machine> <meter> | "
        "void T<n> | list")


def command(payload, sender, now=None, path=None):
    """The `hours:` backstop, code only: no model, so no enterprise is guessed."""
    now = now or datetime.now()
    person = person_of(sender)
    if not person:
        return "Hours are logged by household members only."
    p = (payload or "").strip()
    words = p.split()
    low = [w.lower() for w in words]
    c = connect(path)
    try:
        if not words or low[0] == "list":
            return list_text(c, person, now)
        if low[0] == "start":
            return start(c, person, " ".join(words[1:]), source="command", now=now)
        if low[0] in ("done", "stop", "stopped", "finished", "end"):
            rest = " ".join(words[1:])
            rest = re.sub(r"^(at)\s+", "", rest, flags=re.I)
            return stop(c, person, rest or None, source="command", now=now)
        if low[0] == "void" and len(words) == 2:
            return change(c, person, words[1], void=True, now=now)
        num = re.compile(r"^\d+(\.\d+)?$")
        if num.match(low[0]) and len(words) >= 2:
            day = None
            if low[-1] == "yesterday" or re.match(r"^\d{4}-\d\d-\d\d$", low[-1]):
                day, words = words[-1], words[:-1]
            if len(words) < 2:
                return f"Not logged: say what the work was. {HELP}"
            return log(c, person, " ".join(words[1:]), words[0], day, source="command", now=now)
        if num.match(low[-1]) and len(words) >= 2:
            return meter(c, person, " ".join(words[:-1]), words[-1], source="command", now=now)
        return HELP
    except HoursError as e:
        return f"Not saved: {e}."
    finally:
        c.close()


# ─── the tool (found by skills/skill_loader.py) ───────────────────────────────

S = {"type": "string"}
CHIP_TOOLS = [
    {"name": "ranch_hours",
     "description": (
         "The ranch hours log: the time the person you're talking with spends on ranch work, and machine hour "
         "meters. Always THEIR OWN hours (there is no person field; nobody logs for someone else). action: "
         "start (they're starting work now or since a time: task, enterprise, started); stop (they're done: "
         "ended = the time they give, else now); log (time already worked: hours, task, date); meter (a machine's "
         "hour meter: equipment, reading, date); change (fix their own entry by id T<n> or M<n>: task, "
         "enterprise, hours, date, started, ended, or void true); list (their own entries, month totals, "
         "meters). \"Since <time>\" or \"been out ... since\" with no end means they are STILL working: start, with "
         "started = that time (never log). log only when the work is over: hours given, or a start and an end. "
         "enterprise: infer it from the task - " + B.TXT["hours_enterprise_hint"] + "; leave it out when unclear. Times: work them out from the current date and time as YYYY-MM-DDTHH:MM. Switching "
         "tasks = one start with switch true (the open one ends when the new one starts). Code checks every "
         "field and refuses with a reason: never say it was logged unless the reply says so, and if it asks "
         "when they stopped, ask them."),
     "any_user": True,
     "input_schema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["start", "stop", "log", "meter", "change", "list"]},
         "task": {"type": "string", "description": "What the work is, a few words (fencing, feeding, hauling hay)."},
         "enterprise": {"type": "string", "enum": ENTERPRISES},
         "started": {"type": "string", "description": "YYYY-MM-DDTHH:MM; leave out for now."},
         "ended": {"type": "string", "description": "YYYY-MM-DDTHH:MM; leave out for now."},
         "switch": {"type": "boolean", "description": "start only: close the open session when this one starts."},
         "hours": {"type": "number", "description": "log/change: hours worked, e.g. 2.5"},
         "date": {"type": "string", "description": "YYYY-MM-DD, the day the work or reading was."},
         "equipment": {"type": "string", "description": "meter: the machine, e.g. tractor"},
         "reading": {"type": "number", "description": "meter: the hour meter reading"},
         "id": {"type": "string", "description": "change: T<n> or M<n>"},
         "void": {"type": "boolean"}},
         "required": ["action"]}},
]

REFUSED = ("Not saved: the hours log only changes in a turn that starts with your own Signal message and hasn't "
           "read outside content (web pages, mail). It can be done in the next message.")


def _writes_ok():
    try:
        from skills import provenance
        return provenance.memory_edit_allowed()
    except Exception:
        return False


WRITES_OK = _writes_ok          # the gate; tests replace it


def run(name, a, sender="", now=None, path=None):
    if name != "ranch_hours":
        return f"unknown tool {name}"
    a = dict(a or {})
    person = person_of(sender)
    if not person:
        return "The hours log is for household members only."
    act = (a.get("action") or "list").lower()
    if act != "list" and not WRITES_OK():
        return REFUSED
    now = now or datetime.now()
    c = connect(path)
    try:
        if act == "list":
            return list_text(c, person, now)
        if act == "start":
            return start(c, person, a.get("task"), a.get("enterprise"), a.get("started"), bool(a.get("switch")),
                         now=now)
        if act == "stop":
            return stop(c, person, a.get("ended"), now=now)
        if act == "log":
            return log(c, person, a.get("task"), a.get("hours"), a.get("date"), a.get("enterprise"), now=now)
        if act == "meter":
            return meter(c, person, a.get("equipment"), a.get("reading"), a.get("date"), now=now)
        if act == "change":
            return change(c, person, a.get("id"), a.get("task"), a.get("enterprise"), a.get("hours"), a.get("date"),
                          a.get("started"), a.get("ended"), bool(a.get("void")), now=now)
        return f"unknown action {act}"
    except HoursError as e:
        c.rollback()
        return f"Not saved: {e}."
    finally:
        c.close()


async def chip_tool(name, tool_input, *, sender, tier, session):
    return await asyncio.to_thread(run, name, tool_input, sender)


# ─── books_report what=hours (the admin) ──────────────────────────────────────

def _month_range(book, start, end):
    s = date.fromisoformat(start) if start else date(int(book), 1, 1)
    e = date.fromisoformat(end) if end else date(int(book), 12, 31)
    return s, e


def report_text(c, book, start=None, end=None):
    ensure(c)
    s, e = _month_range(book, start, end)
    rows = c.execute("SELECT person, substr(day,1,7) mo, COALESCE(enterprise,'Not tagged') ent, SUM(minutes) m "
                     "FROM ranch_hours WHERE status='closed' AND day BETWEEN ? AND ? GROUP BY person, mo, ent",
                     (s.isoformat(), e.isoformat())).fetchall()
    label = B.period_label(int(book), start, end) if (start or end) else str(book)
    out = [f"Ranch hours, {label}:"]
    if not rows:
        out.append("  None logged.")
    else:
        tot = sum(r["m"] for r in rows)
        out.append(f"  Total {hours_words(tot)}.")
        for title, key in (("By person", "person"), ("By month", "mo"), ("By enterprise", "ent")):
            agg = {}
            for r in rows:
                agg[r[key]] = agg.get(r[key], 0) + r["m"]
            order = sorted(agg) if key == "mo" else sorted(agg, key=lambda k: -agg[k])
            out.append(f"  {title}: " + "; ".join(f"{k} {hours_words(agg[k])}" for k in order) + ".")
    opened = c.execute("SELECT person, task, started FROM ranch_hours WHERE status='open' ORDER BY started").fetchall()
    if opened:
        out.append("  Open now: " + "; ".join(f"{r['person']} {r['task']} since {r['started'].replace('T', ' ')}"
                                             for r in opened) + " (not counted until closed).")
    keys = [r["key"] for r in c.execute("SELECT DISTINCT key FROM equipment_hours WHERE status='ok' ORDER BY key")]
    for k in keys:
        rd = c.execute("SELECT * FROM equipment_hours WHERE key=? AND status='ok' ORDER BY day, id", (k,)).fetchall()
        name = rd[-1]["equipment"]
        before = [r for r in rd if r["day"] < s.isoformat()]
        inside = [r for r in rd if s.isoformat() <= r["day"] <= e.isoformat()]
        if not inside:
            continue
        months, base = {}, (before[-1]["reading"] if before else None)
        for r in inside:
            if base is not None:
                months[r["day"][:7]] = months.get(r["day"][:7], 0) + (r["reading"] - base)
            base = r["reading"]
        first = "" if before else f" (first reading {inside[0]['reading']:g} on {date.fromisoformat(inside[0]['day']):%-d %b})"
        used = "; ".join(f"{m} {v:g} h" for m, v in sorted(months.items()))
        out.append(f"  Meter {name}: {inside[-1]['reading']:g} h on {date.fromisoformat(inside[-1]['day']):%-d %b}"
                   + (f"; used {used}" if used else "") + first + ".")
    return "\n".join(out)
