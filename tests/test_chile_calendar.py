"""Course calendar (C1), syllabus loader (C2), and the interim job's
lesson-day gate (spec 7.3, 7.11; amendment A1). Standalone, no pytest, no
network. Course data is defined inline (all invented).
"""
import asyncio
import copy
import json
import os
import sys
import tempfile
from datetime import date, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="chile_cal_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db"}.items():
    os.environ[k] = os.path.join(T, v)

from skills.chile import calendar as cal, syllabus as sy  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:300]}")


COURSE = {"start": "2030-02-04", "end": "2030-06-28",
          "skip": [["2030-03-18", "2030-03-29"], ["2030-05-06", "2030-05-10"]]}

print("C1 calendar")
days = cal.lesson_days(COURSE)
check("90 weekday lessons from 4 Feb to 28 Jun, holidays skipped", len(days) == 90, len(days))
spots = {1: "2030-02-04", 15: "2030-02-22", 16: "2030-02-25", 30: "2030-03-15", 31: "2030-04-01",
         32: "2030-04-02", 45: "2030-04-19", 46: "2030-04-22", 60: "2030-05-17", 61: "2030-05-20",
         75: "2030-06-07", 90: "2030-06-28"}
for n, d in spots.items():
    check(f"lesson {n} is {d}", str(cal.date_for(n, COURSE)) == d, cal.date_for(n, COURSE))
check("no lesson in the first break", all(cal.lesson_for(f"2030-03-{x}", COURSE) is None
                                          for x in (18, 21, 29)))
check("no lesson in the second break", cal.lesson_for("2030-05-08", COURSE) is None)
check("no lesson on a weekend", cal.lesson_for("2030-02-09", COURSE) is None)
check("no lesson before the start", cal.lesson_for("2030-01-31", COURSE) is None)
check("next lesson day after a Friday is Monday",
      cal.next_lesson_day("2030-02-08", COURSE) == (6, date(2030, 2, 11)))

print("C2 syllabus loader")
EX = {"course": {"start": "2030-01-07", "end": "2030-01-11", "skip": [], "drive_from_lesson": 3},
      "phases": [{"n": 1, "title": "Land", "lessons": [1, 3], "strand": "present", "round": 2},
                 {"n": 2, "title": "History", "lessons": [4, 5], "strand": "past", "round": 3}],
      "lessons": [{"n": i, "topic": f"Topic {i}", "anchors": ["a", "b", "c"]} for i in range(1, 6)]}
check("a complete syllabus validates", sy.validate(EX))


def rejects(label, mutate):
    d = copy.deepcopy(EX)
    mutate(d)
    try:
        sy.validate(d)
        check(f"rejects {label}", False, "accepted")
    except sy.SyllabusError as e:
        check(f"rejects {label}", True, e)

rejects("a duplicate lesson", lambda d: d["lessons"].append(dict(d["lessons"][0])))
rejects("a missing lesson", lambda d: d["lessons"].pop(2))
rejects("a lesson outside the calendar", lambda d: d["lessons"].append({"n": 6, "topic": "x",
                                                                         "anchors": ["a", "b", "c"]}))
rejects("phases that don't cover every lesson", lambda d: d["phases"][1].update(lessons=[5, 5]))
rejects("fewer than 3 anchors", lambda d: d["lessons"][0].update(anchors=["a", "b"]))
info = sy.lesson(4, EX)
check("lesson facts come from the file and the calendar",
      info["date"] == date(2030, 1, 10) and info["phase_title"] == "History" and info["strand"] == "past"
      and info["phase_roman"] == "II")
check("Drive starts at drive_from_lesson (A1)", not sy.lesson(2, EX)["drive"] and sy.lesson(3, EX)["drive"])
check("whatever syllabus is installed (real or example) validates", sy.load())

print("the interim job fires only on lesson days, with lesson facts injected")
import coordinator as c  # noqa: E402
from skills import scheduler  # noqa: E402
RUNS = []
JOB = {"id": "job777", "name": "example-lesson", "calendar": "chile", "note": "Write the lesson.",
       "target_phone": "+10000000000", "target_name": "Admin"}
scheduler.due_and_advance = lambda now=None: [dict(JOB)]
scheduler.record_run = lambda jid, ok=True, detail="": RUNS.append((jid, detail))
sy.load = lambda data=None: EX


