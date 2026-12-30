"""Morning brief Today block (Phase 5, 3 Dec 2026): calendar + reminders + Canvas ICS.

Standalone, no pytest, no network, no Google, no models. The calendar API,
the reminders and the ICS feed are invented fakes; no real file is read or
written. Exits non-zero on failure.
"""
import io
import os
import sys
import time
from contextlib import redirect_stdout
from datetime import date, datetime

os.environ["TZ"] = "America/Denver"
time.tzset()
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from skills.brief import pipeline, today as TB  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:500]}")


DAY = date(2026, 12, 10)
NOW = datetime(2026, 12, 10, 5, 45).astimezone()
ON = {"recipient": "admin", "today": {"enabled": True, "canvas_days": 7}}

print("Canvas ICS")
ICS = "\r\n".join([
    "BEGIN:VCALENDAR", "VERSION:2.0",
    "BEGIN:VEVENT", "UID:event-assignment-1", "DTSTART;VALUE=DATE;VALUE=DATE:20261211",
    "SUMMARY:Essay 2\\, final draft [ABC 101]", "END:VEVENT",
    "BEGIN:VEVENT", "UID:event-assignment-2", "DTSTART;VALUE=DATE;VALUE=DATE:20261211",
    "SUMMARY:Essay 2\\, final draft [ABC 101]", "END:VEVENT",                       # the feed's duplicate
    "BEGIN:VEVENT", "UID:event-assignment-3", "DTSTART:20261212T010000Z",            # 6 PM on the 11th, local
    "SUMMARY:Problem set 4 [XYZ 2", " 00]", "END:VEVENT",                            # folded line
    "BEGIN:VEVENT", "UID:event-calendar-event-4", "DTSTART;TZID=America/Denver:20261216T235900",
    "SUMMARY:Peer review\\; round 1 [XYZ 200]", "END:VEVENT",
    "BEGIN:VEVENT", "UID:event-assignment-5", "DTSTART:20261210T110000Z",            # 4 AM today: past
    "SUMMARY:Quiz 3 [ABC 101]", "END:VEVENT",
    "BEGIN:VEVENT", "UID:event-assignment-6", "DTSTART;VALUE=DATE:20261218",         # beyond 7 days
    "SUMMARY:Final paper [ABC 101]", "END:VEVENT",
    "BEGIN:VEVENT", "UID:event-assignment-7", "DTSTART;VALUE=DATE:20261212",         # same title, other course
    "SUMMARY:Course survey [XYZ 200]", "END:VEVENT",
    "BEGIN:VEVENT", "UID:event-assignment-8", "DTSTART;VALUE=DATE:20261212",
    "SUMMARY:Course survey [ABC 101]", "END:VEVENT",
    "END:VCALENDAR", ""])
due = TB.canvas_due(TB.parse_ics(ICS), DAY, NOW, 7)
check("past items dropped, beyond-window dropped, duplicates once, UTC shown in local time, sorted",
      due == [("Tomorrow", "Essay 2, final draft [ABC 101]"),
              ("Tomorrow, 6 PM", "Problem set 4 [XYZ 200]"),
              ("Sat 12 Dec", "Course survey [XYZ 200]"),
              ("Sat 12 Dec", "Course survey [ABC 101]"),
              ("Wed 16 Dec, 11:59 PM", "Peer review; round 1 [XYZ 200]")], due)

print("calendar")


class FakeCal:
    def __init__(self):
        self.asked = []

    def cal_list(self):
        return [{"id": "me@example.invalid", "selected": True},
                {"id": "house@example.invalid", "selected": True},
                {"id": "feed@import.calendar.google.com", "selected": True},
                {"id": "hidden@example.invalid", "hidden": True}]

    def cal_events(self, cal, tmin, tmax, q=None):
        self.asked.append((cal, tmin, tmax))
        ev = {"me@example.invalid": [
                  {"iCalUID": "u1", "summary": "Vet visit", "start": {"dateTime": "2026-12-10T08:30:00-07:00"},
                   "end": {"dateTime": "2026-12-10T09:30:00-07:00"}},
                  {"iCalUID": "u2", "summary": "Cancelled lunch", "status": "cancelled",
                   "start": {"dateTime": "2026-12-10T12:00:00-07:00"}, "end": {"dateTime": "2026-12-10T13:00:00-07:00"}},
                  {"iCalUID": "u3", "summary": "Declined call", "attendees": [{"self": True,
                                                                              "responseStatus": "declined"}],
                   "start": {"dateTime": "2026-12-10T14:00:00-07:00"}, "end": {"dateTime": "2026-12-10T15:00:00-07:00"}},
                  {"iCalUID": "u4", "summary": "Hay delivery", "start": {"dateTime": "2026-12-10T15:00:00-07:00"},
                   "end": {"dateTime": "2026-12-10T16:00:00-07:00"}}],
              "house@example.invalid": [
                  {"iCalUID": "u5", "summary": "Hay delivery (front gate)",
                   "start": {"dateTime": "2026-12-10T15:00:00-07:00"}, "end": {"dateTime": "2026-12-10T16:00:00-07:00"}},
                  {"iCalUID": "u1", "summary": "Vet visit", "start": {"dateTime": "2026-12-10T08:30:00-07:00"},
                   "end": {"dateTime": "2026-12-10T09:30:00-07:00"}},
                  {"iCalUID": "u6", "summary": "Market day", "start": {"date": "2026-12-10"},
                   "end": {"date": "2026-12-11"}}]}
        return ev.get(cal, [{"summary": "should not be read", "start": {"date": "2026-12-10"}}])


