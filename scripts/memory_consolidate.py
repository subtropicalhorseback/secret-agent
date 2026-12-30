#!/usr/bin/env python3
"""Memory consolidation BY HAND (the nightly run is the dream cycle's memory step since 21 Dec
2026, skills/memory_dedupe.nightly; this job is off in config/jobs.yaml). Embed
any facts still without a vector, then fold the day's saved / replaced /
retired facts into each user's topic pages. Pages that fail their checks are
left as they were and retried the next night."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from skills import memory_dedupe, memory_pages, memory_recall  # noqa: E402

if __name__ == "__main__":
    print(f"embedded {memory_recall.backfill()} fact(s)")
    # people with facts, not folder names (a leftover partial-run folder was consolidated nightly as a person)
    _c = memory_recall._db()
    users = memory_dedupe.users(_c)
    _c.close()
    failed = False
    for user in users:
        if memory_pages.has_pages(user):
            r = memory_pages.consolidate(user)
            print(user, json.dumps(r, default=str))
            failed = failed or bool(r.get("failed"))
    sys.exit(1 if failed else 0)
