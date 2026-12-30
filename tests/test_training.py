"""The training log (skills/training.py, 25 Dec 2026): everyone logs their own workouts through one tool,
append-only (a change adds a row that points back, a void is a status), their words kept verbatim, a plan
workbook read by date, the `train:` backstop and today's plan in the per-message context.

Standalone, no pytest, no network: temp training DB, an invented plan workbook built here (2030), people
from chip_config. Exits non-zero on failure.
"""
import asyncio
import os
import sys
import tempfile
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="training_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_TRAINING_DB": "training.db", "CHIP_TRAINING_CONFIG": "training.yaml",
             "CHIP_TRAINING_EXPORT_DIR": "docs", "CHIP_SKILLS_DISABLED": "skills_off.json"}.items():
    os.environ[k] = os.path.join(T, v)

import openpyxl  # noqa: E402

import chip_config  # noqa: E402
from skills import send_gate  # noqa: E402
from skills import training as TR  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


ADMIN = chip_config.ADMIN_PHONE
others = [p for p in chip_config.USERS_FULL if p != ADMIN]
PARTNER = next((p for p in others if chip_config.USERS_FULL[p].get("tier") == "admin"), others[0])
CHILD = next((p for p in others if chip_config.USERS_FULL[p].get("tier") != "admin"), others[-1])
ME = chip_config.name_by_phone(ADMIN).lower()
TR.WRITES_OK = lambda: True

# ─── an invented plan: 3 weeks from Mon 4 Mar 2030, Mondays off ───────────────
MON = date(2030, 3, 4)
wb = openpyxl.Workbook()
ws = wb.active
ws.title = "Plan"
ws.append(["The weeks"])
ws.append(["Mondays are off."])
ws.append([])
ws.append(["Week", "Monday", "Phase", "Focus", "Tue: run", "Wed: legs", "Fri: ruck", "Sun: long run",
           "Calisthenics, % of max"])
ws.append([1, datetime(2030, 3, 4), "Base", "Go easy", "Run 20 min easy", "TEST: max push-ups. Then legs",
           "20 lb, 1 lap (1.2 miles), under 30:00", "Long run: 2 miles", 0.5])
ws.append([2, datetime(2030, 3, 11), "Base", None, "Run 22 min easy", "Legs",
           "20 lb, 1 lap (1.2 miles), under 29:00", "Long run: 2.5 miles", 0.5])
ws.append([3, datetime(2030, 3, 18), "Build", "Down week", "Run 15 min easy", "Legs, light",
           "TEST: 20 lb, 1 lap, under 28:00", "Long run: 3 miles", 0.4])
ws.append([])
ws.append(["A note row after the table."])
ls = wb.create_sheet("Lifts")
ls.append(["Lifts"])
ls.append([])
ls.append(["Lift", "Start", "Adds", "Best set in your log"])
ls.append(["Goblet squat", 40, 5, "50 x 10, Jan 2029"])
ls.append([])
ls.append(["Week by week"])
ls.append(["Week", "Monday", "Goblet squat", "Missed goblet squat"])
for i in range(3):
    ls.append([i + 1, datetime(2030, 3, 4) + timedelta(days=7 * i), 40 + 5 * i, False])
gs = wb.create_sheet("Goals")
gs.append(["Goal", "Target", "Best so far"])
gs.append(["Ruck, 20 lb, 1 lap", "28:00", "Not yet"])
gs.append([])
gs.append(["Test", "Week", "Aim", "Day"])
gs.append(["Ruck, 20 lb, 1 lap", 3, "Under 28:00", datetime(2030, 3, 22)])
PLAN = os.path.join(T, "plan.xlsx")
wb.save(PLAN)
with open(os.environ["CHIP_TRAINING_CONFIG"], "w") as f:
    f.write(f"plans:\n  {ME}:\n    path: {PLAN}\n")

NOW = datetime(2030, 3, 8, 18, 0)        # Fri, week 1


def run(sender, now=NOW, **a):
    return TR.run("training_log", a, sender=sender, now=now)


def rows(sql, *args):
    c = TR.connect()
    try:
        return [dict(r) for r in c.execute(sql, args)]
    finally:
        c.close()


print("plan reader")
p = TR.load_plan(ME)
check("three plan weeks, the note row ignored", p and len(p["weeks"]) == 3, p and p["weeks"])
check("the lift table and the week-by-week lifts both read", p["lifts"][0].get("Start") == 40
      and p["lift_weeks"].get(2, {}).get("Goblet squat") == 45, p["lift_weeks"])
