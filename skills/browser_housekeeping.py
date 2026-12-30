"""
skills/browser_housekeeping.py — weekly tidy of Chip's browser profiles
========================================================================
Added 20 Nov 2026. Run by the dispatcher (config/jobs.yaml: browser_housekeeping).

Asks chip-browser.service to delete its cache folders and drop cookies from
sites unused for 30 days (skills/browser_service.housekeep_profiles). The
service only does it while no browser is open; if one is, this waits a
minute and tries again, for up to ten minutes, then skips until next week.
"""
import json
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from skills import browse  # noqa: E402


def main(tries=10, wait=60):
    for i in range(tries):
        try:
            r = browse.service_request({"op": "housekeeping"}, timeout=300)
        except Exception as e:
            print(f"browser service unreachable: {e}")
            return 1
        if r.get("ok"):
            print(json.dumps(r["profiles"]))
            return 0
        if not r.get("busy"):
            print(f"housekeeping failed: {r.get('error')}")
            return 1
        print(f"browser in use — retry {i + 1}/{tries} in {wait}s", flush=True)
        time.sleep(wait)
    print("browser stayed in use; skipped until next week")
    return 0


if __name__ == "__main__":
    sys.exit(main())
