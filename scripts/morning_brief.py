#!/usr/bin/env python3
"""
scripts/morning_brief.py — the grounded morning brief (spec 6)
=============================================================
Runs at 05:45 from the job registry. config/brief.yaml decides shadow (build
everything, send nothing) vs live. Never uses the home route.

  venv/bin/python3 scripts/morning_brief.py [--date YYYY-MM-DD] [--shadow | --live] [--force]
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
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--shadow", action="store_true")
    g.add_argument("--live", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--redo", action="store_true", help="rebuild today's brief from today's claims, sent ones included")
    ap.add_argument("--editor", choices=("on", "off"), help="brief v3 (editor + per-story compose) for this run only")
    a = ap.parse_args(argv)
    from skills.brief import config as bconfig, pipeline
    shadow = True if a.shadow else (False if a.live else None)
    cfg = bconfig.load()
    if a.editor:
        cfg["editor"] = a.editor == "on"
    status, info = pipeline.run(today=date.fromisoformat(a.date), cfg=cfg, shadow=shadow, force=a.force or a.redo,
                                redo=a.redo)
    print(status, (info or {}).get("run_id", ""), (info or {}).get("pdf", ""))
    return 0 if status not in ("aborted",) else 1


if __name__ == "__main__":
    sys.exit(main())
