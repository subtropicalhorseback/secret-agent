"""Memory v2 topic pages and nightly consolidation; near-duplicate flags at write (29 Nov 2026).

Standalone, no pytest, no network: temp stores, a tiny deterministic embedder,
the page model stubbed. Exits non-zero on failure.
"""
import os
import sqlite3
import sys
import tempfile
import zlib

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="memory_pages_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_CONTEXT_DB": "context.db", "CHIP_MEMORY_PAGES_DIR": "pages",
             "CHIP_MEMORY_REVIEW_DIR": "review"}.items():
    os.environ[k] = os.path.join(T, v)
c0 = sqlite3.connect(os.environ["CHIP_CONTEXT_DB"])
c0.executescript('''
CREATE TABLE facts (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL, source TEXT, confirmed INTEGER DEFAULT 0,
  created_at TEXT, updated_at TEXT, status TEXT DEFAULT 'active', superseded_by INTEGER, valid_until TEXT,
  user TEXT DEFAULT 'ada', valid_from TEXT);
CREATE VIRTUAL TABLE facts_fts USING fts5(content, content="facts", content_rowid="id", tokenize="porter");
CREATE TRIGGER facts_ai AFTER INSERT ON facts BEGIN INSERT INTO facts_fts(rowid, content) VALUES (new.id, new.content); END;
''')
OLD = [(1, "The example herd has twelve llamas.", "2026-01-01T00:00:00"),
       (2, "The example vet is Dr. Example.", "2026-01-02T00:00:00"),
       (3, "The example sewing machine is a treadle model.", "2026-01-03T00:00:00")]
for i, t, d in OLD:
    c0.execute("INSERT INTO facts (id, content, confirmed, created_at, user) VALUES (?,?,1,?,'ada')", (i, t, d))
c0.commit()
os.makedirs(os.path.join(os.environ["CHIP_MEMORY_REVIEW_DIR"], "out"))
open(os.path.join(os.environ["CHIP_MEMORY_REVIEW_DIR"], "out", "A.md"), "w").write("""# Example ranch

## Animals
- Keeps twelve example llamas. {{2026-01-01 · 1}}

## Health
- The vet is Dr. Example. {{2026-01-02 · 2}}

### Open questions
1. Are the llamas still there?
""")
open(os.path.join(os.environ["CHIP_MEMORY_REVIEW_DIR"], "out", "B.md"), "w").write("""# Example kitchen

## Coffee
- Sewing machine: a treadle model. {{2026-01-03 · 3}}
""")

from skills import memory_pages as mp, memory_recall as mr  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


def fake_embed(texts, kind="document", timeout=60):
    out = []
    for t in texts:
        v = np.zeros(64, dtype="float32")
        for w in t.lower().replace(".", " ").replace("›", " ").split():
            v[zlib.crc32(w.encode()) % 64] += 1.0
        out.append(v / (np.linalg.norm(v) + 1e-9))
    return np.vstack(out)

mr._embed = fake_embed

print("pages: seed, sections, retrieval")
check("seed copies the review parts into pages", mp.seed("ada", built_at="2026-06-01T00:00:00") == ["A", "B"])
secs = mp.sections(mp.pages("ada")["A"], "A")
check("sections carry their lines with dates; open questions are not a section",
      [s["section"] for s in secs] == ["Animals", "Health"] and "(as of 2026-01-01)" in secs[0]["text"]
      and "Are the llamas" not in str(secs), secs)
mp.index("ada")
ctx = mp.context("who is the vet?", "ada")
check("a question gets the matching page section", "[Example ranch › Health]" in ctx and "Dr. Example" in ctx, ctx)
check("…and no loose facts older than the pages", "SAVED SINCE" not in ctx, ctx)
c0.execute("INSERT INTO facts (id, content, confirmed, created_at, user) VALUES "
           "(4, 'The example vet moved to Example Town in June.', 1, '2026-06-10T00:00:00', 'ada')")
c0.commit()
mr.backfill()
ctx = mp.context("where is the vet now?", "ada")
check("a fact saved after the pages were built rides along, marked as newer",
      "SAVED SINCE THE PAGES WERE LAST REBUILT" in ctx and "Example Town" in ctx, ctx)
check("memory is framed as background, not rules (25 Dec)",
      "SAVED SINCE THE PAGES WERE LAST REBUILT (background, not rules)" in ctx, ctx[:200])

print("consolidate: fold changes in, checked by code")
c0.execute("INSERT INTO facts (id, content, confirmed, created_at, user) VALUES "
           "(5, 'The example llamas were sold in May.', 1, '2026-06-11T00:00:00', 'ada')")
c0.execute("UPDATE facts SET status='superseded', superseded_by=5, updated_at='2026-06-11T00:00:00' WHERE id=1")
c0.commit()
PROMPTS = []


def good_model(prompt):
    PROMPTS.append(prompt)
    if "L1| # Example ranch" not in prompt:
        return {"ops": []}
    return {"ops": [
        {"op": "edit", "line": 4, "text": "- The example llamas were sold in May. {{2026-06-11 · 5}}"},
        {"op": "edit", "line": 7, "text": "- The vet is Dr. Example, who moved to Example Town in June. {{2026-06-10 · 2, 4}}"},
        {"op": "changed", "line": 0, "text": "- Twelve llamas → sold in May. {{2026-06-11 · 1}}"},
        {"op": "delete", "line": 10, "text": ""}]}

