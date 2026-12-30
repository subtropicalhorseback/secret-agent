#!/usr/bin/env python3
"""Nightly (job books_sync, 02:05): bring the journal in line with every receipt.

Receipts post themselves when they are logged or changed (receipts._refresh -> books.sync_receipts).
This catches what that missed: a sync that failed (the receipt stayed logged, the reply said "not
posted to the books yet") or a change made some other way. Idempotent: with nothing to do it posts
nothing. What it did, or an error, goes to the nightly digest (outbox kind "books").

Then the year roll (books.year_roll), from 2 Jan (on 1 Jan the month-end job at 02:10 closes December
and opens the year): while last year's book is unlocked, its depreciation to 31 Dec is re-checked and
any change there is carried into this year's opening; a book nothing has opened yet is opened.

Usage: venv/bin/python3 scripts/books_sync.py [--dry-run]   (--dry-run works on a copy of the DB)
"""
import argparse
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.dry_run:
        from skills import receipts as R0
        tmp = tempfile.mkdtemp(prefix="books_sync_")
        dst = os.path.join(tmp, "chip_receipts.db")
        with sqlite3.connect(R0.db_path()) as s, sqlite3.connect(dst) as d:
            s.backup(d)
        os.environ["CHIP_RECEIPTS_DB"] = dst
        os.environ["CHIP_RECEIPTS_DIR"] = os.path.join(tmp, "out")
    from skills import books as B
    from skills import outbox
    from skills import receipts as R
    c = B.connect()
    try:
        said, touched = B.sync_receipts(c)
        today = date.today()
        if (today.month, today.day) != (1, 1):
            more, t = B.year_roll(c, today)
            said, touched = said + more, touched | t
        for b in sorted(touched):
            R.write_export(c, str(b))
    except Exception as e:
        msg = f"Nightly books check failed: {type(e).__name__}: {e}"
        print(msg)
        if not a.dry_run:
            outbox.notify("books", msg, urgent=False)
        return 1
    print(f"books_sync: {len(said)} change(s); books touched: {sorted(touched) or 'none'}")
    for x in said:
        print("  " + x)
    if said and not a.dry_run:
        outbox.notify("books", "Nightly books check: " + "; ".join(said), urgent=False)
    if a.dry_run:
        shutil.rmtree(os.path.dirname(os.environ["CHIP_RECEIPTS_DB"]), ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
