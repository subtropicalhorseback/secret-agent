"""vpn_guard leaves the tunnel alone while an exit rotation runs or settles (3 Dec 2026).
Standalone, no pytest, nothing touches tailscale: temp lock and stamp paths.
Exits non-zero on failure."""
import fcntl
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from skills import rotate_exit as rx  # noqa: E402

D = tempfile.mkdtemp(prefix="rotate_lock_")
rx.LOCK_PATH, rx.STAMP_PATH = os.path.join(D, "lock"), os.path.join(D, "stamp")
results = []


def check(ok, what):
    results.append(ok)
    print(f"  {'PASS' if ok else 'FAIL'}  {what}")


check(rx.rotating_now() is False, "no lock, no stamp: the guard judges the tunnel")
with open(rx.LOCK_PATH, "a") as held:
    fcntl.flock(held, fcntl.LOCK_EX)
    check(rx.rotating_now() is True, "a rotation holding the lock: the guard waits")
    calls = []
    rx._rotate_node = lambda: calls.append(1)
    rx.rotate_node()
    check(calls == [], "a second rotation while one runs is skipped")
open(rx.STAMP_PATH, "w").write("now")
check(rx.rotating_now() is True, "a switch under 3 minutes old: still settling")
old = time.time() - rx.SETTLE_SECS - 5
os.utime(rx.STAMP_PATH, (old, old))
check(rx.rotating_now() is False, "an older switch: judged again")

if not all(results):
    sys.exit(1)
print("\nall checks passed")
