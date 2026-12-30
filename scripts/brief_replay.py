#!/usr/bin/env python3
"""
scripts/brief_replay.py — re-check a brief build from its kept composer replies
===============================================================================
29 Nov 2026: every parser fix could only be checked by paying for a fresh build,
which wrote different paragraphs each time. Brief v3 keeps each story's composer
replies (data/grounded/compose/<run_id>_NN.json.gz, 30 days). This script:

  default   re-parses and re-validates every story from those replies against
            a temporary copy of the grounded DB (the real validator_log is never
            touched), compares each paragraph with what the build printed, and
            writes the replayed sections with the build's notes to
            /tmp/brief_replay_<run>.md. No model calls.
  --notes   also re-runs the context-note step on the build's paragraphs (real
            models, cents) and prints old and new notes side by side;
            --no-cold skips the cold reader, for the keep-or-cut comparison.

  venv/bin/python3 scripts/brief_replay.py <run_id> [--notes [--no-cold]]
"""
import argparse
import copy
import gzip
import json
import os
import sqlite3
import sys
import tempfile
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from skills.brief import config as bconfig, pipeline  # noqa: E402
from skills.grounded import compose, store, validate  # noqa: E402


def _scratch_copy():
    src = store.connect()
    fd, path = tempfile.mkstemp(prefix="brief_replay_", suffix=".db")
    os.close(fd)
    dst = sqlite3.connect(path)
    src.backup(dst)
    dst.close(); src.close()
    return path


def replay(run_id, cfg):
    real = store.connect()
    row = real.execute("SELECT draft_json, run_id FROM drafts WHERE run_id=? AND product='brief' "
                       "ORDER BY created_at DESC LIMIT 1", (run_id,)).fetchone()
    if not row:
        sys.exit(f"no brief draft for {run_id}")
    sections = json.loads(row["draft_json"])["sections"]
    paras = [(sec, p) for sec in sections for p in sec["paragraphs"] if p.get("raw")]
    if not paras:
        sys.exit("this build kept no composer replies (built before brief v3, or editor: false)")
    scratch = _scratch_copy()
    tmp = store.connect(scratch)
    recs = {p["raw"]: json.load(gzip.open(os.path.join(store.files_dir(), "compose", p["raw"]), "rt"))
            for _, p in paras}
    run_texts = [tmp.execute("SELECT text FROM claims WHERE claim_id=?", (c,)).fetchone()[0]
                 for r in recs.values() for c in r["claim_ids"]]
    same, out = 0, [f"# Replay of {run_id} (no model calls)\n"]
    for sec in sections:
        out.append(f"## {sec['title']}\n")
        for p in sec["paragraphs"]:
            r = recs.get(p.get("raw"))
            if not r:
                continue
            claims = [dict(tmp.execute("SELECT claim_id, text, cited_text FROM claims WHERE claim_id=?",
                                       (c,)).fetchone()) for c in r["claim_ids"]]
            k = {"n": 0}

            def fn(note, claims=claims, r=r, k=k):
                a = r["attempts"][min(k["n"], len(r["attempts"]) - 1)]
                k["n"] += 1
                return compose.parse(compose.from_raw(a), claims)
            blocks = validate.compose_validated(tmp, r["run_id"], r["section_id"], claims, "p", r["label"], r["words"],
                                                fn, c4_mode=cfg["validate"]["c4_mode"], run_texts=run_texts, gap=False)
            text = " ".join(pipeline._ended(b["text"]) for b in blocks)
            ok = text == p["text"]
            same += ok
            out.append(text + ("" if ok else "\n\n> BUILD PRINTED: " + p["text"]) + "\n")
            if p.get("context"):
                out.append(f"*Context — {p['context']}*\n")
    tmp.close(); os.remove(scratch)
    path = f"/tmp/brief_replay_{run_id[-6:]}.md"
    open(path, "w").write("\n".join(out))
    print(f"{same} of {len(paras)} paragraphs replay exactly; written to {path}")
    return sections


def renote(run_id, sections, cfg, cold):
    conn = store.connect()
    day = date.fromisoformat(conn.execute("SELECT run_date FROM runs WHERE run_id=?", (run_id,)).fetchone()[0])
    fresh = copy.deepcopy(sections)
    for sec in fresh:
        for p in sec["paragraphs"]:
            p.pop("context", None)
    pipeline._add_thread_context(conn, fresh, f"{run_id}-replay", dict(cfg, context_cold_reader=cold), {}, day)
    for old, new in zip(sections, fresh):
        print(f"\n## {old['title']}")
        for po, pn in zip(old["paragraphs"], new["paragraphs"]):
            if po.get("context") or pn.get("context"):
                print(f"- story: {po['text'][:90]}…\n  BUILD: {po.get('context', '')}\n  "
                      f"{'NEW' if cold else 'NO COLD READER'}: {pn.get('context', '')}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("run_id")
    ap.add_argument("--notes", action="store_true")
    ap.add_argument("--no-cold", action="store_true")
    a = ap.parse_args()
    cfg = bconfig.load()
    secs = replay(a.run_id, cfg)
    if a.notes:
        renote(a.run_id, secs, cfg, cold=not a.no_cold)
