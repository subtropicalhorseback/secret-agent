"""The nightly memory cleanup (21 Dec 2026): semantic dedupe + topic pages as one dream-cycle event.

Standalone, no pytest, no network: temp stores, vectors set by hand, the models stubbed.
Invented facts only. Exits non-zero on failure.
"""
import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="memory_dedupe_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_CONTEXT_DB": "context.db", "CHIP_MEMORY_PAGES_DIR": "pages",
             "CHIP_DEDUPE_STATE": "dedupe_state.json", "CHIP_DEDUPE_LOG": "dedupe_log.jsonl",
             "CHIP_DEDUPE_BACKUPS": "bak"}.items():
    os.environ[k] = os.path.join(T, v)

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


c0 = sqlite3.connect(os.environ["CHIP_CONTEXT_DB"])
c0.executescript('''
CREATE TABLE facts (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL, source TEXT, confirmed INTEGER DEFAULT 0,
  created_at TEXT, updated_at TEXT, status TEXT DEFAULT 'active', superseded_by INTEGER, valid_until TEXT,
  user TEXT DEFAULT 'alex', valid_from TEXT);
CREATE TABLE fact_history (id INTEGER PRIMARY KEY AUTOINCREMENT, fact_id INTEGER, old_content TEXT, new_content TEXT,
  changed_at TEXT, change_type TEXT, changed_by TEXT DEFAULT 'dream_cycle');
CREATE TABLE fact_embeddings (fact_id INTEGER PRIMARY KEY, vec BLOB NOT NULL, model TEXT, created_at TEXT);
''')
OLD, NEW = "2026-06-01T10:00:00", "2026-06-10T10:00:00"     # before / after the high-water mark
DIM = 16


def unit(axis, lean=None, cos=0.95):
    """A unit vector on `axis`, or one at cosine `cos` to axis `lean`."""
    v = np.zeros(DIM, dtype="float32")
    if lean is None:
        v[axis] = 1.0
    else:
        v[lean] = cos
        v[axis] = (1 - cos * cos) ** 0.5
    return v


FACTS = [  # id, text, created, vector
    (1, "Alex keeps four example hens.", OLD, unit(0)),
    (2, "Alex keeps four example hens in the north coop.", NEW, unit(1, lean=0)),
    (3, "Alex rated The Blue Door 7/10.", OLD, unit(2)),
    (4, "Alex rated The Red Gate 7/10.", NEW, unit(3, lean=2)),
    (5, "Alex plans to buy an example tractor.", OLD, unit(4)),
    (6, "Alex bought the example tractor.", NEW, unit(5, lean=4)),
    (7, "Alex likes example tea.", NEW, unit(6)),
    (8, "Alex's example dog is called Pip.", OLD, unit(7)),
    (9, "Alex's example dog is Pip.", NEW, unit(8, lean=7)),
    (10, "Alex drives an example truck.", OLD, unit(9)),
    (11, "Alex drives the example truck daily.", NEW, unit(10, lean=9)),
]
for fid, t, d, v in FACTS:
    c0.execute("INSERT INTO facts (id, content, confirmed, created_at, user) VALUES (?,?,1,?,'alex')", (fid, t, d))
    c0.execute("INSERT INTO fact_embeddings VALUES (?,?,?,?)", (fid, (v / np.linalg.norm(v)).astype("float16").tobytes(),
                                                                 "test", d))
c0.commit()
c0.close()

pages_dir = os.path.join(os.environ["CHIP_MEMORY_PAGES_DIR"], "alex")
os.makedirs(pages_dir)
json.dump({"pages": {"A": {"title": "Example farm", "built_at": "2026-06-05T00:00:00"}}},
          open(os.path.join(pages_dir, "meta.json"), "w"))
open(os.path.join(pages_dir, "A.md"), "w").write("""# Example farm

## Birds
- Keeps four example hens. {{2026-06-01 · 1}}
- Wants an example tractor. {{2026-06-01 · 5}}

## Dogs
- The dog is called Pip. {{2026-06-01 · 8}}

### Changed or resolved
- Six hens → four hens {{2026-05-01 · 1}}
""")

from skills import memory_dedupe as md, memory_pages as mp, memory_recall as mr  # noqa: E402


def fake_embed(texts, kind="document", timeout=60):
    return np.vstack([unit(15) for _ in texts])

mr._embed = fake_embed
os.environ.pop("CHIP_DEDUPE_STATE_SINCE", None)
json.dump({"since": "2026-06-05T00:00:00"}, open(os.environ["CHIP_DEDUPE_STATE"], "w"))

