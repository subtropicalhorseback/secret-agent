#!/usr/bin/env python3
"""Embed any active facts that have no vector yet (memory v2; hourly via
config/jobs.yaml). Facts are normally embedded as they are written; this
catches the ones whose write-time embedding failed."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from skills import memory_recall  # noqa: E402

if __name__ == "__main__":
    n = memory_recall.backfill()
    print(f"memory_embed: {n} fact(s) embedded")
    try:   # thread notes whose write-time embedding failed (21 Dec 2026, memory M4)
        from skills import threads  # noqa: E402
        t = threads.embed_missing()
        if t:
            print(f"memory_embed: {t} thread(s) embedded")
        n = threads.embed_turns()
        if n:
            print(f"memory_embed: {n} turn(s) embedded for search_history")
    except Exception as e:
        print(f"memory_embed: threads skipped ({e})")
