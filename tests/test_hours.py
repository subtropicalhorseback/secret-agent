"""The ranch hours log (skills/hours.py, Build 3a, 4 Dec 2026): everyone logs their own hours through
one tool, with a follow-up every 2 h until a session is closed (none 21:00-07:00), a machine hour meter,
code guards on every time, the `hours:` backstop, the open session in the per-message context, and
books_report what=hours.

Standalone, no pytest, no network: temp receipts DB, invented work and dates (2030), people from
chip_config. Exits non-zero on failure.
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["CHIP_BOOKS_CONFIG"] = os.path.join(ROOT, "config", "books.example.yaml")
T = tempfile.mkdtemp(prefix="hours_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_RECEIPTS_DB": "receipts.db", "CHIP_SKILLS_DISABLED": "skills_off.json"}.items():
    os.environ[k] = os.path.join(T, v)

import chip_config  # noqa: E402
from skills import books as B  # noqa: E402
from skills import hours as H  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


ADMIN = chip_config.ADMIN_PHONE
others = [p for p in chip_config.USERS_FULL if p != ADMIN]
PARTNER = next((p for p in others if chip_config.USERS_FULL[p].get("tier") == "admin"), others[0])
CHILD = next((p for p in others if chip_config.USERS_FULL[p].get("tier") != "admin"), others[-1])
NAME = {p: chip_config.name_by_phone(p) for p in (ADMIN, PARTNER, CHILD)}
H.WRITES_OK = lambda: True
D0 = datetime(2030, 3, 6, 9, 0)          # a Wednesday


def at(h, m=0, days=0):
    return D0.replace(hour=h, minute=m) + timedelta(days=days)


def run(sender, now, **a):
    return H.run("ranch_hours", a, sender=sender, now=now)


def rows(sql, *args):
    c = H.connect()
    try:
        return [dict(r) for r in c.execute(sql, args)]
    finally:
        c.close()


print("the tool")
tool = H.CHIP_TOOLS[0]
props = tool["input_schema"]["properties"]
check("one tool, offered to every user", tool["name"] == "ranch_hours" and tool.get("any_user") is True)
check("no person field: the person is always the sender", not any(k in props for k in ("person", "who", "user", "name")),
      list(props))
check("enterprises are the open ones (no pigs)", "Pigs" not in props["enterprise"]["enum"]
      and "Hay" in props["enterprise"]["enum"], props["enterprise"]["enum"])

print("start, the open session, the context line")
r = run(PARTNER, at(9, 0), action="start", task="fencing", enterprise="Hay")
check("the partner starts fencing", r.startswith("Started T1 fencing, Hay at 9:00 AM today"), r)
line = H.context_line(PARTNER, now=at(10, 15))
check("her context names the open session and how to close it",
      "T1" in line and "fencing" in line and "1 h 15 m so far" in line and "ranch_hours stop" in line, line)
check("nobody else's context mentions it", H.context_line(ADMIN, now=at(10, 15)) == ""
      and H.context_line(CHILD, now=at(10, 15)) == "")
r = run(PARTNER, at(9, 30), action="start", task="feeding")
check("a second start is refused and names the open one", r.startswith("Not saved") and "fencing" in r and "T1" in r, r)
check("…nothing was added", len(rows("SELECT * FROM ranch_hours")) == 1)

print("follow-ups every 2 h, none 21:00-07:00, claimed before the send")
check("none before 2 h", H.prompts_due(now=at(10, 59)) == [])
due = H.prompts_due(now=at(11, 0))
check("one at 2 h, to her phone", len(due) == 1 and due[0][0] == PARTNER
      and due[0][1] == "Still on fencing (since 9:00 AM today)? Say done when you stop.", due)
check("claimed: the next beat sends nothing (a refused send never repeats)", H.prompts_due(now=at(11, 1)) == [])
check("none before the next 2 h", H.prompts_due(now=at(12, 59)) == [])
check("again at 4 h", len(H.prompts_due(now=at(13, 0))) == 1)
check("again at 6 h", len(H.prompts_due(now=at(15, 0))) == 1)
check("…and 8 h", len(H.prompts_due(now=at(17, 0))) == 1)
check("…and 10 h", len(H.prompts_due(now=at(19, 0))) == 1)
check("none in quiet hours (21:00)", H.prompts_due(now=at(21, 0)) == [])
check("none in quiet hours (23:30)", H.prompts_due(now=at(23, 30)) == [])
check("none in quiet hours (6:59 next day)", H.prompts_due(now=at(6, 59, days=1)) == [])
due = H.prompts_due(now=at(7, 0, days=1))
check("7:00 next day asks when she stopped", len(due) == 1 and "When did you stop?" in due[0][1]
      and "9:00 AM yesterday" in due[0][1], due)
check("prompt count recorded", rows("SELECT prompts FROM ranch_hours WHERE id=1")[0]["prompts"] == 6)

print("closing a session")
r = run(PARTNER, at(7, 5, days=1), action="stop")
check("a bare stop after an overnight is refused: ask when", r.startswith("Not saved") and "ask when they stopped" in r, r)
line = H.context_line(PARTNER, now=at(7, 5, days=1))
check("…and her context says a bare stop won't do", "ask when" in line, line)
r = run(PARTNER, at(7, 5, days=1), action="stop", ended="2030-03-06T08:00")
check("a stop before the start is refused", r.startswith("Not saved") and "isn't after the start" in r, r)
r = run(PARTNER, at(7, 5, days=1), action="stop", ended="2030-03-07T09:00")
check("a stop in the future is refused", r.startswith("Not saved") and "hasn't happened" in r, r)
r = run(PARTNER, at(7, 5, days=1), action="stop", ended="2030-03-07T06:00")
check("a 21-hour session is refused", r.startswith("Not saved") and "21 h 00 m" in r, r)
r = run(PARTNER, at(7, 5, days=1), action="stop", ended="2030-03-06T17:30")
check("closed with the time she gives: 8.5 h", r.startswith("Closed T1 fencing: 8.5 h (9:00 AM yesterday to 5:30 PM yesterday)"), r)
check("no more prompts once closed", H.prompts_due(now=at(11, 0, days=1)) == [])
check("context clear once closed", H.context_line(PARTNER, now=at(7, 6, days=1)) == "")

r = run(ADMIN, at(13, 0), action="start", task="hauling hay", enterprise="Freezer beef", started="2030-03-06T12:40")
check("the admin starts with a time given", r.startswith("Started T2 hauling hay, Freezer beef at 12:40 PM today"), r)
r = run(ADMIN, at(13, 30), action="stop", ended="13:20")
check("a bare clock time is today: 40 m", r.startswith("Closed T2 hauling hay: 0.67 h"), r)
r = run(CHILD, at(14, 0), action="start", task="feeding chickens")
r2 = run(CHILD, at(15, 10), action="stop")
check("the child starts and a bare done closes it (1 h 10 m)", r.startswith("Started T3") and
      r2.startswith("Closed T3 feeding chickens: 1.17 h"), (r, r2))
r = run(CHILD, at(15, 30), action="stop", ended="16:00")
check("a bare time later than now needs a date", r.startswith("Not saved"), r)

print("switching tasks")
run(ADMIN, at(8, 0, days=1), action="start", task="fencing")
r = run(ADMIN, at(10, 0, days=1), action="start", task="welding gate hinges", enterprise="Infrastructure",
        switch=True, started="2030-03-07T09:45")
check("switch closes the open one when the new one starts", "Closed T4 fencing: 1.75 h" in r and "Started T5" in r, r)
run(ADMIN, at(11, 0, days=1), action="stop")

print("hours after the fact")
r = run(PARTNER, at(18, 0, days=1), action="log", task="mowing", hours=3, date="yesterday", enterprise="Hay")
check("3 h yesterday", r.startswith("Logged T6 mowing, Hay: 3 h on Wed 6 Mar"), r)
check("0 h refused", run(PARTNER, at(18, 0, days=1), action="log", task="x", hours=0).startswith("Not saved"))
check("17 h refused", run(PARTNER, at(18, 0, days=1), action="log", task="x", hours=17).startswith("Not saved"))
check("a future date refused", run(PARTNER, at(18, 0, days=1), action="log", task="x", hours=1,
                                    date="2030-03-09").startswith("Not saved"))
check("an unknown enterprise refused", run(PARTNER, at(18, 0, days=1), action="log", task="x", hours=1,
                                            enterprise="Pigs").startswith("Not saved"))

print("the hour meter")
r = run(ADMIN, at(9, 0), action="meter", equipment="tractor", reading=12.4)
check("first reading", r.startswith("Meter M1: tractor at 12.4 h on Wed 6 Mar (first reading)"), r)
r = run(ADMIN, at(9, 0, days=1), action="meter", equipment="the Tractor", reading=14)
check("the same machine by another wording: +1.6 h", "+1.6 h since 6 Mar" in r, r)
r = run(CHILD, at(10, 0, days=1), action="meter", equipment="tractor", reading=13)
check("a lower reading is refused", r.startswith("Not saved") and "doesn't go back" in r and "M2" in r, r)
r = run(ADMIN, at(10, 0, days=1), action="meter", equipment="tractor", reading=310)
check("a jump past the clock is refused", r.startswith("Not saved") and "more than the clock allows" in r, r)
r = run(CHILD, at(10, 0, days=1), action="change", id="M2", void=True)
check("someone else's reading can't be voided", r.startswith("Not saved") and "isn't one of" in r, r)
r = run(ADMIN, at(10, 0, days=1), action="change", id="M2", void=True)
check("his own can", r == "M2 voided.", r)
r = run(ADMIN, at(10, 5, days=1), action="meter", equipment="tractor", reading=13.5)
check("then the right one", "+1.1 h since 6 Mar" in r, r)

print("changes, own entries only")
r = run(CHILD, at(19, 0, days=1), action="change", id="T6", task="raking")
check("the child can't change the partner's entry", r.startswith("Not saved") and "isn't one of" in r, r)
r = run(PARTNER, at(19, 0, days=1), action="change", id="T6", hours=2.5)
check("she can change her logged hours", r.startswith("Changed T6 (2.5 h)"), r)
r = run(PARTNER, at(19, 0, days=1), action="change", id="T1", hours=2)
check("a timed session takes times, not hours", r.startswith("Not saved") and "change those instead" in r, r)
r = run(PARTNER, at(19, 0, days=1), action="change", id="T1", ended="2030-03-06T16:30")
check("…and a new stop time recomputes it", r.startswith("Changed T1") and "7.5 h" in r, r)
r = run(PARTNER, at(19, 1, days=1), action="log", task="oops", hours=1)
r = run(PARTNER, at(19, 2, days=1), action="change", id="T7", void=True)
check("void, never deleted", r == "T7 voided." and rows("SELECT status FROM ranch_hours WHERE id=7")[0]["status"] == "void", r)

print("the write gate, strangers")
H.WRITES_OK = lambda: False
check("no write outside the user's own untainted Signal turn", run(ADMIN, at(12, 0, days=1), action="start",
                                                                   task="x") == H.REFUSED)
check("…list still answers", "last" in run(ADMIN, at(12, 0, days=1), action="list"))
H.WRITES_OK = lambda: True
check("a stranger is refused", H.run("ranch_hours", {"action": "list"}, sender="+15550000000").startswith(
    "The hours log is for household members only"))

print("lists and the report")
r = run(PARTNER, at(19, 5, days=1), action="list")
check("her list: her entries, the month total, the meters", "T1 fencing" in r and "T6" in r and "T3" not in r
      and "March so far: 10 h" in r and "Meters: tractor 13.5 h" in r, r)
c = B.connect()
rep = B.report(c, "hours", 2030)
c.close()
n_admin, n_partner, n_child = NAME[ADMIN], NAME[PARTNER], NAME[CHILD]
check("books_report hours: total, by person, month, enterprise",
      "Total 14.83 h" in rep and f"{n_partner} 10 h" in rep and f"{n_child} 1.17 h" in rep
      and f"{n_admin} 3.67 h" in rep and "2030-03 14.83 h" in rep and "Hay 10 h" in rep and "Not tagged" in rep, rep)
check("…and the meter's hours by month", "Meter tractor: 13.5 h on 7 Mar; used 2030-03 1.1 h (first reading 12.4 on 6 Mar)" in rep, rep)
run(CHILD, at(16, 0, days=1), action="start", task="egg run")
c = B.connect()
rep = B.report(c, "hours", 2030)
c.close()
check("an open session is listed, not counted", "Open now:" in rep and "egg run" in rep and "Total 14.83 h" in rep, rep)
run(CHILD, at(16, 30, days=1), action="stop")

print("the hours: backstop")
cmd = lambda s, p, now: H.command(p, s, now=now)  # noqa: E731
check("start", cmd(CHILD, "start sweeping the barn", at(8, 0, days=2)).startswith("Started T"))
check("done at a time", cmd(CHILD, "done at 9:15 am", at(10, 0, days=2)).startswith("Closed T")
      and "1.25 h" in cmd(CHILD, "list", at(10, 0, days=2)))
r = cmd(ADMIN, "2 fencing yesterday", at(10, 0, days=2))
check("hours after the fact", r.startswith("Logged T") and "2 h on Thu 7 Mar" in r, r)
r = cmd(ADMIN, "tractor 14.2", at(10, 0, days=2))
check("a meter reading", r.startswith("Meter M") and "+0.7 h" in r, r)
check("void", cmd(ADMIN, "void T2", at(10, 0, days=2)) == "T2 voided.")
check("nonsense gets the usage line", cmd(ADMIN, "please", at(10, 0, days=2)) == H.HELP)
check("a stranger is refused", H.command("list", "+15550000000").startswith("Hours are logged by household"))

print("the coordinator: command, context, tool visibility, the beat")
import coordinator as co  # noqa: E402
from skills import tool_calling  # noqa: E402
check("hours: is a builtin anyone may run", co.COMMAND_MAP.get("hours") == ("builtin", "hours")
      and "hours:" in co.COMMAND_PREFIXES and co._denied_reason("hours", "list", CHILD) is None)
user_tools = {t.get("name") for t in tool_calling.tools_for("user")}
check("the child tier sees ranch_hours", "ranch_hours" in user_tools, sorted(user_tools)[:50])
H.start(H.connect(), n_partner, "checking water", now=datetime.now() - timedelta(minutes=20))
stable, semi, vol = co.load_context_blocks(PARTNER)
check("an open session rides in the per-message context, never the cached prompt",
      "RANCH HOURS" in vol and "checking water" in vol and "RANCH HOURS" not in stable, vol[:300])
src = open(os.path.join(ROOT, "coordinator.py")).read()
beat = src[src.index("async def reminder_checker"):src.index("Herd notes from the others")]
check("the beat sends each claimed prompt as scheduled and logs it to their history",
      "prompts_due" in beat and 'kind="scheduled"' in beat.split("prompts_due")[1][:400]
      and "log_to_buffer(_hphone" in beat)

print()
if FAILS:
    print(f"{len(FAILS)} FAILED:")
    for f in FAILS:
        print("  " + f)
    sys.exit(1)
print("all passed")