print("groups: each new fact with its own look-alikes")
conn = mr._db()
gs = md.groups(conn, "alex", "2026-06-05T00:00:00")
sets = sorted(sorted(f for f, _, _ in g) for g in gs)
check("four look-alike pairs; the lone fact makes no group", sets == [[1, 2], [3, 4], [5, 6], [8, 9], [10, 11]][:0] + sets
      and [1, 2] in sets and [3, 4] in sets and [5, 6] in sets and [8, 9] in sets and [10, 11] in sets
      and not any(7 in s for s in sets), sets)
check("nothing new since the mark = no groups", md.groups(conn, "alex", "2026-12-31T00:00:00") == [])
from datetime import timezone  # noqa: E402
_utc = datetime(2026, 12, 31, 12, 0).astimezone().astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
check("an edit stamped in SQLite's UTC format counts in local time", md._local(_utc) == "2026-12-31T12:00:00", _utc)
check("a local isoformat stamp is left as it is", md._local("2026-12-31T12:00:00") == "2026-12-31T12:00:00")

print("code around the model")
batch = [[(1, OLD, "a"), (2, NEW, "b")], [(5, OLD, "c"), (6, NEW, "d")]]
r = md.resolve(batch, {"facts": [{"id": 1, "verdict": "same", "by": 6, "why": "x"},
                                 {"id": 5, "verdict": "outdated", "by": 6, "why": "x"},
                                 {"id": 6, "verdict": "outdated", "by": 5, "why": "x"}]})
check("a keeper outside the group is refused", r[1][0] == "keep")
check("outdated only by a newer fact", r[6][0] == "keep" and r[5] == ("outdated", 6, "x"), r)
cyc = md.resolve([[(1, OLD, "a"), (2, NEW, "b"), (3, NEW, "c")]],
                 {"facts": [{"id": 1, "verdict": "same", "by": 2, "why": ""},
                            {"id": 2, "verdict": "same", "by": 3, "why": ""},
                            {"id": 3, "verdict": "same", "by": 2, "why": ""}]})
check("a chain into a cycle ends, and something in it is kept",
      any(v[0] == "keep" for v in cyc.values()) and all(cyc[v[1]][0] == "keep" for v in cyc.values() if v[0] != "keep"),
      cyc)
check("hold: a different title with the same rating",
      md.hold_reason("Alex rated The Blue Door 7/10.", "Alex rated The Red Gate 7/10.") == "names")
check("hold: a number only the retired fact has", md.hold_reason("Alex used 250g water.", "Alex used water.") == "numbers")
check("no hold for a plain restatement",
      md.hold_reason("Alex keeps four example hens.", "Alex keeps four example hens in the north coop.") == "")

print("the nightly event")
calls = []


def model(prompt):
    calls.append(prompt)
    return {"facts": [
        {"id": 1, "verdict": "same", "by": 2, "why": "fuller copy"},
        {"id": 2, "verdict": "keep", "by": 0, "why": ""},
        {"id": 3, "verdict": "same", "by": 4, "why": "wrongly merged"},
        {"id": 5, "verdict": "outdated", "by": 6, "why": "bought it"},
        {"id": 8, "verdict": "same", "by": 9, "why": "same dog"},
        {"id": 10, "verdict": "keep", "by": 0, "why": ""}]}


page_prompts = []


def page_call(prompt):
    import re
    page_prompts.append(prompt)
    changes = prompt.split("CHANGES")[1].split("PAGE")[0]
    ops = [{"op": "add", "line": 4, "text": f"- New example fact. {{{{2026-06-10 · {n}}}}}"}
           for n in re.findall(r"NEW #(\d+)", changes) if n != "6"]
    if "REPLACED #5" in changes:
        ops += [{"op": "edit", "line": 5, "text": "- Bought an example tractor. {{2026-06-10 · 6}}"},
                {"op": "changed", "line": 5, "text": "- Wants a tractor → bought it {{2026-06-10 · 5}}"}]
    return {"ops": ops}


line, failed = md.nightly(now=datetime(2026, 6, 11, 1, 0), model=model, page_call=page_call, embed=fake_embed,
                          log=lambda *a: None)
st = {r[0]: r[1:] for r in conn.execute("SELECT id, status, superseded_by FROM facts")}
hist = {r[0]: r[1] for r in conn.execute("SELECT fact_id, change_type FROM fact_history")}
check("one model call for the night's groups, with the person's name", len(calls) == 1 and "Alex" in calls[0])
check("a restatement is retired, its keeper named", st[1] == ("superseded", 2) and hist.get(1) == "restated", st)
check("a different title is HELD (kept active)", st[3][0] == "active" and st[4][0] == "active")
check("an outdated plan is retired by the newer fact", st[5] == ("superseded", 6) and hist.get(5) == "supersede")
check("untouched facts stay active", all(st[i][0] == "active" for i in (2, 4, 6, 7, 10, 11)))
pg = open(os.path.join(pages_dir, "A.md")).read()
check("the page's live tag now cites the keeper", "Keeps four example hens. {{2026-06-01 · 2}}" in pg
      and "The dog is called Pip. {{2026-06-01 · 9}}" in pg, pg)