check("missed-box columns are left out", "Missed goblet squat" not in p["lift_weeks"].get(1, {}))
check("goals and the dated tests read", p["goals"] and p["tests"][0].get("Aim") == "Under 28:00", p["tests"])
check("Monday is a rest day", "rest day" in TR.plan_text(ME, MON), TR.plan_text(ME, MON))
check("Friday's session by its column", "20 lb, 1 lap" in TR.plan_text(ME, date(2030, 3, 8)))
check("the day after the last week is outside the plan", TR.plan_text(ME, date(2030, 3, 25)) == "")
check("the day before the first week is outside the plan", TR.plan_text(ME, date(2030, 3, 3)) == "")
full = TR.plan_text(ME, date(2030, 3, 13), full=True)
check("a legs day carries the week's lift numbers", "Goblet squat 45" in full, full)
check("the calisthenics column reads as a percent", "50%" in full, full)
full = TR.plan_text(ME, date(2030, 3, 22), full=True)
check("a test dated that day is named", "Test: Ruck, 20 lb, 1 lap" in full and "Under 28:00" in full, full)
check("no lift numbers on a ruck day", "Goblet squat" not in full, full)
check("kind from the column", TR.kind_of("Fri: ruck", "20 lb") == "ruck"
      and TR.kind_of("Wed: legs", "Legs") == "lift" and TR.kind_of("Fri: ruck", "TEST: 20 lb") == "ruck"
      and TR.kind_of("Notes", "TEST: something") == "test")
for cell, want in (("25 lb (one bag), 1 lap (1.4 miles), aim under 31:00", (25, 1, 1.4)),
                   ("35 lb (one bag plus 10 lb of gravel), 2 laps (2.8 miles)", (35, 2, 2.8)),
                   ("Long run: 2 miles, run 1 min, walk 1 min", (None, None, 2)),
                   ("Tempo: 10 min easy, 3 x 1 mile at tempo with 2 min jog", (None, None, None)),
                   ("50 lb (both bags), 1\u00bd laps (2.1 miles)", (50, 1.5, 2.1)),
                   ("TEST: 5k time trial, aim under 27:30", (None, None, 3.11)),
                   ("Run/walk 20 min: run 1 min, walk 1 min, 10 times", (None, None, None))):
    got = TR.cell_numbers(cell)
    check(f"cell numbers: {cell[:40]}", (got["load_lb"], got["laps"], got["miles"]) == want, got)
check("no plan for someone without one", TR.plan_text(chip_config.name_by_phone(CHILD).lower(),
                                                          date(2030, 3, 8)) == "")

print("parsing")
check("times read", TR.parse_time("25:10") == 1510 and TR.parse_time("1:02:03") == 3723
      and TR.parse_time("52 min") == 3120 and TR.parse_time(30) == 1800)
try:
    TR.parse_time("soon")
    check("a bad time refused", False)
except TR.TrainingError:
    check("a bad time refused", True)
check("clock", TR.clock(1510) == "25:10" and TR.clock(3723) == "1:02:03")

print("log")
r = run(ADMIN, action="log", kind="ruck", load_lb=20, laps=1, miles=1.2, time="27:40",
        words="ruck 20 lb 1 lap 27:40")
check("a ruck is logged with an id", r.startswith("Logged W1"), r)
check("the summary shows load, laps, time and pace", "20 lb" in r and "27:40" in r and "/mi" in r, r)
row = rows("SELECT * FROM sessions WHERE id=1")[0]
check("its plan day is attached", row["plan_week"] == 1 and "20 lb, 1 lap" in (row["planned"] or ""), row)
check("the person is the sender", row["person"] == ME, row["person"])

tok = send_gate.begin(ADMIN, 1, False, "squats 3x5 at 45, felt good", "signal")
try:
    r = run(ADMIN, now=NOW + timedelta(days=-2), action="log", kind="lift", date="2030-03-06",
            sets=[{"exercise": "Goblet squat", "sets": 3, "reps": 5, "weight_lb": 45}], words="squats")
finally:
    send_gate._turn.reset(tok)
check("a lift with three sets", "(3 sets)" in r and "goblet squat 45x5, 45x5, 45x5" in r, r)
check("their own message is kept verbatim, not the model's paraphrase",
      rows("SELECT words FROM sessions WHERE id=2")[0]["words"] == "squats 3x5 at 45, felt good")

