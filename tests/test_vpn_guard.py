"""vpn_guard.py keeps trying OTHER exits while the VPN is down (15 Dec 2026).

One retry isn't enough when the second exit is dead too: the first DOWN rotates; then every 3rd run another exit not tried in this outage, at most 6 per outage;
recovery clears the list. Alerts unchanged. rotate_exit honours CHIP_ROTATE_AVOID.
Standalone, no pytest. Tailscale, curl, Docker, the outbox and the rotation are stubbed;
the run dir and log are temp. Exits non-zero on failure.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="vpn_guard_")

import vpn_guard as vg  # noqa: E402
from skills import rotate_exit  # noqa: E402

vg.RUN_DIR = T
vg.DOWN_FLAG = os.path.join(T, "vpn_down")
vg.OFF_FLAG = os.path.join(T, "mullvad_off")
vg.RETRY_STATE = os.path.join(T, "vpn_retry.json")
vg.LOG = os.path.join(T, "vpn_guard.log")
vg.enforce_home_route = lambda: None
vg.check_dns_relay = lambda *a, **k: "ok"
rotate_exit.rotating_now = lambda: False
WAITS = []
vg._wait = lambda s: WAITS.append(s)

FAILS = []
NET = {"exit": "us-den-wg-101", "working": {"us-was-wg-301"}}
ROTATIONS, TOLD = [], []
POOL = ["us-sjc-wg-001", "us-den-wg-002", "us-nyc-wg-003", "us-was-wg-004", "us-lax-wg-005",
        "us-atl-wg-006", "us-sjc-wg-007", "us-was-wg-301"]


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:300]}")


def fake_heal(avoid=()):
    """Pick the first pool exit not avoided (the real one picks at random)."""
    ROTATIONS.append(sorted(avoid))
    nxt = next((x for x in POOL if x not in avoid), POOL[0])
    NET["exit"] = nxt


vg.try_self_heal = fake_heal
vg.check_tailscale = lambda: ("Running", NET["exit"])
vg.check_mullvad = lambda: (NET["exit"] in NET["working"], "stub")
vg._tell = lambda text, urgent=False, kind="vpn": TOLD.append(kind) or True


def runs(n):
    for _ in range(n):
        vg.main()


print("an outage where the first retry lands on another dead exit")
NET["working"] = {"us-was-wg-301"}
POOL[:] = ["us-sjc-wg-001", "us-den-wg-002", "us-was-wg-301"]
runs(1)
check("the first DOWN rotates once and alerts once, as before",
      len(ROTATIONS) == 1 and TOLD == ["vpn_down"] and NET["exit"] == "us-sjc-wg-001", (ROTATIONS, TOLD))
check("…avoiding the exit that just failed", ROTATIONS[0] == ["us-den-wg-101"], ROTATIONS)
runs(2)
check("runs 2 and 3 of the outage don't rotate", len(ROTATIONS) == 1, ROTATIONS)
runs(1)
check("the 3rd run after it tries another exit, none already tried",
      len(ROTATIONS) == 2 and ROTATIONS[1] == ["us-den-wg-101", "us-sjc-wg-001"]
      and NET["exit"] == "us-den-wg-002", ROTATIONS)
runs(3)
check("three runs later, the next untried one (here the one that works)",
      len(ROTATIONS) == 3 and NET["exit"] == "us-was-wg-301", (ROTATIONS, NET))
runs(1)
check("recovery: the all-clear, and the tried list is cleared",
      TOLD[-1] == "vpn_up" and not os.path.exists(vg.RETRY_STATE) and not os.path.exists(vg.DOWN_FLAG),
      (TOLD, os.path.exists(vg.RETRY_STATE)))

print("a long outage: the cap holds")
ROTATIONS.clear(); TOLD.clear()
NET["working"] = set()
POOL[:] = [f"us-x{i}-wg-00{i}" for i in range(12)]
NET["exit"] = "us-den-wg-101"
runs(1 + 3 * 10)
check("first rotation + at most 6 more per outage", len(ROTATIONS) == 1 + vg.MAX_RETRY_ROTATIONS == 7,
      len(ROTATIONS))
check("…every one to an exit not tried before in this outage",
      len({tuple(r) for r in ROTATIONS}) == len(ROTATIONS)
      and all(len(ROTATIONS[i]) > len(ROTATIONS[i - 1]) for i in range(1, len(ROTATIONS))), ROTATIONS)
check("…and alerts stay first-then-hourly (one so far)", TOLD == ["vpn_down"], TOLD)

print("no retry when Tailscale itself is down (a rotation can't help)")
ROTATIONS.clear(); TOLD.clear()
os.remove(vg.DOWN_FLAG); vg._clear_retry()
vg.check_tailscale = lambda: ("NeedsLogin", None)
runs(7)
check("only the first-time self-heal, nothing every 15 min", len(ROTATIONS) == 1, ROTATIONS)

print("a failed check during a scheduled rotation is not an outage (20 Dec 2026: 29 of 29 DOWNs)")
vg.check_tailscale = lambda: ("Running", NET["exit"])
for f in (vg.DOWN_FLAG,):
    if os.path.exists(f):
        os.remove(f)
vg._clear_retry()
ROTATIONS.clear(); TOLD.clear(); WAITS.clear()
NET["exit"], NET["working"] = "us-den-wg-101", {"us-den-wg-101"}
seq = iter([False, True])                       # the old exit fails mid-switch, then the lock is seen
vg.check_mullvad = lambda: (next(seq, True), "stub")
rotate_exit.rotating_now = lambda: WAITS != []  # rotate_exit took its lock during the wait
runs(1)
check("the rotation seen on the re-check: no DOWN, no second rotation, no alert",
      ROTATIONS == [] and TOLD == [] and not os.path.exists(vg.DOWN_FLAG) and WAITS == [vg.CONFIRM_WAIT_S],
      (ROTATIONS, TOLD, WAITS))
rotate_exit.rotating_now = lambda: False
seq = iter([False, True])
vg.check_mullvad = lambda: (next(seq, True), "stub")
WAITS.clear()
runs(1)
check("a failure that passes 20 s later: no DOWN, no rotation",
      ROTATIONS == [] and TOLD == [] and not os.path.exists(vg.DOWN_FLAG), (ROTATIONS, TOLD))
NET["working"] = set()
vg.check_mullvad = lambda: (NET["exit"] in NET["working"], "stub")
runs(1)
check("two failures: DOWN, one rotation, one alert, as before",
      len(ROTATIONS) == 1 and TOLD == ["vpn_down"] and os.path.exists(vg.DOWN_FLAG), (ROTATIONS, TOLD))
WAITS.clear()
runs(1)
check("…and no extra wait once the outage is known", WAITS == [], WAITS)

print("rotate_exit honours the avoid list")
listing = ("HOSTNAME COUNTRY CITY STATUS\n"
           "us-den-wg-101.mullvad.ts.net USA Denver -\n"
           "us-sjc-wg-001.mullvad.ts.net USA San Jose -\n"
           "us-was-wg-301.mullvad.ts.net USA Washington DC -\n")
SET = []
real_co, real_run = subprocess.check_output, subprocess.run
subprocess.check_output = lambda *a, **k: listing
subprocess.run = lambda argv, **k: SET.append(argv) or subprocess.CompletedProcess(argv, 0)
rotate_exit.STAMP_PATH = os.path.join(T, "rotated_at")
real_exists = os.path.exists
os.path.exists = lambda p: False if str(p).startswith("/run/chip/") else real_exists(p)
try:
    os.environ["CHIP_ROTATE_AVOID"] = "us-den-wg-101,us-sjc-wg-001"
    for _ in range(5):
        rotate_exit._rotate_node()
    check("with two exits avoided, every pick is the third",
          SET and all("--exit-node=us-was-wg-301.mullvad.ts.net" in a for a in SET), SET)
    SET.clear()
    os.environ["CHIP_ROTATE_AVOID"] = "us-den-wg-101,us-sjc-wg-001,us-was-wg-301"
    rotate_exit._rotate_node()
    check("all tried: it still picks one", len(SET) == 1, SET)
finally:
    subprocess.check_output, subprocess.run = real_co, real_run
    os.path.exists = real_exists
    os.environ.pop("CHIP_ROTATE_AVOID", None)

import shutil  # noqa: E402
shutil.rmtree(T, ignore_errors=True)
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
