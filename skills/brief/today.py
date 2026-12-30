"""
skills/brief/today.py — the Today block at the top of the morning brief
=======================================================================
Added 3 Dec 2026 (Phase 5). Code only: no model sees any of it.

Three parts, each read on its own, each allowed to fail alone:
  * Calendar — today's events from the Google calendars Chip's account can
    see (google_tools.API, read-only). `today.calendars` in config/brief.yaml
    names them; unset = every visible calendar except imported ICS
    subscriptions (the Canvas feed is read directly below). Cancelled and
    declined events are left out; the same event on two calendars once.
  * Reminders — the brief recipient's own pending reminders that fire today
    (remind.load_reminders + is_active). Chip's internal follow-ups are not
    reminders and are left out.
  * Canvas — items due in the next `today.canvas_days` (7) days from the
    private ICS feed in CANVAS_ICS_URL (.env). Past items are dropped and the
    feed's duplicates (same title, same due time) listed once. The URL holds a
    private token: it is never printed or logged, and neither is any error
    text that could carry it.

Switch: `today: {enabled: false}` in config/brief.yaml. Off = the brief is
byte-for-byte what it was. On: a part that fails says so in one line; a
failure of the whole block leaves it out and the brief goes on (pipeline).
The block is kept out of the vault copy of the day file (personal schedule).

  venv/bin/python3 -m skills.brief.today      # print today's block (local check)
"""
import html
import os
import re
import threading
from datetime import date, datetime, time, timedelta

UA = {"User-Agent": "chip-household-assistant/1.0"}
TIMEOUT = 90               # the whole block, seconds
MAX_LINES = 12             # per part
IMPORTED = "@import.calendar.google.com"
_MD = re.compile(r"([\\`*_]|\](?=\())")


def _log(msg):
    print(f"today block: {msg}", flush=True)


def _esc(s, cap=120):
    """One line of outside text, safe in markdown/HTML."""
    t = " ".join(str(s or "").split())
    if len(t) > cap:
        t = t[:cap - 1].rstrip() + "…"
    return _MD.sub(r"\\\1", html.escape(t, quote=False))


def _clock(dt):
    return dt.strftime("%-I:%M %p").replace(":00 ", " ")


def _day_label(d, day):
    if d == day:
        return "Today"
    if d == day + timedelta(days=1):
        return "Tomorrow"
    return f"{d:%a} {d.day} {d:%b}"


def _local_midnight(d):
    return datetime.combine(d, time.min).astimezone()


# ─── calendar ─────────────────────────────────────────────────────────────────

def calendar_events(day, cal_ids=None, api=None):
    """[(sort_key, label, title)] for events overlapping `day` (local)."""
    if api is None:
        from skills import google_tools
        api = google_tools.API
    start, end = _local_midnight(day), _local_midnight(day + timedelta(days=1))
    if not cal_ids:
        cal_ids = [c["id"] for c in api.cal_list()
                   if not c.get("hidden") and c.get("selected", True) and not str(c.get("id")).endswith(IMPORTED)]
    seen_uid, rows = set(), []
    for cid in cal_ids:
        for e in api.cal_events(cid, start.isoformat(), end.isoformat()):
            if e.get("status") == "cancelled" or e.get("eventType") == "workingLocation":
                continue
            if any(a.get("self") and a.get("responseStatus") == "declined" for a in e.get("attendees") or []):
                continue
            uid = e.get("iCalUID") or e.get("id")
            if uid in seen_uid:
                continue
            seen_uid.add(uid)
            st, en = e.get("start") or {}, e.get("end") or {}
            title = " ".join(str(e.get("summary") or "(no title)").split())
            if st.get("date"):
                rows.append({"key": (0, ""), "label": "All day", "title": title,
                             "span": (st.get("date"), en.get("date"))})
            else:
                s = datetime.fromisoformat(st["dateTime"].replace("Z", "+00:00")).astimezone()
                label = _clock(s) if s.date() == day else f"{_day_label(s.date(), day)} {_clock(s)} (ongoing)"
                rows.append({"key": (1, s.isoformat()), "label": label, "title": title,
                             "span": (st.get("dateTime"), en.get("dateTime"))})
    # The same event copied onto two calendars under slightly different
    # titles ("Dentist" / "Dentist (Main St)"): same span, one title
    # inside the other -> keep the longer title.
    keep = []
    for r in sorted(rows, key=lambda r: -len(r["title"])):
        low = r["title"].lower()
        if any(k["span"] == r["span"] and low in k["title"].lower() for k in keep):
            continue
        keep.append(r)
    keep.sort(key=lambda r: r["key"])
    return [(r["label"], r["title"]) for r in keep]


