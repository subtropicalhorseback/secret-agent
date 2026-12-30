"""Memory recall eval (29 Nov 2026): does the right fact reach Chip's context?

NOT part of the standalone suite (no test_ prefix): it reads the REAL memory
store, read-only, and (in hybrid/pages modes) calls the local embedding model.
No cloud model is called. The questions and expected answers are loaded from a gitignored data file (see CASES_FILE);
expected answers should come from settled facts, never from open questions.

For each question it runs the retrieval under test and checks:
  - recall: an expected answer appears in what would be injected;
  - stale: a known-wrong fact (by id) is NOT injected beside it;
  - size: how many characters were injected (more text must not score better).

    venv/bin/python3 tests/memory_eval.py                 # today's retrieval (FTS)
    venv/bin/python3 tests/memory_eval.py --mode hybrid   # FTS + embeddings
    venv/bin/python3 tests/memory_eval.py --mode pages    # topic pages + recent facts
"""
import argparse
import json
import os
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="memory_eval_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db"}.items():
    os.environ.setdefault(k, os.path.join(T, v))

# The cases are household facts, so they live in a gitignored file:
#   data/memory/memory_eval_cases.json  {"cases": [[question, [any-of expected substrings]], ...],
#                                        "stale_ids": [ids of known-wrong facts]}
# Without it the invented sample below runs (it shows the shape and will mostly miss).
CASES_FILE = os.path.join(ROOT, "data", "memory", "memory_eval_cases.json")
SAMPLE_CASES = [("who is the vet?", ["Example Vet Clinic"]),
                ("when is the dentist appointment?", ["3 June", "June 3"])]


def load_cases():
    """(cases, stale ids, where they came from)."""
    if os.path.exists(CASES_FILE):
        with open(CASES_FILE) as f:
            d = json.load(f)
        return [(q, list(w)) for q, w in d["cases"]], set(d.get("stale_ids", [])), CASES_FILE
    return SAMPLE_CASES, set(), "the invented sample in this script (no " + CASES_FILE + ")"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="fts", choices=["fts", "hybrid", "pages"])
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args()
    import chip_config
    import coordinator as c
    admin = chip_config.ADMIN_PHONE
    CASES, STALE_IDS, source = load_cases()
    print(f"cases from {source}")
    db = sqlite3.connect(c.CONTEXT_DB)
    stale = {i: (r[0] or "").strip()[:120] for i in STALE_IDS
             for r in [db.execute("SELECT content FROM facts WHERE id=?", (i,)).fetchone() or ("",)]}

    def retrieve(q):
        if a.mode == "fts":
            return c.retrieve_facts_rag(q, sender=admin)
        from skills import memory_recall
        return memory_recall.context_for(q, sender=admin, mode=a.mode)

    hits = stale_hits = chars = 0
    for q, want in CASES:
        ctx = retrieve(q) or ""
        ok = any(w.lower() in ctx.lower() for w in want)
        bad = [i for i, s in stale.items() if s and s[:80] in ctx]
        hits += ok
        stale_hits += bool(bad)
        chars += len(ctx)
        mark = "PASS" if ok and not bad else ("STALE" if bad else "MISS")
        print(f"  {mark:5}  {q}" + (f"   (stale ids {bad})" if bad else "") + f"   [{len(ctx)} chars]")
        if a.v and not ok:
            print("        " + ctx[:300].replace("\n", " | "))
    n = len(CASES)
    print(f"\nmode={a.mode}: recall {hits}/{n}, stale injected in {stale_hits}/{n}, "
          f"avg {chars // n} chars per question")


if __name__ == "__main__":
    main()
