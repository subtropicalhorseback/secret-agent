#!/usr/bin/env python3
"""Calibration for the mail labels (21 Dec 2026): label the last N days of inbox
with the live labeller and print sender | subject | label | ask | due | why, for
the admin to check against his own call. Read-only: Gmail is only listed and
read, the mail state and the injection screen's cache are temp copies, receipts
are skipped (never queued), nothing is sent. Costs one Opus call per email.

  venv/bin/python3 scripts/mail_label_dryrun.py [--days 49] [--max 80] [--rules]
  --rules  apply the admin's current rules (default: the model's own call only)
"""
import argparse
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="mail_dryrun_")
_live_state = os.path.join(ROOT, "data", "school_mail.json")
os.environ["CHIP_SCHOOL_MAIL_STATE"] = os.path.join(TMP, "school_mail.json")
if os.path.exists(_live_state):
    shutil.copy2(_live_state, os.environ["CHIP_SCHOOL_MAIL_STATE"])
_live_g = os.path.join(ROOT, "data", "memory", "chip_google.db")
os.environ["CHIP_GOOGLE_DB"] = os.path.join(TMP, "chip_google.db")
if os.path.exists(_live_g):
    shutil.copy2(_live_g, os.environ["CHIP_GOOGLE_DB"])
os.environ.setdefault("CHIP_TRACE_LOG", os.path.join(TMP, "trace.log"))

from datetime import date, datetime  # noqa: E402
from skills import school_mail as sm  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=49)
    ap.add_argument("--max", type=int, default=80)
    ap.add_argument("--rules", action="store_true")
    a = ap.parse_args(argv)
    from skills import google_client
    if not google_client.connected():
        print("Google isn't connected.")
        return 1
    ids = sm._api().gmail_list(f"in:inbox newer_than:{a.days}d", a.max)
    items = []
    for i in ids:
        mid = i["id"] if isinstance(i, dict) else i
        it = sm._item(mid, full=True)
        if set(it["labels"]) & sm.SKIP_LABELS or sm._own(it["from"]) or sm._from_admin(it["from"]):
            continue
        it["key"], it["gname"] = sm.group_of(it["from"], it["subject"])
        items.append(it)
    rules = sm.load_state().get("rules", {}) if a.rules else {}
    t0 = time.time()
    out = sm.label_items(items, rules, date.today())
    took = time.time() - t0
    out.sort(key=lambda p: p[0].get("date") or "")
    counts = {}
    for it, r in out:
        counts[r["label"]] = counts.get(r["label"], 0) + 1
        due = r["due"].isoformat() if r["due"] else ""
        print(f"{(it.get('date') or '')[:16]:16} | {sm._sender_name(it['from'])[:28]:28} | "
              f"{(it['subject'] or '')[:50]:50} | {r['label']:10} | {r['ask'][:60]} | {due} | {r['why'][:70]}"
              + (" | FLAGGED" if it.get("flagged") else ""))
    print(f"\n{len(out)} emails, {took:.0f}s in parallel: "
          + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    shutil.rmtree(TMP, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