# ─── reminders ────────────────────────────────────────────────────────────────

def reminders_today(day, recipient, reminders=None):
    """[(label, text)] for the recipient's pending reminders firing on `day`."""
    from skills import remind
    rs = remind.load_reminders() if reminders is None else reminders
    out = []
    for r in rs:
        if not remind.is_active(r) or r.get("type") == "followup":
            continue
        if r.get("recipient_phone") != recipient:
            continue
        try:
            at = datetime.fromisoformat(r["fire_at"])
        except (KeyError, ValueError):
            continue
        if at.tzinfo:
            at = at.astimezone().replace(tzinfo=None)
        if at.date() != day:
            continue
        out.append((at, _clock(at), r.get("message") or ""))
    out.sort(key=lambda x: x[0])
    return [(label, text) for _, label, text in out]


# ─── Canvas ICS ───────────────────────────────────────────────────────────────

def canvas_url():
    """CANVAS_ICS_URL from the environment or .env. Never print the result."""
    v = os.getenv("CANVAS_ICS_URL")
    if v:
        return v.strip()
    from chip_config import WORKSPACE
    try:
        from dotenv import dotenv_values
        return (dotenv_values(f"{WORKSPACE}/.env").get("CANVAS_ICS_URL") or "").strip()
    except Exception:
        return ""


def fetch_ics(url=None, timeout=20):
    url = url or canvas_url()
    if not url:
        raise LookupError("CANVAS_ICS_URL is not set")
    import requests
    try:
        r = requests.get(url, timeout=timeout, headers=UA)
    except Exception as e:                       # the message can carry the URL: name the type only
        raise RuntimeError(f"Canvas feed not fetched ({type(e).__name__})") from None
    if r.status_code != 200:
        raise RuntimeError(f"Canvas feed HTTP {r.status_code}")
    return r.text


def _split_prop(line):
    """'DTSTART;VALUE=DATE;VALUE=DATE:20261205' -> ('DTSTART', ['VALUE=DATE', ...], '20261205')."""
    q = False
    for i, ch in enumerate(line):
        if ch == '"':
            q = not q
        elif ch == ":" and not q:
            head, value = line[:i], line[i + 1:]
            name, *params = head.split(";")
            return name.upper(), params, value
    return None, [], ""


def _unescape(v):
    return re.sub(r"\\([\\;,nN])", lambda m: " " if m.group(1) in "nN" else m.group(1), v)


def _when(params, value):
    """(date, datetime|None): a VALUE=DATE is a local date; ...Z is UTC; a
    TZID is that zone; a floating time is local."""
    v = value.strip()
    if any(p.upper() == "VALUE=DATE" for p in params) or re.fullmatch(r"\d{8}", v):
        d = datetime.strptime(v[:8], "%Y%m%d").date()
        return d, None
    dt = datetime.strptime(v.rstrip("Z")[:15], "%Y%m%dT%H%M%S")
    if v.endswith("Z"):
        from datetime import timezone
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        tz = next((p.split("=", 1)[1].strip('"') for p in params if p.upper().startswith("TZID=")), None)
        if tz:
            from zoneinfo import ZoneInfo
            try:
                dt = dt.replace(tzinfo=ZoneInfo(tz))
            except Exception:
                pass
    dt = dt.astimezone()                                   # naive = local
    return dt.date(), dt


def parse_ics(text):
    """Every VEVENT as {'summary', 'date', 'dt' (aware local or None), 'uid'}."""
    text = re.sub(r"\r\n?", "\n", text or "")
    text = re.sub(r"\n[ \t]", "", text)                       # unfold
    events, cur = [], None
    for line in text.split("\n"):
        if line.strip() == "BEGIN:VEVENT":
            cur = {}
            continue
        if line.strip() == "END:VEVENT":
            if cur and cur.get("DTSTART"):
                try:
                    d, dt = _when(*cur["DTSTART"])
                except ValueError:
                    cur = None
                    continue
                events.append({"summary": _unescape(cur.get("SUMMARY", ([], ""))[1]).strip(),
                               "date": d, "dt": dt, "uid": cur.get("UID", ([], ""))[1]})
            cur = None
            continue
        if cur is None:
            continue
        name, params, value = _split_prop(line)
        if name and name not in cur:
            cur[name] = (params, value)
    return events


