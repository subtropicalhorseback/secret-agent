#!/usr/bin/env python3
"""
scripts/chile_build.py — the nightly Chile lesson build (spec 7.7)
=================================================================
Builds the NEXT lesson day's lesson (one lesson), and retries any lesson still
held from the last 3 lesson days. No batches, no review. A successful build
sends nothing; a hold sends the admin one line (never in --shadow).

  venv/bin/python3 scripts/chile_build.py [--date YYYY-MM-DD] [--n N] [--shadow] [--force]

Needs the VPN: it waits up to --vpn-wait seconds for it and never falls back
to the home route.
"""
import argparse
import os
import sys
import time
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def targets(conn, today, syl, explicit=None, shadow=False):
    from skills.chile import build, calendar as cal
    if explicit:
        return [explicit]
    nxt = cal.next_lesson_day(today, syl["course"])
    if shadow:
        # WP-C3 holiday shadow: walk forward one lesson a night — the lowest
        # lesson from the next lesson day on that has no shadow build yet.
        if not nxt:
            return []
        total = len(cal.lesson_days(syl["course"]))
        for n in range(nxt[0], total + 1):
            if not conn.execute("SELECT 1 FROM chile_lessons WHERE n=? AND (reason=? OR reason LIKE '[shadow]%')",
                                (n, build.SHADOW)).fetchone():
                return [n]
        return []
    out = []
    if nxt:
        n = nxt[0]
        for back in (3, 2, 1):                       # held lessons from the last 3 lesson days
            m = n - back
            row = build.latest(conn, m) if m >= 1 else None
            if row is not None and str(row["status"]).startswith("held_") \
                    and not str(row["reason"] or "").startswith("[shadow]"):
                out.append(m)
        out.append(n)
    return out


def due(conn, today, syl, explicit=None, shadow=False, force=False):
    """Lessons to build now: targets(), minus anything before the pipeline's
    first lesson (an interim job sends the earlier ones; 29 Nov) unless asked for by number, minus
    lessons already built final (unless forced)."""
    from skills.chile import build
    first = int(syl["course"].get("pipeline_from_lesson") or 1)
    return [n for n in targets(conn, today, syl, explicit, shadow=shadow)
            if (explicit or n >= first) and (force or not build.is_final(build.latest(conn, n)))]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=date.today().isoformat())
    ap.add_argument("--n", type=int)
    ap.add_argument("--shadow", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--vpn-wait", type=int, default=900)
    a = ap.parse_args(argv)
    from skills import llm, outbox, web_utils
    from skills.chile import build, syllabus
    from skills.grounded import cost, runs, store
    today = date.fromisoformat(a.date)
    syl = syllabus.load()
    conn = store.connect()
    todo = due(conn, today, syl, a.n, shadow=a.shadow, force=a.force)
    if not todo:
        print("noop: nothing to build")
        return 0
    waited = 0
    while web_utils.vpn_down() and waited < a.vpn_wait:
        time.sleep(60); waited += 60
    prompts = [os.path.join(ROOT, "skills", "chile", "prompts", f) for f in
               ("chile_section.md", "chile_spanish.md", "chile_spanish_items.md")]
    run = runs.start_run("chile", "build", today, force=a.force or bool(a.n), config=syl["course"], prompts=prompts,
                         models={"extract": llm.HAIKU, "tag": llm.HAIKU, "entail": llm.GHELIUM, "compose": llm.OPUS},
                         conn=conn)
    if run.noop:
        print("noop: tonight's build already finished")
        return 0
    if web_utils.vpn_down():
        msg = f"Chile lesson {todo[-1]} not built tonight: the VPN is down (never the home route); retrying tomorrow."
        if not a.shadow:
            outbox.notify("chile_hold", msg, urgent=True, source="chile_build")
        run.finish("aborted", msg)
        print(msg)
        return 1
    built = 0
    for n in todo:
        row = build.build_lesson(n, conn, run, syl=syl, shadow=a.shadow)
        built += row["status"] == "built"     # a shadow build counts as built for the run
        print(f"lesson {n}: {row['status']}" + (f" ({row['reason']})" if row["reason"] else ""))
    run.finish("shadow" if a.shadow else ("built" if built else "failed"),
               f"cost {cost.summary(run.run_id)}")
    print(f"run {run.run_id}: cost {cost.summary(run.run_id)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
