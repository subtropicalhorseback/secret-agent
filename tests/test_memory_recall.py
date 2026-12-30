"""Memory v2 retrieval: keywords + meaning, behind a switch (29 Nov 2026).

Standalone, no pytest, no network: a temp context store, and the embedding
model replaced by a tiny deterministic bag-of-words embedder. Exits non-zero on
failure.
"""
import os
import sqlite3
import sys
import tempfile
import zlib
from datetime import datetime, timedelta

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="memory_recall_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_CONTEXT_DB": "context.db"}.items():
    os.environ[k] = os.path.join(T, v)
DB = os.environ["CHIP_CONTEXT_DB"]
c0 = sqlite3.connect(DB)
c0.executescript('''
CREATE TABLE facts (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL, source TEXT, confirmed INTEGER DEFAULT 0,
  created_at TEXT, updated_at TEXT, status TEXT DEFAULT 'active', superseded_by INTEGER, valid_until TEXT,
  user TEXT DEFAULT 'ada', valid_from TEXT);
CREATE VIRTUAL TABLE facts_fts USING fts5(content, content="facts", content_rowid="id", tokenize="porter");
CREATE TRIGGER facts_ai AFTER INSERT ON facts BEGIN INSERT INTO facts_fts(rowid, content) VALUES (new.id, new.content); END;
''')
FACTS = [("The example bull X7 is a Hereford cross born in spring.", "active", None),
         ("Who handles the books: the household accountant does the taxes.", "active", None),
         ("Zorblat Printing is the printer for the leaflet order.", "active", None),
         ("The flock no longer includes any ducks; they were sold.", "active", None),
         ("The flock includes twelve ducks.", "superseded", None),
         ("A delivery of fence posts is pending this week.", "active",
          (datetime.now() - timedelta(days=1)).isoformat()),
         ("Someone else's bull is a Hereford.", "active", None)]
for i, (t, st, until) in enumerate(FACTS, 1):
    c0.execute("INSERT INTO facts (content, confirmed, created_at, status, valid_until, user) VALUES (?,1,?,?,?,?)",
               (t, f"2026-01-{i:02d}", st, until, "other" if i == 7 else "ada"))
c0.commit()

from skills import memory_recall as mr  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:300]}")


SYN = {"duck": "ducks", "ducks": "ducks", "poultry": "ducks", "waterfowl": "ducks", "sold": "sold", "gone": "sold"}


def fake_embed(texts, kind="document", timeout=60):
    out = []
    for t in texts:
        v = np.zeros(64, dtype="float32")
        for w in t.lower().replace(":", " ").replace(".", " ").replace("?", " ").split():
            w = SYN.get(w, w)
            v[zlib.crc32(w.encode()) % 64] += 1.0
        out.append(v / (np.linalg.norm(v) + 1e-9))
    return np.vstack(out)

mr._embed = fake_embed
print("backfill and hybrid")
n = mr.backfill()
check("backfill embeds active facts only", n == 6, n)
out = mr.hybrid("do I still have waterfowl? are they gone?", "ada")
check("meaning finds a fact worded differently from the question",
      "no longer includes any ducks" in out, out)
check("a superseded version is never returned", "twelve ducks" not in out, out)
check("an expired fact is never returned",
      "fence posts" not in mr.hybrid("is a delivery of fence posts pending?", "ada"))
check("another user's facts are never returned", "Someone else" not in mr.hybrid("Hereford bull", "ada"))
check("a short token with a digit is searched (X7)", mr.hybrid("what breed is X7?", "ada").startswith(
    "The example bull X7"), mr.hybrid("what breed is X7?", "ada"))
check("question words don't drive the search; a name does",
      mr.hybrid("who is Zorblat?", "ada").startswith("Zorblat Printing"), mr.hybrid("who is Zorblat?", "ada"))


def broken(*a, **k):
    raise TimeoutError("embedding server down")

mr._embed = broken
check("embedding server down: keywords still answer", "Zorblat Printing" in mr.hybrid("Zorblat printer", "ada"))
mr._embed = fake_embed

print("the switch")
os.environ["CHIP_MEMORY_RETRIEVAL"] = "hybrid"
mr._mode_cache["t"] = 0
check("the switch is read from the environment / routing constants", mr.mode() == "hybrid")
os.environ["CHIP_MEMORY_RETRIEVAL"] = "fts"
mr._mode_cache["t"] = 0
check("…and defaults back to keywords", mr.mode() == "fts")

print("is a new fact already on record? (memory M3)")
mr.backfill()
c1 = sqlite3.connect(os.environ["CHIP_CONTEXT_DB"])
ids = dict((t, i) for i, t in c1.execute("SELECT id, content FROM facts WHERE user='ada'"))
c1.close()
zorb = next(i for t, i in ids.items() if t.startswith("Zorblat"))
cands = mr.candidates(["Zorblat Printing is the printer for the leaflet order now.", "Totally unrelated words qq."], "ada",
                      floor=0.3)
check("look-alikes come from the person's own active facts", any(c[0] == zorb for c in cands[0]), cands[0])
check("a fact with nothing like it gets no candidates", cands[1] == [], cands[1])
asked = []
def judge_model(verdicts):
    def call(prompt):
        asked.append(prompt)
        return {"verdicts": verdicts}
    return call
out = mr.check_new(["Zorblat Printing is the printer for the leaflet order now."], "ada",
                   model=judge_model([{"n": 1, "verdict": "same", "id": zorb}]))
check("same: the matched id and its text come back", out[0][1:3] == ("same", zorb) and out[0][3].startswith("Zorblat"),
      out)
check("the judge sees the new fact and the look-alike with its #id",
      "NEW 1: Zorblat Printing" in asked[-1] and f"#{zorb}:" in asked[-1], asked[-1][-300:])
out = mr.check_new(["Zorblat Printing is the printer for the leaflet order now."], "ada",
                   model=judge_model([{"n": 1, "verdict": "same", "id": 99999}]))
check("an id that wasn't shown is never taken: the fact counts as new", out[0][1:3] == ("new", 0), out)
n_before = len(asked)
out = mr.check_new(["Totally unrelated words qq."], "ada", model=judge_model([]))
check("no look-alikes: no model call, new", len(asked) == n_before and out[0][1] == "new", out)
def boom(prompt):
    raise RuntimeError("model down")
out = mr.check_new(["Zorblat Printing is the printer for the leaflet order now."], "ada", model=boom)
check("a failed check marks every fact unchecked (callers save them)", out[0][1] == "unchecked", out)
mr._embed = broken
out = mr.check_new(["Zorblat Printing is the printer for the leaflet order now."], "ada", model=judge_model([]))
check("embedding server down: unchecked too", out[0][1] == "unchecked", out)
mr._embed = fake_embed

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