for bad, why in ((dict(kind="run", date="2030-03-09", words="x"), "future"),
                 (dict(kind="swim", words="x"), "kind"),
                 (dict(kind="run", miles=500, words="x"), "miles"),
                 (dict(kind="run", words=""), "words")):
    r = run(ADMIN, **{"action": "log", **bad})
    check(f"refused: {why}", r.startswith("Not saved"), r)

check("a lap's distance from the plan's wording", TR.lap_miles(ME) == 1.2, TR.lap_miles(ME))
r = run(ADMIN, action="log", kind="ruck", load_lb=20, laps=2, time="58:00", words="2 laps with 20")
check("laps with no miles get the plan's lap distance, said so", "2.4 mi" in r and "/mi" in r
      and "1.2-mile lap" in r, r)
r = run(PARTNER, action="log", kind="ruck", load_lb=20, laps=2, time="58:00", words="2 laps")
check("no plan: laps stay laps", " mi" not in r, r)
r = run(ADMIN, action="log", kind="run", laps=4, time="20:00", words="4 laps at the track")
check("a run's laps don't take the ruck lap distance", " mi" not in r and "4 laps" in r, r)
check("no lap figure without a plan", TR.lap_miles(chip_config.name_by_phone(PARTNER).lower()) is None)

print("as planned")
r = run(ADMIN, now=datetime(2030, 3, 5, 7, 0), action="as_planned")
check("as written: filled from the plan", "Logged W" in r and "Run 20 min easy" in r and "(done)" in r, r)
r = run(ADMIN, now=datetime(2030, 3, 10, 9, 0), action="as_planned", changes="walked the last half mile")
check("with changes: partial, the change kept", "(partial)" in r and "walked the last half mile" in r, r)
r = run(ADMIN, now=datetime(2030, 3, 4, 9, 0), action="as_planned")
check("a rest day can't be logged as planned", r.startswith("Not saved") and "rest day" in r, r)
r = run(ADMIN, now=datetime(2030, 4, 2, 9, 0), action="as_planned")
check("outside the plan can't be logged as planned", r.startswith("Not saved"), r)
r = run(PARTNER, action="as_planned")
check("someone with no plan can't log as planned", r.startswith("Not saved"), r)
r = run(ADMIN, now=datetime(2030, 3, 13, 18, 0), action="as_planned")
check("a lifting day as written asks for its sets, with the week's numbers", r.startswith("Not saved")
      and "Goblet squat 45" in r and "sets" in r, r)
legs = run(ADMIN, now=datetime(2030, 3, 13, 18, 0), action="as_planned",
           sets=[{"exercise": "goblet squat", "sets": 3, "reps": 5, "weight_lb": 45}])
lid = int(legs.split("W")[1].split()[0])
check("with its sets it is saved", "(3 sets)" in legs and "goblet squat 45x5" in legs, legs)
r = run(ADMIN, now=datetime(2030, 3, 15, 18, 0), action="as_planned", time="29:30")
check("a ruck as written takes the cell's load, laps and miles", "20 lb" in r and "1 lap" in r
      and "1.2 mi" in r and "29:30" in r and "/mi" in r, r)
r = run(ADMIN, now=datetime(2030, 3, 17, 18, 0), action="as_planned", changes="cut it to 2 miles", miles=2)
check("with changes, only the numbers they gave", "2 mi" in r and "(partial)" in r, r)
check("an as-planned legs day keeps the week's lift numbers on the row",
      "Goblet squat 45" in (rows("SELECT planned FROM sessions WHERE id=?", lid)[0]["planned"] or ""))

print("change and void")
r = run(ADMIN, action="log", kind="ruck", load_lb=20, laps=1, time="30:00", words="ruck 1 lap 30:00")
rid = int(r.split("W")[1].split(":")[0])
r = run(ADMIN, action="change", id=f"W{rid}", laps=2, time="1:00:00")
nrow = rows("SELECT * FROM sessions WHERE replaces=?", rid)[0]
check("a lap change recomputes miles the plan's lap gave", nrow["miles"] == 2.4
      and (nrow["note"] or "").count("1.2-mile lap") == 1, nrow)
r = run(ADMIN, action="change", id=f"W{nrow['id']}", miles=3.2)
nrow2 = rows("SELECT * FROM sessions WHERE replaces=?", nrow["id"])[0]
check("miles they give replace the derived figure and its note", nrow2["miles"] == 3.2
      and "lap" not in (nrow2["note"] or ""), nrow2)
