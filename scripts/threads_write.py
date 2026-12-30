#!/usr/bin/env python3
"""Write thread notes for everyone who is due (21 Dec 2026, memory M2; every 15 min via
config/jobs.yaml). Due = 24 unread turns, or 4 after 2 hours of quiet (skills/threads.py).
Also drops open threads untouched 30 days. Does nothing while THREADS_MODE is off."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from skills import threads  # noqa: E402

if __name__ == "__main__":
    out = threads.run_due()
    if out:
        print(f"threads: {out}")