api = FakeCal()
cal = TB.calendar_events(DAY, None, api)
check("today's events: all-day first, cancelled/declined out, one copy per event, imported + hidden calendars "
      "not read", cal == [("All day", "Market day"), ("8:30 AM", "Vet visit"),
                         ("3 PM", "Hay delivery (front gate)")]
      and [a[0] for a in api.asked] == ["me@example.invalid", "house@example.invalid"], (cal, api.asked))
check("…the window is local midnight to midnight",
      api.asked[0][1].startswith("2026-12-10T00:00:00-07:00") and api.asked[0][2].startswith("2026-12-11T00:00:00"),
      api.asked[0])

print("reminders")
ME, OTHER = "+15550100001", "+15550100002"
RS = [{"fire_at": "2026-12-10T16:00:00", "recipient_phone": ME, "message": "Call the farrier"},
      {"fire_at": "2026-12-10T07:00:00", "recipient_phone": ME, "message": "Feed\n the  hens"},
      {"fire_at": "2026-12-10T09:00:00", "recipient_phone": ME, "message": "Already sent", "fired": True},
      {"fire_at": "2026-12-10T10:00:00", "recipient_phone": ME, "message": "Cancelled", "cancelled": True},
      {"fire_at": "2026-12-10T11:00:00", "recipient_phone": ME, "message": "note to self", "type": "followup"},
      {"fire_at": "2026-12-10T12:00:00", "recipient_phone": OTHER, "message": "Someone else's"},
      {"fire_at": "2026-12-11T08:00:00", "recipient_phone": ME, "message": "Tomorrow"}]
rem = TB.reminders_today(DAY, ME, RS)
check("the recipient's pending reminders firing today, in time order (fired, cancelled, follow-ups, other "
      "people's and tomorrow's left out)", rem == [("7 AM", "Feed\n the  hens"), ("4 PM", "Call the farrier")], rem)

print("the block")
called = []
off = TB.build({"today": {"enabled": False}}, DAY, NOW, calendar_fn=lambda: called.append(1),
               reminders_fn=lambda: called.append(1), ics_fn=lambda: called.append(1))
check("switched off: no block and no source is read", off == "" and called == [], (off, called))
SECRET = "https://canvas.example.invalid/feeds/calendars/user_TOKEN123.ics"


def bad_cal():
    raise RuntimeError("calendar exploded")


def leaky_ics():
    raise ConnectionError(f"Max retries exceeded with url: {SECRET}")


buf = io.StringIO()
with redirect_stdout(buf):
    md = TB.build(ON, DAY, NOW, calendar_fn=bad_cal, reminders_fn=lambda: rem, ics_fn=leaky_ics)
check("one part failing says so in one line; the others still show",
      md.startswith("## Today\n") and "**Calendar:** not read this morning." in md
      and "- 7 AM — Feed the hens" in md and "**Canvas, due in the next 7 days:** not read this morning." in md, md)
check("…and the feed's URL (its token) is never printed or rendered",
      "TOKEN123" not in md and "TOKEN123" not in buf.getvalue(), buf.getvalue())
import requests  # noqa: E402
_get = requests.get
requests.get = lambda *a, **k: (_ for _ in ()).throw(requests.exceptions.ConnectionError(f"failed: {SECRET}"))
try:
    TB.fetch_ics(SECRET)
    leak = "no error"
except Exception as e:
    leak = f"{e} {e.__cause__} {e.__context__ if not e.__suppress_context__ else ''}"
requests.get = _get
check("a fetch error names the error type only", "TOKEN123" not in leak and "ConnectionError" in leak, leak)
md = TB.build(ON, DAY, NOW, calendar_fn=lambda: [("9 AM", "Sale *50%* off [link](http://x.invalid) <b>")],
              reminders_fn=lambda: [], ics_fn=lambda: ICS)
check("outside text cannot become markup or a link", "\\*50%\\*" in md and "[link\\](" in md and "&lt;b&gt;" in md
      and "**Reminders:** none today." in md, md)

print("in the brief")
BODY = "## Weather — Example County\n\n| Day | High |\n"
check("flag off: the brief is exactly what it was", pipeline.with_today({"today": {"enabled": False}}, DAY, BODY)
      is BODY and pipeline.with_today({}, DAY, BODY) is BODY)


def boom(cfg, day):
    raise RuntimeError("today exploded")


buf = io.StringIO()
with redirect_stdout(buf):
    same = pipeline.with_today(ON, DAY, BODY, build=boom)
check("flag on, block fails: the brief goes on unchanged and the skip is logged",
      same is BODY and "today block skipped" in buf.getvalue(), buf.getvalue())
check("flag on: the block sits on top", pipeline.with_today(ON, DAY, BODY, build=lambda c, d: "## Today\n\nx\n")
      == "## Today\n\nx\n\n" + BODY)
t0 = time.time()
with redirect_stdout(io.StringIO()):
    hung = TB.build_timed(ON, DAY, timeout=0.5, now=NOW, calendar_fn=lambda: time.sleep(5),
                          reminders_fn=lambda: [], ics_fn=lambda: ICS)
check("a hung source skips the block within its time limit", hung == "" and time.time() - t0 < 2,
      (hung, time.time() - t0))

print()
if FAILS:
    print(f"{len(FAILS)} FAILED:")
    for f in FAILS:
        print(" -", f)
    sys.exit(1)
print("all checks passed")