for x in (rid, nrow["id"], nrow2["id"]):
    TR.connect().execute("UPDATE sessions SET status='void' WHERE id=?", (x,)).connection.commit()
r = run(ADMIN, action="change", id="W1", time="27:10")
check("a change adds a new row", "W1 is replaced by W" in r and "27:10" in r, r)
new_id = int(r.split("replaced by W")[1].split()[0].rstrip(":"))
old, new = rows("SELECT * FROM sessions WHERE id=1")[0], rows("SELECT * FROM sessions WHERE id=?", new_id)[0]
check("the old row is kept and points forward", old["replaced_by"] == new_id and old["seconds"] == 1660, old)
check("the new row points back and keeps the rest", new["replaces"] == 1 and new["load_lb"] == 20
      and new["seconds"] == 1630, new)
r = run(ADMIN, action="change", id="W1", time="26:00")
check("a replaced row can't be changed again", r.startswith("Not saved") and f"W{new_id}" in r, r)
r = run(ADMIN, action="change", id="W2", void=True)
check("a void is a status", "Voided W2" in r, r)
check("the voided row is still there", rows("SELECT status FROM sessions WHERE id=2")[0]["status"] == "void")
r = run(ADMIN, action="log", kind="lift", date="2030-03-07",
        sets=[{"exercise": "push-ups", "sets": 2, "reps": 20}], words="push-ups 2x20")
sid = int(r.split("W")[1].split(":")[0])
r = run(ADMIN, action="change", id=f"W{sid}", note="after a long day")
nid = int(r.split("replaced by W")[1].split()[0].rstrip(":"))
check("sets of a replaced row are copied to the new one",
      len(rows("SELECT * FROM sets WHERE session=?", nid)) == 2
      and len(rows("SELECT * FROM sets WHERE session=?", sid)) == 2, r)

print("own rows only")
r = run(PARTNER, action="change", id=f"W{new_id}", void=True)
check("someone else's entry can't be changed", r.startswith("Not saved") and "no W" in r, r)
for who in (PARTNER, CHILD):
    r = run(who, action="log", kind="run", miles=2, time="20:00", words="ran 2 miles in 20")
    check(f"{chip_config.name_by_phone(who)} can log their own", r.startswith("Logged W"), r)
mine = TR.list_text(TR.connect(), ME, {})
check("a list shows only their own", "ran 2 miles" not in mine and "2 mi" not in mine.split("W1")[0], mine)
check("a list leaves out replaced and void rows", f"W{new_id}:" in mine and "W1:" not in mine
      and "W2:" not in mine, mine)
check("a stranger can't use it", run("+10000000000", action="list").startswith("The training log is for"))

print("gate")
TR.WRITES_OK = lambda: False
r = run(ADMIN, action="log", kind="run", words="x")
check("a write in a tainted turn is refused", r == TR.REFUSED, r)
check("a read still works", not run(ADMIN, action="list").startswith("Not saved"))
TR.WRITES_OK = lambda: True

print("best, week, plan")
run(ADMIN, now=NOW, action="log", kind="lift", date="2030-03-08",
    sets=[{"exercise": "goblet squat", "reps": 8, "weight_lb": 50}], words="goblet 50x8")
r = run(ADMIN, action="best", exercise="goblet")
check("best set by weight, void rows left out", r.startswith("Best goblet squat sets: 50 lb x 8")
      and "2030-03-06" not in r, r)
r = run(ADMIN, action="best", exercise="deadlift")
check("no logged sets says so", r.startswith("No sets of deadlift"), r)
r = run(ADMIN, action="best", exercise="goblet squat")
r2 = TR.best(TR.connect(), chip_config.name_by_phone(CHILD).lower(), {"exercise": "goblet squat"})
check("the plan sheet's earlier best is offered when nothing is logged",
      "50 x 10, Jan 2029" in TR._sheet_best(ME, "goblet") and "plan sheet" not in r2, r2)
