"""A scheduled job that has nothing to say is a success, not a model failure.

Until 23 Nov 2026 an empty assistant turn was always read as "the model
returned nothing", so a job whose note tells it to stay quiet on a quiet run
sent the EMPTY_REPLY fallback to the user every time it fired. This checks the
two halves of the repair: the one place that decides what no text means
(coordinator._final_or_fallback) and the worker branch that records the run and
sends nothing.

Runs two ways on purpose. Directly (`venv/bin/python3 tests/test_coordinator_silence.py`)
it is a standalone test that exits non-zero on failure, like every other test
here. Under pytest it is collected by the system interpreter, which has none of
the coordinator's dependencies — so the real assertions live in a child process
run with the venv interpreter, and the test functions assert on its exit code.

Nothing here touches real state: Signal is captured, the models are stubbed,
and the work log, chat buffer and scheduled-jobs file are temp paths.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
VENV = os.path.join(ROOT, "venv", "bin", "python3")

# Runs under the venv interpreter. Prints one PASS/FAIL line per check and
# exits non-zero if any failed.
INNER = r'''
import asyncio, json, os, sys, tempfile
sys.path.insert(0, os.environ["CHIP_ROOT"])

import coordinator as c
import chip_config
from skills import scheduler, send_gate
import skills.history as hist

FAILS = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name)
    if not cond:
        FAILS.append("%s: %s" % (name, detail))


# ── keep every record out of real state ──────────────────────────────────────
TMP = tempfile.mkdtemp(prefix="silence_test_")
scheduler.JOBS_FILE = os.path.join(TMP, "scheduled_jobs.json")
scheduler._LOCK_FILE = scheduler.JOBS_FILE + ".lock"
JOB_ID = "job901"
json.dump([{"id": JOB_ID, "name": "test-sweep", "cron": "*/30 9-19 * * *",
            "target_phone": chip_config.ADMIN_PHONE, "target_name": "tester",
            "note": "nothing unread: produce no output at all",
            "enabled": True, "created_at": "2026-11-23T09:00:00",
            "created_by": "test", "cursor": "2026-11-23T09:00:00",
            "last_fired": None}],
          open(scheduler.JOBS_FILE, "w"))

OUT, REACT = [], []


async def raw(session, text, target):
    OUT.append(text)
    return True


async def reaction(recipient, ts, emoji, remove=False):
    REACT.append(emoji)
    return True


async def nothing(*a, **k):
    return None


c._send_signal_raw = raw
c.send_reaction = reaction
c.send_typing = nothing
c.maybe_extract_facts = nothing
c.taxonomy.enqueue_work = lambda *a, **k: None
c.load_history = lambda *a, **k: []
hist.log_turn = lambda user, role, content: None
hist.maybe_summarize = lambda *a, **k: False

ADMIN = chip_config.ADMIN_PHONE
JOB_TEXT = "[Scheduled job - a recurring task you were set up to run.]"


# ── 1. the decision itself, inside a real send-gate turn ─────────────────────
def decide(text, **turn):
    tok = send_gate.begin(ADMIN, "1", **turn) if turn else None
    try:
        return c._final_or_fallback(text)
    finally:
        if tok is not None:
            send_gate.end(tok)


job = {"internal": True, "origin": "scheduled_job", "job": (JOB_ID, "test-sweep")}
user = {"internal": False, "origin": None}

check("no text on a scheduled job means silence", decide("", **job) == "")
check("whitespace-only on a scheduled job means silence",
      decide("   \n ", **job) == "")
check("no text on a user turn still means failure",
      decide("", **user) == c.EMPTY_REPLY)
check("no text outside any turn still means failure",
      decide("") == c.EMPTY_REPLY)
check("a user turn's whitespace-only answer is passed through unchanged",
      decide("   \n ", **user) == "   \n ")
check("real text is untouched on a scheduled job", decide("hi", **job) == "hi")
check("real text is untouched on a user turn", decide("hi", **user) == "hi")

src = open(os.path.join(os.environ["CHIP_ROOT"], "coordinator.py")).read()
check("every model path routes its final text through the one decision",
      "final_text or EMPTY_REPLY" not in src
      # 25 Dec 2026: both loops join every round's text first (_reply_text), then the one decision
      and src.count("_final_or_fallback(_reply_text(round_texts, final_text)), tag") == 2
      and "_final_or_fallback(final_text), tag" not in src)


# ── 2. the worker: the same decision, end to end ─────────────────────────────
ANSWER = {"text": ""}


async def fake_dispatch(session, sender, query, history, length, ctx=""):
    """Stands in for the network only. What it returns is what the real
    ask_cloud would return for a model that produced no text."""
    return c._final_or_fallback(ANSWER["text"]), "[Opus]"


c.semantic_dispatch = fake_dispatch


async def run(packet, wait=6.0):
    OUT.clear(); REACT.clear()
    w = asyncio.create_task(c.worker(None))
    await c.message_queue.put(packet)
    await c.message_queue.join()
    for _ in range(int(wait / 0.05)):
        if OUT or REACT:
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.2)
    w.cancel()


async def main():
    # a scheduled job with nothing to report
    ANSWER["text"] = ""
    await run({"sender": ADMIN, "text": JOB_TEXT, "ts": "901", "internal": True,
               "origin": "scheduled_job", "job_id": JOB_ID, "job_name": "test-sweep"})
    check("a silent scheduled job sends the user nothing", not OUT, OUT)
    check("the fallback is not sent",
          not any("usable answer" in o for o in OUT), OUT)
    j = scheduler.find_job(JOB_ID)
    check("the run is recorded as successful", j.get("last_outcome") == "ok", j)
    check("the reason is intentional silence",
          j.get("last_detail") == "intentional silence", j)
    check("the run is timestamped", bool(j.get("last_run")), j)

    # the same job with something to report still reports it
    ANSWER["text"] = "Two unread, both from the registrar."
    await run({"sender": ADMIN, "text": JOB_TEXT, "ts": "902", "internal": True,
               "origin": "scheduled_job", "job_id": JOB_ID, "job_name": "test-sweep"})
    check("a job with something to say still sends it",
          any("registrar" in o for o in OUT), OUT)
    j = scheduler.find_job(JOB_ID)
    check("that run is recorded too", j.get("last_detail") == "reply sent", j)

    # a person's turn is untouched
    ANSWER["text"] = ""
    await run({"sender": ADMIN, "text": "what is the plan for today", "ts": "903"})
    check("an empty answer to a person still gets the fallback",
          any("usable answer" in o for o in OUT), OUT)


asyncio.run(main())
print("FAILURES: %d" % len(FAILS))
for f in FAILS:
    print("  - " + f)
sys.exit(1 if FAILS else 0)
'''


def _run():
    """Run the real assertions under the venv interpreter."""
    py = VENV if os.path.exists(VENV) else sys.executable
    tmp = tempfile.mkdtemp(prefix="silence_outer_")
    env = dict(os.environ)
    env.update({
        "CHIP_ROOT": ROOT,
        "CHIP_WORKLOG_DIR": os.path.join(tmp, "worklog"),
        "CHIP_BUFFER_DIR": os.path.join(tmp, "buffer"),
        "CHIP_WEBLOG_DIR": os.path.join(tmp, "weblog"),
        "CHIP_WEB_DB": os.path.join(tmp, "web.db"),
        "CHIP_WORK_DB": os.path.join(tmp, "work.db"),
        "CHIP_TRACE_LOG": os.path.join(tmp, "trace.log"),
    })
    return subprocess.run([py, "-c", INNER], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=600)


def test_scheduled_job_silence():
    p = _run()
    assert p.returncode == 0, "\n" + p.stdout + p.stderr


if __name__ == "__main__":
    proc = _run()
    print(proc.stdout, end="")
    if proc.stderr.strip():
        print(proc.stderr, end="")
    sys.exit(proc.returncode)
