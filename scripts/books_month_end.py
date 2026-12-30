#!/usr/bin/env python3
"""Month end (job books_month_end, 02:10 on the 1st): post the month's book depreciation.

books.month_end posts the register's depreciation for the year through the month end, less what 5110
already holds (a year-to-date true-up: a missed month or a changed date corrects itself), Accrual only,
then moves the book's reporting date up to the month end and checks 5110 and 1890 against the register.
The workbook is rewritten. What it did goes to the nightly digest (outbox kind "books"); a tie that
fails is said there too and never fixed silently.

Then the year roll (books.year_roll, as of the day after the month closed): on 1 Jan, December closed
first, the new year's book opens from the last one's closing (J1) with its register, herd and inputs
copied; on any 1st, a change since in last year's book (while unlocked) is carried forward.

Usage: venv/bin/python3 scripts/books_month_end.py [--month YYYY-MM] [--dry-run]
  --month: the month to close (default: the month before today)
  --dry-run: on a copy of the DB; nothing in syncthing changes
"""
import argparse
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--month", help="YYYY-MM (default: last month)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.month:
        y, m = (int(x) for x in a.month.split("-"))
        first = date(y, m, 1)
    else:
        t = date.today()
        first = date(t.year - (t.month == 1), (t.month - 2) % 12 + 1, 1)
    if a.dry_run:
        from skills import receipts as R0
        tmp = tempfile.mkdtemp(prefix="books_month_end_")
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
        r = B.month_end(c, first)
        roll, touched = B.year_roll(c, r["through"] + timedelta(days=1))
        for b in sorted(touched | ({r["book"]} if r["j"] or r["moved"] else set())):
            R.write_export(c, str(b))
    except Exception as e:
        msg = f"Month-end books job failed for {first:%B %Y}: {type(e).__name__}: {e}"
        print(msg)
        if not a.dry_run:
            outbox.notify("books", msg, urgent=False)
        return 1
    when = f"{r['through']:%B %Y}"
    if r.get("locked"):
        said = f"the {r['book']} book is locked, so nothing posted"
    elif r["j"]:
        said = f"book depreciation {B.money(r['due'])} posted ({r['book']} J{r['j']})"
    else:
        said = "no depreciation due (already posted)"
    tie = ("the register ties to 5110 and 1890" if not r["problems"] else
           "DOESN'T TIE: " + "; ".join(r["problems"]) + ". Nothing was changed to force it; ask Claude Code to look")
    msg = f"Month end {when}: {said}; reporting date {r['through']:%-d %b %Y}; {tie}."
    if roll:
        msg += " Year roll: " + "; ".join(roll) + "."
    print(msg)
    if not a.dry_run and (r["j"] or r["moved"] or r["problems"] or roll):
        outbox.notify("books", msg, urgent=False)
    if a.dry_run:
        shutil.rmtree(os.path.dirname(os.environ["CHIP_RECEIPTS_DB"]), ignore_errors=True)
    return 0          # a tie that fails is in the digest; failing the job would count toward switching it off


if __name__ == "__main__":
    sys.exit(main())