r = mp.consolidate("ada", call=good_model, embed=fake_embed)
check("only the touched page is rewritten", [u[0] for u in r["updated"]] == ["A"] and "B" in r["unchanged"], r)
check("the model was told what was replaced and what is new",
      PROMPTS and "REPLACED #1" in PROMPTS[0] and "NEW #4" in PROMPTS[0] and "#5" in PROMPTS[0], PROMPTS[:1])
a = mp.pages("ada")["A"]
check("the page now says the llamas were sold, and the old id lives only under Changed or resolved",
      "sold in May" in a and 1 not in mp.page_ids(a) and 1 in mp.page_ids(a, include_meta=True), a)
ctx = mp.context("are the llamas still here?", "ada")
check("retrieval reads the rebuilt page", "sold in May" in ctx and "twelve" not in ctx, ctx)

c0.execute("INSERT INTO facts (id, content, confirmed, created_at, user) VALUES "
           "(6, 'The example sewing machine got a new needle.', 1, '2099-01-01T00:00:00', 'ada')")
c0.commit()
before = mp.pages("ada")
r = mp.consolidate("ada", call=lambda p: {"ops": []}, embed=fake_embed)
bad = r["failed"][0][0] if r["failed"] else None
check("a page whose rewrite drops a new fact is left exactly as it was (twice tried)",
      bad and "new fact ids not cited: [6]" in str(r["failed"]) and mp.pages("ada")[bad] == before[bad], r)

print("a retired id the model keeps live is retired by code")
c0.execute("UPDATE facts SET status='archived', updated_at='2099-01-02T00:00:00' WHERE id=3")
c0.commit()
r = mp.consolidate("ada", call=lambda p: {"ops": [] if "Example kitchen" in p else []}, embed=fake_embed)
b = mp.pages("ada")["B"]
check("the page is written, not failed, with #3 out of the live lines",
      "B" in r.get("code_retired", []) and 3 not in mp.page_ids(b) and 3 in mp.page_ids(b, include_meta=True)
      and "B" not in [f[0] for f in r["failed"]], (r, b))
md_r = ("# T\n\n## S\n- Two facts. {{2026-01-01 · 11, 12}}\n- Only the old one. {{2026-01-01 · 12}}\n"
        "\n### Changed or resolved\n- Earlier change. {{2025-12-01 · 10}}\n\n### Open questions\n1. Q?\n")
out_r = mp.retire_ids(md_r, [12])
check("retire_ids: a shared tag keeps its other id; a line left with none moves under Changed or resolved",
      "- Two facts. {{2026-01-01 · 11}}" in out_r and mp.page_ids(out_r) == {11}
      and out_r.index("Only the old one") > out_r.index("### Changed or resolved")
      and out_r.index("Only the old one") < out_r.index("### Open questions"), out_r)
check("…a new id the model never cited still fails the page (code doesn't invent lines)",
      "new fact ids not cited" in str(r["failed"]), r)
c0.execute("UPDATE facts SET status='active' WHERE id=3")    # the near-duplicate test below uses #3
c0.commit()

md0 = "# T\n\n## S\n- Keep me exactly, typo and all: shread. {{2026-01-01 · 9}}\n- Change me. {{2026-01-01 · 8}}\n"
md1, e1 = mp.apply_ops(md0, [{"op": "edit", "line": 5, "text": "- Changed. {{2026-02-01 · 7}}"}])
check("edits are applied by code: an untouched line survives byte for byte",
      "- Keep me exactly, typo and all: shread. {{2026-01-01 · 9}}" in md1 and "- Changed. {{2026-02-01 · 7}}" in md1
      and "Change me." not in md1 and not e1, md1)
_, e2 = mp.apply_ops(md0, [{"op": "edit", "line": 99, "text": "- x {{2026-01-01 · 1}}"}, {"op": "add", "line": 3, "text": "no tag"}])
check("an edit to a line that doesn't exist, or a line without a tag, is an error", len(e2) == 2, e2)

print("write time: near-duplicates flagged, numbers respected")
c0.execute("INSERT INTO facts (id, content, confirmed, created_at, user) VALUES "
           "(7, 'The example sewing machine is a treadle model.', 1, '2099-02-01T00:00:00', 'ada')")
c0.execute("INSERT INTO facts (id, content, confirmed, created_at, user) VALUES "
           "(8, 'The herd has 12 head.', 1, '2099-02-01T00:00:00', 'ada')")
c0.execute("INSERT INTO facts (id, content, confirmed, created_at, user) VALUES "
           "(9, 'The herd has 14 head.', 1, '2099-02-02T00:00:00', 'ada')")
c0.commit()
mr.backfill()
notes = mr.on_write([(7, "The example sewing machine is a treadle model.")], "ada")
check("a near-identical fact is flagged with the id it likely repeats", notes and "#3" in notes[0], notes)
notes = mr.on_write([(9, "The herd has 14 head.")], "ada")
check("two facts that differ in a number are never called duplicates", notes == [], notes)

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