def canvas_due(events, day, now, days=7):
    """[(label, title)] due from now through `day` + days; past items dropped;
    the same title at the same due time once."""
    last = day + timedelta(days=days)
    rows, seen = [], set()
    for e in events:
        if e["dt"] is not None:
            if e["dt"] < now or e["dt"].date() > last:
                continue
        elif not (day <= e["date"] <= last):
            continue
        key = (" ".join(e["summary"].lower().split()), (e["dt"] or e["date"]).isoformat())
        if key in seen:
            continue
        seen.add(key)
        label = _day_label(e["date"], day) + (f", {_clock(e['dt'])}" if e["dt"] is not None else "")
        rows.append(((e["date"], 0 if e["dt"] is None else 1, e["dt"].isoformat() if e["dt"] else ""),
                     label, e["summary"] or "(untitled)"))
    rows.sort(key=lambda r: r[0])
    return [(label, title) for _, label, title in rows]


# ─── the block ────────────────────────────────────────────────────────────────

def _recipient_phone(cfg):
    import chip_config
    r = str(cfg.get("recipient") or "admin")
    return chip_config.ADMIN_PHONE if r == "admin" else r


def _part(title, empty, fn):
    try:
        items = fn()
    except Exception as e:
        _log(f"{title.split(',')[0].lower()} not read ({type(e).__name__})")
        return f"**{title}:** not read this morning."
    if not items:
        return f"**{title}:** {empty}"
    lines = [f"**{title}**", ""]
    for label, text in items[:MAX_LINES]:
        lines.append(f"- {_esc(label, 40)} — {_esc(text)}")
    if len(items) > MAX_LINES:
        lines.append(f"- … and {len(items) - MAX_LINES} more")
    return "\n".join(lines)


def build(cfg, day=None, now=None, calendar_fn=None, reminders_fn=None, ics_fn=None, vpn_down=None):
    """The block as markdown, or "" when today.enabled is off."""
    t = cfg.get("today") or {}
    if not t.get("enabled"):
        return ""
    now = now or datetime.now().astimezone()
    day = day or now.date()
    days = int(t.get("canvas_days", 7))
    if calendar_fn is None:
        def calendar_fn():
            return calendar_events(day, t.get("calendars") or None)
    if reminders_fn is None:
        def reminders_fn():
            return reminders_today(day, _recipient_phone(cfg))
    if ics_fn is None:
        def ics_fn():
            from skills import web_utils
            if (vpn_down or web_utils.vpn_down)():           # never the home route
                raise ConnectionError("VPN down")
            return fetch_ics()
    parts = ["## Today", "",
             _part("Calendar", "nothing today.", calendar_fn), "",
             _part("Reminders", "none today.", reminders_fn), "",
             _part(f"Canvas, due in the next {days} days", "nothing due.",
                   lambda: canvas_due(parse_ics(ics_fn()), day, now, days)), ""]
    return "\n".join(parts) + "\n"


def build_timed(cfg, day=None, timeout=TIMEOUT, **kw):
    """build() with a hard wall: a hung API call skips the block, never the brief."""
    box = {}

    def _go():
        try:
            box["md"] = build(cfg, day, **kw)
        except Exception as e:
            box["err"] = type(e).__name__
    th = threading.Thread(target=_go, daemon=True, name="brief-today")
    th.start()
    th.join(timeout)
    if th.is_alive():
        _log(f"skipped: not done in {timeout}s")
        return ""
    if "err" in box:
        _log(f"skipped ({box['err']})")
        return ""
    return box.get("md", "")


if __name__ == "__main__":
    import sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    from skills.brief import config as bconfig
    c = bconfig.load()
    c["today"] = dict(c.get("today") or {}, enabled=True)
    print(build_timed(c, date.today()) or "(no block)")
