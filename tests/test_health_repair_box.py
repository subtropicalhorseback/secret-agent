"""system_health says whether repairs can run (30 Dec 2026, FIX-0031).

The report gains one line starting "Repair box:" with the detail text of
skills/heal_box.self_test(). A failing self-test still gives the line (and says
repairs can't run); a self-test that RAISES leaves the line out and the rest of
the report stands.

Standalone, no pytest, no network: heal_box.self_test and the browse block are
stubbed (no bubblewrap, no systemd); every store points at a temp dir.
Exits non-zero on failure.
"""
import asyncio
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="health_repair_box_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_CONTEXT_DB": "context.db"}.items():
    os.environ[k] = os.path.join(T, v)

from skills import tool_calling as tc  # noqa: E402
from skills import heal_box, browse_obs  # noqa: E402

FAILS = []


def check(label, cond):
    print(("  ok   " if cond else "  FAIL ") + label)
    if not cond:
        FAILS.append(label)


def health():
    return asyncio.run(tc._execute_tool_inner(
        "system_health", {}, sender="+15550000000", name="Tester", active_voices={},
        retrieve_rag_fn=None, tier="admin"))


def main():
    saved = (heal_box.self_test, browse_obs.health_block)
    browse_obs.health_block = lambda: "browse_session: idle"
    try:
        print("box starts")
        heal_box.self_test = lambda: (True, "starts, with its own network and processes")
        out = health()
        lines = out.splitlines()
        check("one Repair box line", sum(l.startswith("Repair box:") for l in lines) == 1)
        check("the line carries the detail text",
              "Repair box: starts, with its own network and processes" in lines)
        check("vitals still there", out.startswith("Temp:") and "RAM:" in out and "Disk:" in out)
        check("browse block still there", "browse_session: idle" in out)

        print("box can't start")
        heal_box.self_test = lambda: (False, "missing: socat")
        out = health()
        line = [l for l in out.splitlines() if l.startswith("Repair box:")]
        check("failure still gives the line", len(line) == 1)
        check("the line has the detail and says repairs can't run",
              bool(line) and "missing: socat" in line[0] and "can't run" in line[0])

        print("self-test raises")

        def boom():
            raise RuntimeError("no bwrap here")
        heal_box.self_test = boom
        out = health()
        check("no Repair box line", "Repair box" not in out)
        check("rest of the report kept",
              out.startswith("Temp:") and "Disk:" in out and "browse_session: idle" in out)
        check("no error text leaks", "no bwrap here" not in out and "RuntimeError" not in out)

        print("tool description")
        desc = next(t["description"] for t in tc.TOOL_DEFS if t["name"] == "system_health")
        check("description names the line", "Repair box:" in desc)
    finally:
        heal_box.self_test, browse_obs.health_block = saved

    if FAILS:
        print(f"\n{len(FAILS)} FAILED")
        sys.exit(1)
    print("\nall passed")


if __name__ == "__main__":
    main()
