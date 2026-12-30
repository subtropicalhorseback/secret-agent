#!/usr/bin/env python3
"""
scripts/chile_deliver.py — Chile lesson delivery, weekdays 09:00 (spec 7.8; A2)
==============================================================================
Today's lesson (and any earlier lesson built late, in number order) to the
admin on Signal and — from drive_from_lesson on (A1) — to the shared Drive
folder through the gated pipeline upload. Nothing from the admin is needed.

  venv/bin/python3 scripts/chile_deliver.py [--date YYYY-MM-DD] [--shadow]
"""
import argparse
import os
import sys
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=date.today().isoformat())
    ap.add_argument("--shadow", action="store_true")
    a = ap.parse_args(argv)
    from skills.chile import deliver, syllabus
    from skills.grounded import runs, store
    today = date.fromisoformat(a.date)
    syl = syllabus.load()
    li = syllabus.lesson_today(today)
    first = int(syl["course"].get("pipeline_from_lesson") or 1)
    if li is not None and int(li["n"]) < first:      # job002's interim lessons (29 Nov)
        print(f"noop: lesson {li['n']} is an interim lesson (pipeline starts at {first})")
        return 0
    conn = store.connect()
    run = runs.start_run("chile", "deliver", today, conn=conn, config=syl["course"])
    if run.noop:
        print("noop: today's delivery already finished")
        return 0
    status, results = deliver.run_delivery(conn, run, today, shadow=a.shadow, syl=syl)
    if status == "noop":
        run.finish("noop")
        print("noop: not a lesson day and nothing due")
        return 0
    ok = [r for r in results if len(r) > 1 and r[1] in ("delivered", "delivered_partial")]
    run.finish("shadow" if a.shadow else ("delivered" if ok and len(ok) == len(results) else
                                          "delivered_partial" if ok else "failed"), str(results))
    print(results)
    return 0


if __name__ == "__main__":
    sys.exit(main())