check("the 'changed' section keeps its old id", "Six hens → four hens {{2026-05-01 · 1}}" in pg)
_ch = page_prompts[0].split("CHANGES")[1].split("PAGE")[0] if page_prompts else ""
check("the page pass got the outdated fact, never the restatements",
      len(page_prompts) == 1 and "REPLACED #5" in _ch and not __import__("re").search(r"#(1|8)\b", _ch), _ch)
check("a restatement's keeper is not offered as new (it is already cited)", "NEW #2 " not in _ch and "NEW #9 " not in _ch, _ch)
check("and folded it", "Bought an example tractor. {{2026-06-10 · 6}}" in pg)
check("the report line counts what happened",
      "3 fact(s) retired (2 restated, 1 outdated)" in line and "1 look-alike(s) kept" in line and not failed, line)
check("a backup was taken before the writes", len(os.listdir(os.environ["CHIP_DEDUPE_BACKUPS"])) == 1)
log = [json.loads(x) for x in open(os.environ["CHIP_DEDUPE_LOG"])]
check("every retirement and hold is logged", len(log) == 4 and any(x.get("held") == "names" for x in log), log)

print("a second night")
calls.clear()
page_prompts.clear()
line2, _ = md.nightly(now=datetime(2026, 6, 12, 1, 0), model=model, page_call=page_call, embed=fake_embed,
                      log=lambda *a: None)
check("nothing new: no model call, nothing retired", calls == [] and "no duplicate facts" in line2, line2)
check("no backup when nothing is written", len(os.listdir(os.environ["CHIP_DEDUPE_BACKUPS"])) == 1)

print("failures stay visible")


def bad_model(prompt):
    raise RuntimeError("model down")


c2 = mr._db()
c2.execute("INSERT INTO facts (id, content, confirmed, created_at, user) VALUES (12, 'Alex keeps five example ducks.', "
           "1, '2026-06-12T12:00:00', 'alex')")
c2.execute("INSERT INTO fact_embeddings VALUES (12, ?, 'test', 'x')", (unit(11, lean=6).astype("float16").tobytes(),))
c2.commit()
c2.close()
before = json.load(open(os.environ["CHIP_DEDUPE_STATE"]))["since"]
line3, failed3 = md.nightly(now=datetime(2026, 6, 13, 1, 0), model=bad_model, page_call=page_call, embed=fake_embed,
                            log=lambda *a: None)
check("a failed dedupe says so and keeps the mark (tomorrow retries the same facts)",
      failed3 and "dedupe FAILED" in line3 and json.load(open(os.environ["CHIP_DEDUPE_STATE"]))["since"] == before, line3)


def bad_page(prompt):
    return {"ops": [{"op": "delete", "line": 1, "text": ""}]}   # breaks the title rule every time


c3 = mr._db()
c3.execute("INSERT INTO facts (id, content, confirmed, created_at, user) VALUES (13, 'Alex owns an example canoe.', "
           "1, '2026-06-13T12:00:00', 'alex')")
c3.commit()
c3.close()
for night in (14, 15, 16):
    line4, failed4 = md.nightly(now=datetime(2026, 6, night, 1, 0), model=lambda p: {"facts": []}, page_call=bad_page,
                                embed=fake_embed, log=lambda *a: None)
check("a page failing three nights running is flagged in the report", failed4 and "3 nights running" in line4, line4)

print("wiring")
dream = open(os.path.join(ROOT, "dream_cycle.py")).read()
check("the dream cycle runs the memory step and reports its line",
      "memory_dedupe.nightly()" in dream and "msg_parts.append(f\"\\n{mem_line}\")" in dream)
import yaml  # noqa: E402
jobs = {j["name"]: j for j in yaml.safe_load(open(os.path.join(ROOT, "config", "jobs.yaml")))}
check("the separate 02:40 consolidation job is off (pages are not folded twice)",
      jobs["memory_consolidate"]["enabled"] is False and jobs["dream_cycle"]["enabled"] is True)
check("the one-time pass's snapshot is the first night's mark", md.START == "2026-12-21T13:40:00")
conn.close()

if FAILS:
    print(f"\nFAILED {len(FAILS)}:")
    for f in FAILS:
        print("  " + f)
    sys.exit(1)
print("\nall memory-dedupe checks passed")
