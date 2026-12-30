#!/usr/bin/env python3
"""The monthly ranch receipts report (config/jobs.yaml receipts_report, 07:00 on the 1st).

Reports the month before by default: an executive summary written by code from the
receipts record, with a trend chart, emailed to report_to in config/receipts.yaml (one of
the admin's own forward_from addresses), then one Signal line through the outbox. The
month picks the book (books by year): the 1 Jan 2027 run reports December from the 2026 book.

    venv/bin/python3 scripts/receipts_report.py [--month YYYY-MM] [--dry-run]

--dry-run prints the subject and text and writes the chart to the temp folder; nothing is sent.
Exit 1 when the email could not be sent (the dispatcher alerts after one failure).
"""
import argparse
import os
import re
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from skills import receipts  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--month", help="YYYY-MM (default: last month)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.month:
        m = re.fullmatch(r"(\d{4})-(\d{1,2})", a.month)
        if not m or not 1 <= int(m.group(2)) <= 12:
            ap.error("--month is YYYY-MM")
        y, mo = int(m.group(1)), int(m.group(2))
    else:
        y, mo = receipts.previous_month(date.today())
    if a.dry_run:
        f = receipts.report_facts(y, mo)
        subject, body = receipts.report_text(f)
        print(subject + "\n\n" + body)
        png = receipts.trend_png(f)
        if png:
            p = os.path.join(tempfile.gettempdir(), f"receipts_report_{y}-{mo:02d}.png")
            with open(p, "wb") as fh:
                fh.write(png)
            print(f"\n[chart: {p}]")
        else:
            print("\n[no chart: fewer than two months to show]")
        return 0
    try:
        subject, f = receipts.send_report(y, mo)
    except Exception as e:
        print(f"receipts_report: NOT sent for {y}-{mo:02d}: {type(e).__name__}: {e}")
        return 1
    print(f"receipts_report: sent {subject!r}")
    try:
        from skills import outbox
        outbox.notify("receipts_report", receipts.report_line(f), urgent=True, source="receipts_report")
    except Exception as e:
        print(f"receipts_report: the Signal line was not queued ({type(e).__name__}: {e})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
