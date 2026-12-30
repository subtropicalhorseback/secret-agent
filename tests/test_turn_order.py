"""One person, one turn at a time; moved reminders say their new time (29 Nov 2026).

Two messages from one person a few seconds apart ran as parallel turns that
couldn't see each other and set two different schedules; and a
reminder pushed from 10:45 to 11:15 still said "It's 10:45 AM". Standalone, no
pytest: the real coordinator worker loop with three workers, Signal captured,
the model stubbed, every store in a temp dir. Exits non-zero on failure.
"""
import asyncio
import os
import sys
import tempfile
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="turn_order_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db"}.items():
    os.environ[k] = os.path.join(T, v)

import coordinator as c  # noqa: E402
import chip_config  # noqa: E402
import skills.history as hist  # noqa: E402
from skills.tool_calling import _retime  # noqa: E402

ADMIN = chip_config.ADMIN_PHONE
OTHER = next((p for p in chip_config.USERS if p != ADMIN), None)
FAILS, EVENTS = [], []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


async def raw(session, text, target):
    return True


async def nothing(*a, **k):
    return None

c._send_signal_raw = raw
c.send_reaction = nothing
c.send_typing = nothing
c.maybe_extract_facts = nothing
c.taxonomy.enqueue_work = lambda *a, **k: None
hist.log_turn = lambda *a, **k: None
hist.maybe_summarize = lambda *a, **k: False


async def slow_dispatch(session, sender, payload, history, length, ctx=""):
    EVENTS.append(("start", sender, payload[:12]))
    await asyncio.sleep(0.3)
    EVENTS.append(("end", sender, payload[:12]))
    return "ok", "[Opus]"

c.semantic_dispatch = slow_dispatch


async def main():
    workers = [asyncio.create_task(c.worker(None)) for _ in range(3)]
    await asyncio.sleep(0.05)
    for text in ("first message", "second message"):
        await c.message_queue.put({"sender": ADMIN, "text": text, "ts": str(len(EVENTS) + 1)})
    if OTHER:
        await c.message_queue.put({"sender": OTHER, "text": "someone else", "ts": "9"})
    await asyncio.wait_for(c.message_queue.join(), timeout=20)
    for w in workers:
        w.cancel()

    mine = [(e, p) for e, s, p in EVENTS if s == ADMIN]
    check("one person's two quick messages run one after the other, in order",
          [e for e, _ in mine] == ["start", "end", "start", "end"]
          and mine[0][1].startswith("first") and mine[2][1].startswith("second"), EVENTS)
    if OTHER:
        starts = [i for i, (e, s, _) in enumerate(EVENTS) if e == "start" and s == OTHER]
        first_end = next(i for i, (e, s, _) in enumerate(EVENTS) if e == "end" and s == ADMIN)
        check("someone else's message is not held up behind them", starts and starts[0] < first_end, EVENTS)

    a, b = datetime(2030, 3, 14, 10, 45), datetime(2030, 3, 14, 11, 15)
    check("a moved reminder's message names its new time",
          _retime("It's 10:45 AM Thursday, time to water the ferns", a, b)
          == "It's 11:15 AM Thursday, time to water the ferns")
    check("…other times in the message are left alone",
          _retime("Check at 10:45am, then pull at 12:30 PM", a, b) == "Check at 11:15am, then pull at 12:30 PM")
    check("…and a new day changes the weekday too",
          _retime("It's 10:45 a.m. Thursday", a, datetime(2030, 3, 15, 9, 5)) == "It's 9:05 a.m. Friday")

asyncio.run(main())
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
