#!/usr/bin/env python3
"""
The transcript is kept a year, for everyone (21 Dec 2026).

history.prune used to keep 60 days and the newest 2,000 turns per person; the
admin hit the cap and lost his oldest turns every night. The buffer archives
(the only other copy) were deleted at 30 days. Invented turns, temp DB.
"""
import os
import re
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from skills import history  # noqa: E402

FAILS = []


def check(label, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + ("" if ok else f"  -> {detail}"))
    if not ok:
        FAILS.append(label)


tmp = tempfile.mkdtemp()
history.HISTORY_DB = os.path.join(tmp, "history.db")
c = history._conn()
now = datetime.now()
rows = []
for i in range(2600):                       # past the old 2,000-turn cap
    rows.append(("alex", "user" if i % 2 == 0 else "assistant", f"turn {i}",
                 (now - timedelta(days=200) + timedelta(minutes=i)).isoformat()))
rows.append(("alex", "user", "ancient", (now - timedelta(days=400)).isoformat()))
rows.append(("sam", "user", "ninety days ago", (now - timedelta(days=90)).isoformat()))
c.executemany("INSERT INTO turns (user, role, content, ts) VALUES (?,?,?,?)", rows)
c.commit()
c.close()

print("prune keeps a year and has no per-person cap")
dropped = history.prune()
c = sqlite3.connect(history.HISTORY_DB)
n_alex = c.execute("SELECT count(*) FROM turns WHERE user='alex'").fetchone()[0]
n_sam = c.execute("SELECT count(*) FROM turns WHERE user='sam'").fetchone()[0]
ancient = c.execute("SELECT count(*) FROM turns WHERE content='ancient'").fetchone()[0]
c.close()
check("only the turn older than 365 days is dropped", dropped == 1, dropped)
check("all 2,600 turns inside the year are kept (no 2,000 cap)", n_alex == 2600, n_alex)
check("a 90-day-old turn is kept (was cut at 60)", n_sam == 1, n_sam)
check("the 400-day-old turn is gone", ancient == 0, ancient)
check("the default is 365 days", history.RETAIN_DAYS == 365, history.RETAIN_DAYS)

print("the dream cycle keeps buffer archives a year")
src = open(os.path.join(ROOT, "dream_cycle.py")).read()
m = re.search(r"#\s*Prune archives[^\n]*\n(?:\s*#[^\n]*\n)*\s*cutoff = datetime\.now\(\) - timedelta\(days=(\d+)\)", src)
check("archive prune cutoff is 365 days", bool(m) and m.group(1) == "365", m and m.group(1))

print()
if FAILS:
    print(f"FAILED: {len(FAILS)}")
    sys.exit(1)
print("all checks passed")
