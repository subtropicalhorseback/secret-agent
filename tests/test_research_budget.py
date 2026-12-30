"""Research workers (20 Dec 2026): no relaunch on a nudge, a draft on a hard stop,
stages skipped when time is short.

A short nudge each time launched another research worker on the
same ask (4 ran), two timed out with "(no report was recorded)", and every
Opus call hit its 16,000-token cap. Standalone, no pytest; no model, network
or real ledger. Tasks below are invented. Exits non-zero on failure.
"""
import asyncio
import os
import sys
import tempfile

T = tempfile.mkdtemp(prefix="research_budget_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WORK_DB": "work.db", "CHIP_WEBLOG_DIR": "web",
             "CHIP_WEB_DB": "web.db", "CHIP_BUFFER_DIR": "buf"}.items():
    os.environ[k] = os.path.join(T, v)
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from skills import send_gate, workers, research  # noqa: E402
from skills.registry import SKILL_REGISTRY  # noqa: E402

FAILS = []
OWNER, OTHER = "+15555550111", "+15555550112"


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


A = ("Well-reviewed Vermont teas (green, smoked and jasmine) from Vermont "
     "blenders: Aviation Coast, Ridge Pine, Cascade Juniper; standout tins and prices")
B = ("Find 6 to 8 well-reviewed Vermont teas, keep it tight: Aviation Coast, Ridge Pine, Cascade "
     "Juniper; the one or two best-regarded tins from each")
C = ("Highly rated Vermont teas (green, smoked) worth buying on value for a drinker "
     "who likes floral tea; Aviation Coast, Ridge Pine, Cascade Juniper")
D = "Identify an old shop sign from its lettering and serial number"


async def main():
    print("duplicate check")
    check("same ask, reworded, overlaps", workers.overlap(A, C) >= workers.DUPLICATE_OVERLAP
          and workers.overlap(B, C) >= workers.DUPLICATE_OVERLAP,
          (workers.overlap(A, C), workers.overlap(B, C)))
    check("a different topic does not", workers.overlap(A, D) < workers.DUPLICATE_OVERLAP,
          workers.overlap(A, D))

    gate = asyncio.Event()

    async def slow_research(session, owner, task, ctx, hist):
        workers.current_out()["report"] = "DRAFT: three teas checked so far"
        await gate.wait()
        return "FULL REPORT", False

    SKILL_REGISTRY["research"] = slow_research
    tok = send_gate.begin(OWNER, "1", text="research vermont teas", origin="signal")
    try:
        wid = workers.launch(None, "research", A)
    finally:
        send_gate.end(tok)
    await asyncio.sleep(0.05)
    dup = workers.similar_running(OWNER, "research", C)
    check("a nudge's relaunch finds the running worker", dup is not None and dup[0] == wid, dup)
    check("…not for a different topic", workers.similar_running(OWNER, "research", D) is None)
    check("…not for someone else", workers.similar_running(OTHER, "research", C) is None)
    line = workers.running_line(OWNER)
    check("his running work is one context line", wid in line and "research" in line
          and "stuck" in line, line)
    check("…and nobody else's", workers.running_line(OTHER) == "")

    print("a hard stop returns the draft")
    rows = await workers.join([wid], deadline_s=0.2)
    r = rows[0]
    check("timeout status, with the draft instead of nothing",
          r["status"] == "timeout" and "DRAFT: three teas" in (r["result"] or "")
          and "no report was recorded" not in (r["result"] or ""), r)
    gate.set()

    print("stages are skipped when time is short; nothing is cut off")
    calls = []

    async def fake_gemini(session, prompt, model="x", timeout=60):
        calls.append("gemini")
        return '["q1", "q2"]' if "JSON array" in prompt else "rewritten query"

    async def fake_claude(prompt, system=None, model=None):
        calls.append("claude")
        return "Assessment text.\nGAPS: one, two"

    async def fake_search(q, max_results=5):
        return [{"title": "t", "href": "", "body": "b"}]

    async def fake_adjudicate(prompt, system=None, max_tokens=None):
        calls.append("final")
        return "Final report."

    async def no_working():
        return None

    import coordinator  # noqa: F401  (handle_research imports from it)
    coordinator.working = no_working
    research.gemini, research.claude, research.search = fake_gemini, fake_claude, fake_search
    research._save_to_disk = lambda sender, content, query: content
    research._llm.adjudicate = fake_adjudicate

    async def run_with_left(left_s):
        calls.clear()
        out = {}
        workers._CURRENT.set({"out": out, "deadline": left_s, "started": __import__("time").time()})
        try:
            text, _ = await research.handle_research(None, OWNER, "vermont teas", "", [])
        finally:
            workers._CURRENT.set(None)
        return text, out

    text, out = await run_with_left(10_000)
    check("plenty of time: every stage runs", calls.count("claude") == 3 and calls.count("final") == 1
          and "Short of time" not in text, (calls, text[:200]))
    text, out = await run_with_left(400)
    check("short of time: gap round and crosscheck skipped, the final still written",
          calls.count("claude") == 1 and calls.count("final") == 1 and "Short of time" in text
          and "gap-filling round" in text and "crosscheck" in text, (calls, text[:300]))
    check("…and the round-1 draft was left on the worker as it went",
          "PARTIAL RESEARCH" in out.get("report", ""), out)
    text, out = await run_with_left(100)
    check("almost no time: the best draft is the report, no final call",
          calls.count("final") == 0 and "final synthesis" in text and "Assessment text." in text,
          (calls, text[:300]))
    check("research asks for room to think and answer (48k, not 16k)",
          research.RESEARCH_MAX_TOKENS >= 48000)


asyncio.run(main())
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
