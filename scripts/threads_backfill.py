#!/usr/bin/env python3
"""Start thread notes for each person (21 Dec 2026, memory M2; skills/threads.py).

  venv/bin/python3 scripts/threads_backfill.py --dry-run [--days 30] [--user ada]
      per person: turns in the window, writer calls, estimated tokens and cost; no model call
  venv/bin/python3 scripts/threads_backfill.py --sample --user ada --from 2030-01-01T02:00 --to 2030-01-01T09:30
      the real writer over that window on a TEMP COPY of chip_history.db; prints the notes it
      wrote and the tokens it used (costs cents). Nothing in the live DB changes.
  venv/bin/python3 scripts/threads_backfill.py --run [--days 30] [--user ada]
      backs up chip_history.db, then for each person with no thread state yet: the pointer goes
      to just before the window and the writer reads every turn up to now, oldest first, with
      facts OFF (the old extractor already wrote those facts)
  venv/bin/python3 scripts/threads_backfill.py --init-now [--user ada]
      no backfill: the pointer starts at the person's newest turn

Thread notes stay out of the prompt until THREADS_MODE = "on" in config/routing_constants.py
and Chip restarts. Run --run (or --init-now) before switching it on.
"""
import argparse
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from skills import history, threads  # noqa: E402

PRICE_IN, PRICE_OUT = 1.50, 7.50     # gemini-helium, $ per 1M tokens (Google's page, 21 Dec)
EST_OUT = 8000                       # thinking + answer per call (the 21 Dec samples: ~7.4k thinking + ~0.9k answer)


def _people(c, only):
    rows = [r[0] for r in c.execute("SELECT DISTINCT user FROM turns ORDER BY user")]
    return [u for u in rows if not only or u == only.lower()]


def _window(c, user, start, end=None):
    sql, p = "SELECT id, role, content, ts FROM turns WHERE user=? AND ts>=?", [user, start]
    if end:
        sql += " AND ts<=?"
        p.append(end)
    return c.execute(sql + " ORDER BY id", p).fetchall()


def dry_run(days, only):
    start = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    c = threads._conn()
    total_calls, total_cost = 0, 0.0
    for u in _people(c, only):
        rows = _window(c, u, start)
        lines = threads._clean_rows(rows, u.capitalize())
        batches = threads._chunks(lines)
        chars = sum(len(l[2]) for l in lines)
        # each call also carries the system text and the threads shown (grows to ~4k tokens)
        tok_in = chars / 4 + len(batches) * 4500
        tok_out = len(batches) * EST_OUT
        cost = tok_in / 1e6 * PRICE_IN + tok_out / 1e6 * PRICE_OUT
        state = threads.pointer(u)
        print(f"{u}: {len(rows)} turns since {start[:10]} -> {len(lines)} lines, {len(batches)} "
              f"call(s), ~{int(tok_in):,} in / ~{tok_out:,} out, ~${cost:.2f}"
              + (f"  [already started at turn {state}]" if state is not None else ""))
        total_calls += len(batches)
        total_cost += cost
    c.close()
    print(f"total: {total_calls} call(s), ~${total_cost:.2f} (output assumed {EST_OUT} tokens a call)")


def _backup(db):
    dst = f"{db}.bak_{datetime.now():%Y%m%d_%H%M%S}"
    src = sqlite3.connect(db)
    out = sqlite3.connect(dst)
    src.backup(out)
    out.close()
    src.close()
    print(f"backup: {dst}")


def _measure():
    """Wrap llm.gemini_log to add up the tokens the writer really used."""
    from skills import llm
    used = {"calls": 0, "in": 0, "cached": 0, "out": 0, "thoughts": 0}
    orig = llm.gemini_log

    def rec(model, data, tools=None, round_num=1):
        u = (data or {}).get("usageMetadata", {}) or {}
        used["calls"] += 1
        used["in"] += u.get("promptTokenCount", 0) or 0
        used["cached"] += u.get("cachedContentTokenCount", 0) or 0
        used["out"] += u.get("candidatesTokenCount", 0) or 0
        used["thoughts"] += u.get("thoughtsTokenCount", 0) or 0
        return orig(model, data, tools, round_num)
    llm.gemini_log = rec
    return used


