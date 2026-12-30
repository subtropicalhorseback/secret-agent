"""Plain-language heal decisions (24 Nov 2026): "fix 12 approved", "approve 12".

Standalone, no pytest. Real coordinator worker loop; approve/reject are stubs
that record the call (no fix database, no healer is ever launched); Signal is
captured; work log, buffers and outbox are temp dirs. Exits non-zero on failure.
"""
import asyncio
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="heal_decisions_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_GOOGLE_DB": "google.db"}.items():
    os.environ[k] = os.path.join(T, v)

import coordinator as c  # noqa: E402
import chip_config  # noqa: E402
from skills import self_heal  # noqa: E402
import skills.history as hist  # noqa: E402

ADMIN = chip_config.ADMIN_PHONE
CHILD = next(p for p, u in chip_config.USERS_FULL.items() if u.get("tier") != "admin")
OUT, CALLS, FAILS, SEEN = [], [], [], {}


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:300]}")


async def raw(session, text, target):
    OUT.append(text); return True


async def nothing(*a, **k):
    return None

c._send_signal_raw = raw
c.send_reaction = nothing
c.send_typing = nothing
c.maybe_extract_facts = nothing
c.taxonomy.enqueue_work = lambda *a, **k: None
hist.log_turn = lambda *a, **k: None
hist.maybe_summarize = lambda *a, **k: False
self_heal.approve = lambda fid=None, override=False: CALLS.append(("approve", fid, override)) or f"{fid} approved."
self_heal.reject = lambda fid=None: CALLS.append(("reject", fid)) or f"{fid} rejected."


async def fake_dispatch(session, sender, payload, history, length, ctx=""):
    SEEN["dispatched"] = payload
    return "Chat reply.", "[Opus]"

c.semantic_dispatch = fake_dispatch


async def turn(sender, text, **packet):
    OUT.clear(); CALLS.clear(); SEEN.clear()
    w = asyncio.create_task(c.worker(None))
    await c.message_queue.put({"sender": sender, "text": text, "ts": "1", **packet})
    await asyncio.sleep(0.02)
    await c.message_queue.join()
    w.cancel()
    return list(OUT)


async def main():
    print("an admin's own Signal message")
    for text, want in [("fix 12 approved", ("approve", "FIX-0012", False)),
                       ("approve 12", ("approve", "FIX-0012", False)),
                       ("Approved FIX-0012.", ("approve", "FIX-0012", False)),
                       ("approve fix 12 override", ("approve", "FIX-0012", True)),
                       ("fix 13 rejected", ("reject", "FIX-0013"))]:
        msgs = await turn(ADMIN, text, origin="signal")
        check(f"{text!r} → {want[0]} {want[1]}", CALLS == [want] and "dispatched" not in SEEN
              and len(msgs) == 1, (CALLS, msgs))
    msgs = await turn(ADMIN, "fix: 12 approved", origin="signal")
    check("'fix: 12 approved' (after the fix: prefix) approves", CALLS == [("approve", "FIX-0012", False)],
          (CALLS, msgs))
    msgs = await turn(ADMIN, "fix: approved FIX-0012", origin="signal")
    check("'fix: approved FIX-0012' approves instead of staging a new order",
          CALLS == [("approve", "FIX-0012", False)], (CALLS, msgs))

    print("what must NOT approve")
    for text in ("3 approved", "ok 3", "the budget for fix 12 approved by the board",
                 "approve 12 and also check the log", "yes"):
        await turn(ADMIN, text, origin="signal")
        check(f"{text!r} is ordinary chat", CALLS == [] and "dispatched" in SEEN, (CALLS, SEEN))
    await turn(ADMIN, "fix 12 approved", internal=True)
    check("the same words in an internal turn (follow-up, job) decide nothing", CALLS == [], CALLS)
    await turn(ADMIN, "fix 12 approved")
    check("…or in a turn that didn't come from Signal", CALLS == [], CALLS)
    msgs = await turn(CHILD, "fix 12 approved", origin="signal")
    check("a child-tier user's message decides nothing", CALLS == [], (CALLS, msgs))

    print("an approval is never staged as a work order")
    for desc in ("approved fix-0012", "approve 12", "ok fix 12", "approved"):
        try:
            self_heal.stage(desc, staged_by="test")
            res = "staged"
        except ValueError as e:
            res = str(e)
        check(f"stage({desc!r}) refuses", "reads as an approval" in res, res)

    print("'fix: help' and one-word orders stage nothing")
    staged, real_stage = [], self_heal.stage
    self_heal.stage = lambda desc, **k: staged.append(desc) or (None, f"Staged {desc}")
    try:
        for text in ("fix: help", "Fix: help", "fix: ?", "fix: usage"):
            msgs = await turn(ADMIN, text, origin="signal")
            check(f"{text!r} lists the fix commands, stages nothing",
                  not staged and len(msgs) == 1 and "fix: approve" in msgs[0]
                  and "fix 13 rejected" in msgs[0], (staged, msgs))
        msgs = await turn(ADMIN, "fix: tests", origin="signal")
        check("a one-word order is not staged", not staged and len(msgs) == 1
              and "Not staged" in msgs[0], (staged, msgs))
        msgs = await turn(ADMIN, "fix: the brief's futures lines show no changes", origin="signal")
        check("a real order still stages", staged == ["the brief's futures lines show no changes"],
              (staged, msgs))
    finally:
        self_heal.stage = real_stage


asyncio.run(main())
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