async def main():
    q = await c.queue_scheduled_jobs(now=datetime(2030, 1, 5, 9, 0))
    check("a weekend: nothing queued, the run is recorded as skipped",
          q == [] and RUNS == [("job777", "not a lesson day")], (q, RUNS))
    q = await c.queue_scheduled_jobs(now=datetime(2030, 1, 7, 9, 0))
    t = q[0]["text"] if q else ""
    check("lesson 1's turn names lesson 1, its date and phase",
          "Lesson 1 · Monday, 7 January 2030 · Phase I: Land" in t and "Topic: Topic 1" in t, t[-400:])
    check("…and says Signal only, no Drive, before drive_from_lesson", "do NOT upload" in t)
    q = await c.queue_scheduled_jobs(now=datetime(2030, 1, 9, 9, 0))
    check("lesson 3 (Drive starts) has no Signal-only line", q and "do NOT upload" not in q[0]["text"])
    check("the packet says it is a calendar job", q and q[0].get("job_calendar") == "chile")
    deny = c.denied_tools_for(q[0])
    check("a calendar job's turn gets no web tools (never tainted, so its upload needs no yes)",
          {"web_search", "read_webpage", "run_research", "browse_task"} <= deny and "stage_fix" not in deny, deny)
    check("an ordinary turn denies nothing", c.denied_tools_for({"text": "hi"}) == frozenset())
    check("a heal follow-up still can't stage a fix", "stage_fix" in c.denied_tools_for({"heal_followup": "FIX-1"}))
    while not c.message_queue.empty():
        c.message_queue.get_nowait(); c.message_queue.task_done()
    EX["course"]["interim_last_lesson"] = 2
    q = await c.queue_scheduled_jobs(now=datetime(2030, 1, 9, 9, 0))
    check("after the last interim lesson, the interim job stands down (the pipeline has it)",
          q == [] and "pipeline's" in RUNS[-1][1], (q, RUNS[-1]))
    EX["course"].pop("interim_last_lesson")
    print("dated job windows")
    j = {"active_from": "2030-07-06", "active_until": "2030-07-18"}
    check("a job is off before its window, on inside it, off after it",
          not scheduler.in_window(j, date(2030, 7, 5)) and scheduler.in_window(j, date(2030, 7, 6))
          and scheduler.in_window(j, date(2030, 7, 18)) and not scheduler.in_window(j, date(2030, 7, 19)))
    check("no window means always", scheduler.in_window({}, date(2030, 1, 1)))
    keep = scheduler.REGISTRY_FILE, scheduler.OVERRIDES_FILE, scheduler.STATE_FILE
    d = tempfile.mkdtemp(prefix="windows_")
    scheduler.REGISTRY_FILE, scheduler.OVERRIDES_FILE, scheduler.STATE_FILE = (
        os.path.join(d, n) for n in ("jobs.yaml", "job_overrides.json", "job_state.json"))
    with open(scheduler.REGISTRY_FILE, "w") as fh:
        fh.write('- {name: dated, schedule: "0 9 * * *", command: "true", windowed: true}\n'
                 '- {name: plain, schedule: "0 9 * * *", command: "true"}\n')

    def on():
        return {j["name"]: j["enabled"] for j in scheduler.load_registry()}
    check("a windowed job with no dates stays off, and the nightly report says why",
          on() == {"dated": False, "plain": True}
          and [p for p in scheduler.registry_problems() if p.startswith("dated: off, because its dates")],
          (on(), scheduler.registry_problems()))
    for w, want in (({"active_from": "2000-01-01"}, True), ({"active_from": "2999-01-01"}, False),
                    ({"active_until": "2000-01-01"}, False), ({"active_until": "2999-01-01"}, True)):
        with open(scheduler.OVERRIDES_FILE, "w") as fh:
            json.dump({"dated": w}, fh)
        check(f"its dates come from the overrides file: {w}", on()["dated"] is want, on())
    scheduler.reschedule_registry_job("dated", "0 10 * * *")
    check("moving its time keeps its dates", json.load(open(scheduler.OVERRIDES_FILE))["dated"]
          == {"active_until": "2999-01-01", "schedule": "0 10 * * *"})
    try:
        scheduler._set_override("dated", "active_until", "2000-01-01"); refused = False
    except ValueError:
        refused = True
    check("a tool can't change the dates", refused)
    scheduler.REGISTRY_FILE, scheduler.OVERRIDES_FILE, scheduler.STATE_FILE = keep
    while not c.message_queue.empty():
        c.message_queue.get_nowait(); c.message_queue.task_done()

asyncio.run(main())
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
