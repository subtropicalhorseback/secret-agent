"""Weekly browser profile tidy (browser_service.housekeep_profiles).

Standalone, no pytest. Builds a throwaway profile tree; never touches the real
browser profiles. Exits non-zero on failure.
"""
import os
import sqlite3
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from skills import browser_service as bs  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {detail}")


def chrome_time(days_ago):
    return int((time.time() + 11644473600 - days_ago * 86400) * 1_000_000)


root = tempfile.mkdtemp(prefix="profiles_")
for prof in ("mullvad", "direct"):
    d = os.path.join(root, prof, "Default")
    os.makedirs(os.path.join(d, "Cache", "Cache_Data"))
    open(os.path.join(d, "Cache", "Cache_Data", "blob"), "wb").write(b"x" * 200_000)
    open(os.path.join(d, "Preferences"), "w").write("{}")
    c = sqlite3.connect(os.path.join(d, "Cookies"))
    c.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, last_access_utc INTEGER)")
    c.executemany("INSERT INTO cookies VALUES (?,?,?)", [
        (".stale.example", "a", chrome_time(45)),
        (".stale.example", "b", chrome_time(31)),
        (".fresh.example", "session", chrome_time(2)),
    ])
    c.commit(); c.close()

out = bs.housekeep_profiles(root, days=30)
for prof in ("mullvad", "direct"):
    d = os.path.join(root, prof, "Default")
    left = [r[0] for r in sqlite3.connect(os.path.join(d, "Cookies")).execute(
        "SELECT host_key FROM cookies")]
    check(f"{prof}: cookies unused for 30+ days are dropped", left == [".fresh.example"], left)
    check(f"{prof}: the report counts them", out[prof]["cookies_dropped"] == 2
          and out[prof]["sites_dropped"] == 1, out[prof])
    check(f"{prof}: the cache folder is gone", not os.path.exists(os.path.join(d, "Cache")))
    check(f"{prof}: the rest of the profile is untouched", os.path.exists(os.path.join(d, "Preferences")))

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
