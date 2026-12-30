"""safe_restart waits for a conversation turn in progress (29 Nov 2026).
Standalone, no pytest; a temp work log. Exits non-zero on failure."""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from skills import safe_restart as sr  # noqa: E402

D = tempfile.mkdtemp(prefix="safe_restart_")
now = datetime(2030, 3, 4, 20, 22, 0)
ev = [("turn_begin", 1, -400), ("turn_end", 1, -398), ("turn_begin", 2, -6),       # in progress
      ("turn_begin", 9, -3000)]                                                     # lost long ago
with open(os.path.join(D, "2030-03-04.jsonl"), "w") as f:
    for kind, turn, dt in ev:
        f.write(json.dumps({"ts": (now + timedelta(seconds=dt)).isoformat(), "event": kind, "turn": turn}) + "\n")
got = sr.open_turns(since=now - timedelta(hours=2), now=now, worklog_dir=D)
ok1 = got == [2]
print(f"  {'PASS' if ok1 else 'FAIL'}  a turn begun 6 s ago and not finished holds the restart; a finished one doesn't")
ok2 = sr.open_turns(since=now - timedelta(seconds=5), now=now, worklog_dir=D) == []
print(f"  {'PASS' if ok2 else 'FAIL'}  turns from before the live process started don't count")
ok3 = 9 not in got
print(f"  {'PASS' if ok3 else 'FAIL'}  a turn lost to an old crash (50 min) can't hold restarts forever")
if not (ok1 and ok2 and ok3):
    print(got); sys.exit(1)
print("\nall checks passed")