def sample(user, start, end):
    tmp = tempfile.mkdtemp(prefix="threads_sample_")
    db = os.path.join(tmp, "chip_history.db")
    src = sqlite3.connect(history.HISTORY_DB)
    out = sqlite3.connect(db)
    src.backup(out)
    out.close()
    src.close()
    history.HISTORY_DB = db
    try:
        c = threads._conn()
        c.execute("DELETE FROM threads WHERE user=?", (user,))
        c.execute("DELETE FROM thread_state WHERE user=?", (user,))
        c.commit()
        rows = _window(c, user, start, end)
        c.close()
        if not rows:
            print("no turns in that window")
            return
        threads.init(user, rows[0][0] - 1)
        used = _measure()
        seen_facts = []
        st = threads.write(user, upto_id=rows[-1][0], facts=True,
                           on_facts=lambda u, f, b: seen_facts.extend(f))
        print(f"\n{len(rows)} turns ({rows[0][3][:16]} - {rows[-1][3][:16]}), {st}")
        cost = ((used['in'] - used['cached']) / 1e6 * PRICE_IN + used['cached'] / 1e6 * PRICE_IN * 0.05
                + (used['out'] + used['thoughts']) / 1e6 * PRICE_OUT)
        print(f"tokens: {used}  ~${cost:.3f}\n")
        c = threads._conn()
        for tid, title, status, ft, lt, note in c.execute(
                "SELECT id, title, status, first_ts, last_ts, note FROM threads WHERE user=? ORDER BY id",
                (user,)):
            print(f"#{tid} {title} ({status}; {ft[:16]} - {lt[:16]})\n   {note}\n")
        c.close()
        print("facts the writer would save (not saved in a sample):")
        for f in seen_facts:
            print(f"  - {(f or {}).get('text') if isinstance(f, dict) else f}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run(days, only):
    start = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    _backup(history.HISTORY_DB)
    c = threads._conn()
    people = _people(c, only)
    for u in people:
        if threads.pointer(u) is not None:
            print(f"{u}: already started (pointer {threads.pointer(u)}), left alone")
            continue
        first = c.execute("SELECT MIN(id) FROM turns WHERE user=? AND ts>=?", (u, start)).fetchone()[0]
        newest = c.execute("SELECT MAX(id) FROM turns WHERE user=?", (u,)).fetchone()[0]
        if first is None:
            threads.init(u, newest or 0)
            print(f"{u}: no turns in the window; started at turn {newest}")
            continue
        threads.init(u, first - 1)
        used = _measure()
        st = threads.write(u, upto_id=newest, facts=False)
        n = c.execute("SELECT COUNT(*) FROM threads WHERE user=?", (u,)).fetchone()[0]
        print(f"{u}: {st}; {n} thread(s); pointer {threads.pointer(u)}; tokens {used}")
    c.close()


def init_now(only):
    c = threads._conn()
    for u in _people(c, only):
        newest = c.execute("SELECT MAX(id) FROM turns WHERE user=?", (u,)).fetchone()[0] or 0
        print(f"{u}: " + ("started at turn %d" % newest if threads.init(u, newest)
                          else f"already started (pointer {threads.pointer(u)})"))
    c.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--sample", action="store_true")
    g.add_argument("--run", action="store_true")
    g.add_argument("--init-now", action="store_true")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--user")
    ap.add_argument("--from", dest="start")
    ap.add_argument("--to", dest="end")
    a = ap.parse_args()
    if a.dry_run:
        dry_run(a.days, a.user)
    elif a.sample:
        if not (a.user and a.start and a.end):
            sys.exit("--sample needs --user, --from and --to")
        sample(a.user.lower(), a.start, a.end)
    elif a.run:
        run(a.days, a.user)
    else:
        init_now(a.user)
