#!/usr/bin/env python3
"""scripts/job_search_run.py — run the job-search funnel (skills/job_search/run.py), 27 Dec 2026.

  --run [--kind weekly|daily]   gather, filter, score; digests wait for the coordinator's beat to send
  --dry-run [--source ats]      the same on a temp copy of the DB: counts, drops by reason, the scored top
                                10 per person and the cost. Nothing is sent and the real DB doesn't change.
"""
import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", action="store_true")
    g.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kind", default="weekly", choices=("weekly", "daily"))
    ap.add_argument("--source", default=None)
    ap.add_argument("--draft", default=None, help="dry run only: JSON {person: {field: value}} used as "
                    "their profile in the temp copy when they have none")
    a = ap.parse_args()
    if a.draft and not a.dry_run:
        ap.error("--draft is for --dry-run only")
    from skills.job_search import run as R, store as S
    path = None
    tmp = None
    if a.dry_run:
        tmp = tempfile.mkdtemp(prefix="jobsearch_dry_")
        path = os.path.join(tmp, "jobs.db")
        src = sqlite3.connect(S.db_path())
        dst = sqlite3.connect(path)
        src.backup(dst)
        src.close(); dst.close()
        os.environ["CHIP_FORMS_DB"] = os.path.join(tmp, "forms.db")
        if a.draft:
            c = S.connect(path)
            for person, fields in json.load(open(a.draft)).items():
                if not S.profile(c, person)[1]:
                    data = dict(S.DEFAULTS)
                    for f, v in fields.items():
                        data[f] = S.coerce(f, v)
                    S.save_profile(c, person, data, source="dry-run draft")
            c.close()
    try:
        counts = R.run(kind=a.kind, path=path, dry=a.dry_run, only_source=a.source)
        print("counts:", json.dumps(counts))
        if a.dry_run:
            c = S.connect(path)
            rid = c.execute("SELECT max(id) FROM runs").fetchone()[0]
            for person in [r[0] for r in c.execute("SELECT DISTINCT person FROM drops WHERE run_id=? UNION "
                                                   "SELECT DISTINCT person FROM matches WHERE run_id=?", (rid, rid))]:
                print(f"\n== {person}")
                for r in c.execute("SELECT reason, count(*) n FROM drops WHERE run_id=? AND person=? GROUP BY "
                                   "CASE WHEN instr(reason, '(')>0 THEN substr(reason, 1, instr(reason, '(')-1) "
                                   "ELSE reason END ORDER BY n DESC LIMIT 15", (rid, person)):
                    print(f"  dropped {r['n']:4d}  {r['reason'][:90]}")
                print("  top scored:")
                for r in c.execute("SELECT m.score, p.company, p.title, p.loc_kind, p.city, p.state, p.pay_min, "
                                   "p.pay_max, m.fit FROM matches m JOIN postings p ON p.id=m.posting_id WHERE "
                                   "m.run_id=? AND m.person=? ORDER BY m.score DESC LIMIT 10", (rid, person)):
                    fit = json.loads(r["fit"]).get("fit", "")
                    pay = f"{(r['pay_min'] or 0)//1000}-{(r['pay_max'] or 0)//1000}k" if r["pay_max"] else "pay ?"
                    print(f"  {r['score']:3d}  {r['company'][:24]} | {r['title'][:60]} | {r['loc_kind']} "
                          f"{r['city']} {r['state']} | {pay}\n       {fit[:160]}")
            c.close()
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
