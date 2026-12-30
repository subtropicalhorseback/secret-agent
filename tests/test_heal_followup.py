"""A finished heal notifies the admin AND starts the next turn (22 Nov 2026).

Standalone, no pytest. Real coordinator worker loop; Signal transport captured,
the model stubbed, outbox/work log/buffers in temp dirs. Exits non-zero on failure.
"""
import asyncio
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="heal_followup_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox"}.items():
    os.environ[k] = os.path.join(T, v)
os.environ["CHIP_WEB_DB"] = os.path.join(T, "web.db"); os.environ["CHIP_WORK_DB"] = os.path.join(T, "work.db")

import coordinator as c  # noqa: E402
import chip_config  # noqa: E402
from skills import outbox, tool_calling  # noqa: E402
import skills.history as hist  # noqa: E402

ADMIN = chip_config.ADMIN_PHONE
NAME = chip_config.USERS_FULL[ADMIN]["name"]
OUT, FAILS = [], []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


async def raw(session, text, target):
    OUT.append(text); return True


async def nothing(*a, **k):
    return None

c._send_signal_raw = raw
c.send_reaction = nothing
c.send_typing = nothing
c.maybe_extract_facts = nothing
c.taxonomy.enqueue_work = lambda *a, **k: None
HIST = []
hist.log_turn = lambda *a, **k: HIST.append(a)
hist.maybe_summarize = lambda *a, **k: False
SEEN = {}
SCRIPT = {"reply": ""}


async def fake_dispatch(session, sender, payload, history, length, ctx=""):
    SEEN["prompt"] = payload
    SEEN["tools"] = [t["name"] for t in tool_calling.tools_for("admin")]
    SEEN["stage"] = await tool_calling.execute_tool(
        "stage_fix", {"description": "another fix", "track": "repair", "files": ["x"],
                      "acceptance": "y"}, sender=sender, name="admin", active_voices={},
        retrieve_rag_fn=None, tier="admin")
    return SCRIPT["reply"], "[Opus]"

c.semantic_dispatch = fake_dispatch


def heal_event(status, followup="call gdrive_begin_auth and send the sign-in link"):
    outbox.beat()
    outbox.notify("heal_result", f"FIX-0099 done: sign-in fixed. Status: {status}. Commit: abc123.",
                  urgent=True, source="self_heal", fix_id="FIX-0099", status=status,
                  owner=NAME, followup=followup)


async def run_queue():
    w = asyncio.create_task(c.worker(None))
    await asyncio.sleep(0.05)
    await c.message_queue.join()
    w.cancel()


async def main():
    print("a heal that worked")
    OUT.clear(); SEEN.clear()
    heal_event("built, not verified")
    outbox.notify("vpn_up", "VPN all-clear.", urgent=True)
    await c.drain_outbox(None)
    check("one notice carries the heal result (and any other urgent event)",
          len(OUT) == 1 and "FIX-0099 done" in OUT[0] and "VPN all-clear" in OUT[0], OUT)
    check("and a follow-up turn is queued", c.message_queue.qsize() == 1, c.message_queue.qsize())
    check("the alert Chip sent is in the admin's history, so a later \"still true?\" has context",
          any(a[1] == "assistant" and "VPN all-clear" in a[2] for a in HIST), HIST[-2:])
    SCRIPT["reply"] = "Here's your Google sign-in link: https://accounts.example/consent"
    await run_queue()
    check("the turn knows the recorded next step and not to repeat the result",
          "gdrive_begin_auth" in SEEN.get("prompt", "") and "ALREADY" in SEEN.get("prompt", ""),
          SEEN.get("prompt", "")[:300])
    check("the turn cannot see stage_fix", "stage_fix" not in SEEN.get("tools", []), SEEN.get("tools"))
    check("…or call it", "not available" in SEEN.get("stage", ""), SEEN.get("stage"))
    check("its outcome reaches the admin as one more message (two in total)",
          len(OUT) == 2 and "sign-in link" in OUT[1], OUT)

    print("nothing waiting")
    OUT.clear(); SEEN.clear()
    heal_event("done", followup="")
    await c.drain_outbox(None)
    SCRIPT["reply"] = "NO_FOLLOWUP"
    await run_queue()
    check("with nothing recorded, the turn is told to check the conversation",
          "No next step was recorded" in SEEN.get("prompt", ""), SEEN.get("prompt", "")[:300])
    check("a silent follow-up sends nothing beyond the notice", len(OUT) == 1, OUT)

    print("a heal that failed")
    OUT.clear(); SEEN.clear()
    heal_event("failed")
    await c.drain_outbox(None)
    check("a failed heal is still a notice", len(OUT) == 1 and "failed" in OUT[0], OUT)
    check("but starts no turn", c.message_queue.qsize() == 0, c.message_queue.qsize())

    print("normal turns are unaffected")
    names = [t["name"] for t in tool_calling.tools_for("admin")]
    check("stage_fix is available in an ordinary turn", "stage_fix" in names)


asyncio.run(main())
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