r = run(ADMIN, action="best", kind="ruck")
check("fastest ruck by pace", r.startswith("Fastest rucks by pace") and "27:10" in r, r)
r = run(ADMIN, now=datetime(2030, 3, 14, 12, 0), action="week")
check("week 2 day by day", r.startswith("Week 2, Base") and "Sun 10 Mar" not in r and "Wed 13 Mar" in r, r)
check("a planned day before today with nothing logged is missed", "Tue 12 Mar: Run 22 min easy -> missed" in r, r)
check("a logged day shows done", "Wed 13 Mar: Legs -> done" in r, r)
check("a rest day is rest", "Mon 11 Mar: rest -> rest" in r, r)
r = run(ADMIN, now=datetime(2030, 3, 19, 20, 0), action="log", kind="run", status="skipped", words="skipped, sick")
r = run(ADMIN, now=datetime(2030, 3, 20, 12, 0), action="week")
check("a skipped day shows skipped, not done", "Tue 19 Mar: Run 15 min easy -> skipped" in r, r)
r = run(ADMIN, action="week", date="2030-03-10")
check("a partial day shows partial", "Sun 10 Mar: Long run: 2 miles -> partial" in r, r)
r = run(ADMIN, action="plan", date="2030-03-22")
check("plan for a later date (the full line)", "TEST: 20 lb" in r and "Under 28:00" in r, r)
r = run(ADMIN, action="week", date="2030-03-20")
check("a later week shows to do, not missed", r.startswith("Week 3, Build") and "missed" not in r
      and "-> to do" in r, r)

r = run(ADMIN, now=datetime(2030, 3, 23, 9, 0), action="goals")
check("goals: the sheet's goal, then the dated test", r.startswith("- Ruck, 20 lb, 1 lap: target 28:00")
      and "Fri 22 Mar: Ruck, 20 lb, 1 lap (aim: Under 28:00) -> nothing logged" in r, r)
check("train: goals", TR.command("goals", ADMIN, now=NOW).startswith("- Ruck"), TR.command("goals", ADMIN, now=NOW))

print("context line and train:")
line = TR.context_line(ADMIN, now=NOW)
check("today's plan and what's logged, short", line.startswith("TRAINING TODAY: Fri 08 Mar")
      and "Logged today: W" in line and len(line.split()) <= 45, line)
check("no plan today = no line", TR.context_line(ADMIN, now=datetime(2030, 5, 1, 9, 0)) == "")
check("no line for someone with no plan", TR.context_line(CHILD, now=NOW) == "")
r = TR.command("today", ADMIN, now=NOW)
check("train: today", "20 lb, 1 lap" in r and "Logged: W" in r, r)
r = TR.command("void W9999", ADMIN, now=NOW)
check("train: void someone else's or missing", r.startswith("Not saved"), r)
r = TR.command("frobnicate", ADMIN, now=NOW)
check("train: help on anything else", r == TR.HELP, r)
r = TR.command("best goblet", ADMIN, now=NOW)
check("train: best", r.startswith("Best goblet"), r)

print("export (sent as a file)")
sent = []


async def fake_send(session, path, caption, recipient):
    sent.append((path, caption, recipient))
    return True

TR.SEND_FILE = fake_send
r = asyncio.run(TR.chip_tool("training_log", {"action": "export"}, sender=ADMIN, tier="admin", session=None))
check("export goes as a file to the person", sent and sent[0][2] == ADMIN and r.startswith("Sent the training"),
      (r, sent))
xl = openpyxl.load_workbook(sent[0][0], read_only=True)
srows = list(xl["Sessions"].iter_rows(values_only=True))
check("the export holds every row of theirs, void and replaced included",
      len(srows) - 1 == len(rows("SELECT id FROM sessions WHERE person=?", ME)), len(srows))
check("and nobody else's", all(r_[0] in {x["id"] for x in rows("SELECT id FROM sessions WHERE person=?", ME)}
                               for r_ in srows[1:]))

print("loader + record")
from skills import skill_loader  # noqa: E402
from skills import tool_calling  # noqa: E402
skill_loader.load(set(t["name"] for t in tool_calling.TOOL_DEFS))
check("the loader finds training_log for everyone", "training_log" in skill_loader.HANDLERS
      and "training_log" in skill_loader.ANY_USER, skill_loader.ERRORS)
tok = send_gate.begin(ADMIN, 2, False, "what did I do this week", "signal")
try:
    tool_calling.record_action("training_log", "W1: ...", {"action": "list"})
    tool_calling.record_action("training_log", "Logged W9: ...", {"action": "log"})
    acts = list(send_gate.raw().actions)
finally:
    send_gate._turn.reset(tok)
check("a log is recorded on the turn, a list is not", acts == ["training_log: Logged W9: ..."], acts)
check("remember_fact sends workout numbers here",
      "training_log, never here" in str(tool_calling.TOOLS if hasattr(tool_calling, "TOOLS") else
                                         open(os.path.join(ROOT, "skills", "tool_calling.py")).read()))

if FAILS:
    print(f"\n{len(FAILS)} FAILED:")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("\nall passed")
