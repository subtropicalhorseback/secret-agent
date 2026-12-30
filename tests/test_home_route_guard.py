"""The home-route lease has one holder process (home_route.py guard, 20 Nov 2026).

Standalone, no pytest. Nothing touches the real system: the lease file goes to
a temp dir and the sudo/nft calls are stubbed. Exits non-zero on failure.
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import home_route as hr  # noqa: E402

FAILS = []
T = tempfile.mkdtemp(prefix="homeroute_guard_")
hr.LEASE = os.path.join(T, "lease"); hr.ROTATE_PAUSE = os.path.join(T, "pause")
hr.RUN_DIR = T
CALLS, AUDIT = [], []
STATE = {"rule": False}
hr._sudo = lambda args, check=False: CALLS.append(args)
hr.rule_active = lambda: STATE["rule"]
hr.audit = lambda event, **f: AUDIT.append((event, f))


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {detail}")


# another live process (pid 1 is always alive) holds an unexpired lease
from datetime import datetime, timedelta
json.dump({"started": datetime.now().isoformat(), "pid": 1, "user": "live",
           "expires": (datetime.now() + timedelta(seconds=600)).isoformat()}, open(hr.LEASE, "w"))
STATE["rule"] = True
try:
    hr.acquire("test", "a second holder")
    check("a second process cannot take over a live lease", False)
except RuntimeError as e:
    check("a second process cannot take over a live lease", "held by another process" in str(e), e)
r = hr.release("session-end")
check("a second process cannot drop the live holder's route",
      isinstance(r, dict) and r.get("refused") and os.path.exists(hr.LEASE), r)
check("the refusal is audited", AUDIT and AUDIT[-1][0] == "RELEASE-REFUSED", AUDIT[-1:])
CALLS.clear()
hr.release("enforce-holder-died")
check("the reconciler can still force a release", not os.path.exists(hr.LEASE)
      and any("delete" in a for a in CALLS), CALLS)

# own lease: acquire and release normally
STATE["rule"] = False
lease = hr.acquire("test", "own")
STATE["rule"] = True
check("a free route can be taken", lease["pid"] == os.getpid())
r = hr.release("session-end")
check("the holder releases its own lease", not os.path.exists(hr.LEASE) and not isinstance(r, dict), r)

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
