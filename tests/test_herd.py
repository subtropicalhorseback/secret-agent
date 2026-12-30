"""The herd book (Phase 4, 3 Dec 2026): store checks, tools, memory-page
ownership and the seed proposal.

Standalone, no pytest, no network: temp stores, invented animals, the seed
model and the embedder stubbed. Exits non-zero on failure.
"""
import json
import os
import re
import sqlite3
import sys
import tempfile
import zlib
from datetime import date, datetime

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="herd_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_CONTEXT_DB": "context.db", "CHIP_MEMORY_PAGES_DIR": "pages",
             "CHIP_MEMORY_REVIEW_DIR": "review", "CHIP_HERD_DB": "herd.db", "CHIP_HERD_SEED_DIR": "seed"}.items():
    os.environ[k] = os.path.join(T, v)

import chip_config  # noqa: E402
from skills import memory_pages as mp, memory_recall as mr, skill_loader  # noqa: E402
from skills.herd import seed, store, tools  # noqa: E402

TODAY = date(2026, 12, 3)
FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


def refused(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except store.HerdError as e:
        return str(e)
    return ""


def fake_embed(texts, kind="document", timeout=60):
    out = []
    for t in texts:
        v = np.zeros(64, dtype="float32")
        for w in t.lower().split():
            v[zlib.crc32(w.encode()) % 64] += 1.0
        out.append(v / (np.linalg.norm(v) + 1e-9))
    return np.vstack(out)


mr._embed = fake_embed

print("loader and empty book")
check("the loader finds the package; lookup and log for everyone (others' logs are drafts), no 'outside' writes",
      "herd" in skill_loader.candidates() and not any(t.get("write") for t in tools.CHIP_TOOLS)
      and {t["name"] for t in tools.CHIP_TOOLS if t.get("any_user")} == {"herd_lookup", "herd_log"}
      and {t["name"] for t in tools.CHIP_TOOLS} == {"herd_lookup", "herd_log", "herd_add", "herd_update"})
r = tools.run("herd_lookup", {"tag": "7"})
check("an empty book says so (answer from memory and say it) and a read never creates the DB",
      r == store.EMPTY and not os.path.exists(os.environ["CHIP_HERD_DB"]) and not store.has_animals(), r)

print("store: every write checked")
c = store.connect()
store.add_animal(c, {"tag": "#7", "name": "Clover", "species": "cow", "sex": "heifer", "birth": "2025-03"}, "t", TODAY)
store.add_animal(c, {"tag": "b9", "species": "cattle", "sex": "bull", "birth": "2025-05-04"}, "t", TODAY)
c.commit()
check("tags are normalised (#7 -> 7, b9 -> B9) and species aliases resolve",
      store.get(c, "7")["species"] == "cattle" and store.get(c, "B9") is not None)
check("a tag already in the book is refused", "already in the herd book" in
      refused(store.add_animal, c, {"tag": "tag 7", "species": "cattle"}, "t", TODAY))
check("an unknown tag is refused", "No animal with tag 44" in
      refused(store.log_event, c, {"tag": "44", "date": "2026-12-01", "kind": "note", "note": "x"}, "t", TODAY))
check("a future date is refused", "in the future" in
      refused(store.log_event, c, {"tag": "7", "date": "2026-12-04", "kind": "note", "note": "x"}, "t", TODAY))
check("a date that isn't real, or isn't YYYY-MM-DD, is refused",
      "not a real date" in refused(store.log_event, c, {"tag": "7", "date": "2026-02-30", "kind": "note",
                                                        "note": "x"}, "t", TODAY)
      and "YYYY-MM-DD" in refused(store.log_event, c, {"tag": "7", "date": "20261201", "kind": "note",
                                                       "note": "x"}, "t", TODAY))
check("an event before the animal's birth is refused", "before tag 7 was born" in
      refused(store.log_event, c, {"tag": "7", "date": "2025-02-10", "kind": "note", "note": "x"}, "t", TODAY))
check("a weight needs a number and lb or kg", "unit" in
      refused(store.log_event, c, {"tag": "7", "date": "2026-12-01", "kind": "weight", "value": 800}, "t", TODAY)
      and "number" in refused(store.log_event, c, {"tag": "7", "date": "2026-12-01", "kind": "weight",
                                                   "value": "about 800", "unit": "lb"}, "t", TODAY))
check("a treatment needs product and dose", "dose" in
      refused(store.log_event, c, {"tag": "B9", "date": "2026-12-01", "kind": "treatment",
                                   "product": "ExampleWormer"}, "t", TODAY))
store.log_event(c, {"tag": "7", "date": "2026-12-01", "kind": "weight", "value": "812", "unit": "lbs",
                    "note": "scale"}, "t", TODAY)
store.log_event(c, {"tag": "B9", "date": "2026-11-30", "kind": "sale", "value": 2400}, "t", TODAY)
c.commit()
check("a sale sets the animal sold", store.get(c, "B9")["status"] == "sold")
check("after a sale: a second sale and a later weight are refused, a note is not",
      "already sold" in refused(store.log_event, c, {"tag": "B9", "date": "2026-12-01", "kind": "sale"}, "t", TODAY)
      and "only a note" in refused(store.log_event, c, {"tag": "B9", "date": "2026-12-01", "kind": "weight",
                                                        "value": 900, "unit": "lb"}, "t", TODAY)
      and not refused(store.log_event, c, {"tag": "B9", "date": "2026-12-02", "kind": "note", "note": "buyer paid"},
                      "t", TODAY))
store.update_animal(c, "7", {"name": "Clover Two", "new_tag": "17"}, "t", TODAY)
c.commit()
hist = [e["note"] for e in c.execute("SELECT note FROM events WHERE tag='17'")]
check("an update re-tags the history and leaves a dated note of what changed",
      store.get(c, "7") is None and len(hist) == 2 and any("tag 7 -> 17" in h and "Clover Two" in h for h in hist), hist)
check("a sale or death can't be set through an update", "herd_log" in
      refused(store.update_animal, c, "17", {"status": "dead"}, "t", TODAY))
c.close()

print("lookup and tools")
look = tools.run("herd_lookup", {"name": "clover two"}, today=TODAY)
check("lookup by name gives the record, the latest weight and the history, plain text",
      "Tag 17" in look and "812 lb on 2026-12-01" in look and "History" in look and "**" not in look, look)
roster = tools.run("herd_lookup", {"sex": "female"}, today=TODAY)
check("the roster filters (active by default; female covers heifers)",
      "1 animal" in roster and "tag 17" in roster and "B9" not in roster, roster)
evs = tools.run("herd_lookup", {"kind": "sale", "status": "all"}, today=TODAY)
check("events across the herd by kind", "tag B9" in evs and "sale 2400 USD" in evs, evs)
tools.WRITES_OK = lambda: False
r = tools.run("herd_log", {"tag": "17", "date": "2026-12-02", "kind": "note", "note": "x"}, today=TODAY)
check("writes are refused outside the user's own untainted Signal turn", r == tools.REFUSED, r)
tools.WRITES_OK = lambda: True
r1 = tools.run("herd_log", {"tag": "17", "date": "2026-12-02", "kind": "treatment", "product": "ExampleWormer",
                            "dose": "10 ml"}, sender=chip_config.ADMIN_PHONE, today=TODAY)
r2 = tools.run("herd_log", {"tag": "17", "date": "2026-12-02", "kind": "treatment", "product": "ExampleWormer"},
               sender=chip_config.ADMIN_PHONE, today=TODAY)
check("a write says Logged, a refused one says Not saved with its one-line reason",
      r1.startswith("Logged") and r2.startswith("Not saved:") and "dose" in r2 and "\n" not in r2, (r1, r2))

print("memory page: the herd book owns per-animal records")
c0 = sqlite3.connect(os.environ["CHIP_CONTEXT_DB"])
c0.executescript('''
CREATE TABLE facts (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL, source TEXT, confirmed INTEGER DEFAULT 0,
  created_at TEXT, updated_at TEXT, status TEXT DEFAULT 'active', superseded_by INTEGER, valid_until TEXT,
  user TEXT DEFAULT 'u1', valid_from TEXT);
CREATE VIRTUAL TABLE facts_fts USING fts5(content, content="facts", content_rowid="id", tokenize="porter");
CREATE TRIGGER facts_ai AFTER INSERT ON facts BEGIN INSERT INTO facts_fts(rowid, content) VALUES (new.id, new.content); END;
''')
now = datetime.now().isoformat(timespec="seconds")
PAGE = """# Herd example

## Animals now
- Heifer #17 (Clover Two) runs with the main group. {{2026-11-01 · 1}}
"""
os.makedirs(os.path.join(os.environ["CHIP_MEMORY_PAGES_DIR"], "u1"))
open(os.path.join(os.environ["CHIP_MEMORY_PAGES_DIR"], "u1", "H.md"), "w").write(PAGE)
json.dump({"pages": {"H": {"title": "Herd example", "built_at": "2026-06-01T00:00:00"}}},
          open(os.path.join(os.environ["CHIP_MEMORY_PAGES_DIR"], "u1", "meta.json"), "w"))
c0.execute("INSERT INTO facts (id, content, confirmed, created_at, user) VALUES (1, 'Heifer 17 runs with the main "
           "group.', 1, '2026-05-01T00:00:00', 'u1')")
c0.execute("INSERT INTO facts (id, content, confirmed, created_at, user) VALUES (2, 'Heifer #17 was treated with "
           "ExampleWormer, 10 ml.', 1, ?, 'u1')", (now,))
c0.execute("INSERT INTO facts (id, content, confirmed, created_at, user) VALUES (3, 'Heifer #17 will be weighed "
           "next week.', 1, ?, 'u1')", (now,))
c0.execute("INSERT INTO facts (id, content, confirmed, created_at, user) VALUES (4, 'Heifer #44 was treated with "
           "ExampleWormer, 5 ml.', 1, ?, 'u1')", (now,))
c0.commit()
mp.index("u1", embed=fake_embed)
PROMPTS = []


def page_model(prompt):
    PROMPTS.append(prompt)
    return {"ops": [{"op": "add", "line": 4, "text": f"- New fact {i}. {{{{2026-12-03 · {i}}}}}"}
                    for i in re.findall(r"NEW #(\d+)", prompt)]}


r = mp.consolidate("u1", call=page_model, embed=fake_embed)
sent = set(re.findall(r"NEW #(\d+)", PROMPTS[0])) if PROMPTS else set()
check("a past per-animal record the book holds stays off the page; a plan and an animal not in the book still go on",
      sent == {"3", "4"} and r.get("herd_book") == [2] and not r["failed"], (sent, r))
check("…and the page keeps every narrative line it had", "runs with the main group" in mp.pages("u1")["H"])
check("an empty or missing book owns nothing", store.owned_facts([(2, now[:10], "Heifer #17 was treated with "
                                                                    "ExampleWormer, 10 ml.")],
                                                                path=os.path.join(T, "none.db")) == set())

print("seed: a proposal, checked by code, applied once")
SEED_PAGE = """# Herd example

## Animals now
- Three head as of 1 Nov 2026: heifers #7 (Clover) and #8; bull B9. {{2026-11-01 · 21, 22}}
- Birth dates: #7 and #8 born March 2025; B9 born 4 May 2025. {{2026-11-02 · 23}}
- Heifer #8 arrived 10 Oct 2026 from the example breeder. {{2026-10-10 · 24}}
- Steer #5 is the quiet one. {{2026-10-11 · 25}}
- Nothing weighed; estimates: #7 ~800 lb on 20 Nov 2026. {{2026-11-20 · 26}}
- B9 was treated with ExampleWormer on 12 Nov 2026. {{2026-11-12 · 27}}
- Plan: B9 goes out 1 Mar 2027. {{2026-11-13 · 28}}
- Names in use: Clover, Daisy. {{2026-11-14 · 29}}
"""


def A(tag, name="", birth="", sex="heifer", ev=()):
    return {"tag": tag, "name": name, "species": "cattle", "breed": "", "sex": sex, "birth": birth, "dam": "",
            "sire": "", "tag_colour": "", "status": "active", "notes": "", "evidence": list(ev)}


def E(d, tag, kind, ev, value="", unit="", product="", dose="", note="x"):
    return {"date": d, "tag": tag, "kind": kind, "value": value, "unit": unit, "product": product, "dose": dose,
            "note": note, "evidence": [ev]}


STUB = {"animals": [A("7", "Clover", "2025-03", ev=["heifers #7 (Clover) and #8", "#7 and #8 born March 2025"]),
                    A("8", "", "2025-03", ev=["heifers #7 (Clover) and #8", "#7 and #8 born March 2025"]),
                    A("B9", "", "2025-05-04", "bull", ev=["#8; bull B9", "B9 born 4 May 2025"]),
                    A("5", "Daisy", sex="steer", ev=["Steer #5 is the quiet one", "Names in use: Clover, Daisy"]),
                    A("10", ev=["Heifer #10 calved on 2 Nov 2026"])],
        "events": [E("2026-10-10", "8", "move", "Heifer #8 arrived 10 Oct 2026 from the example breeder"),
                   E("2026-11-20", "7", "weight", "#7 ~800 lb on 20 Nov 2026", value="800", unit="lb"),
                   E("2026-11-12", "B9", "treatment", "B9 was treated with ExampleWormer on 12 Nov 2026",
                     product="ExampleWormer"),
                   E("2027-03-01", "B9", "breeding", "B9 goes out 1 Mar 2027"),
                   E("2026-11-05", "7", "move", "heifers #7 (Clover) and #8")],
        "not_seeded": [{"what": "the flock", "why": "no individual tags"}],
        "doubts": ["Which tag is Daisy?"]}
prop = seed.propose(json_call=lambda p: STUB, today=TODAY, page=("u1", "H", "Herd example", "2026-12-03T02:40:09",
                                                                  SEED_PAGE))
why = {r["item"]: r["reason"] for r in prop["rejected"]}
check("accepted items carry the fact ids of the page lines they quote",
      [a["tag"] for a in prop["animals"]] == ["7", "8", "B9"] and prop["animals"][0]["fact_ids"] == [21, 22, 23]
      and len(prop["events"]) == 1 and prop["events"][0]["fact_ids"] == [24], prop["animals"])
check("code rejects: an untied name, a quote not on the page, an estimate as a weight, a treatment without a dose, "
      "a future date, a date not in the quote",
      "isn't tied to tag 5" in why.get("animal tag 5", "") and "not found on the page" in why.get("animal tag 10", "")
      and "estimate" in why.get("event 2026-11-20 tag 7 weight", "")
      and "dose" in why.get("event 2026-11-12 tag B9 treatment", "")
      and "future" in why.get("event 2027-03-01 tag B9 breeding", "")
      and "both tag 7 and 2026-11-05" in why.get("event 2026-11-05 tag 7 move", ""), why)
txt = open(os.path.join(os.environ["CHIP_HERD_SEED_DIR"], "seed_proposal.txt")).read()
check("the proposal and a readable summary are saved; nothing is loaded",
      os.path.exists(seed.proposal_path()) and "QUESTIONS FOR THE ADMIN" in txt and "REJECTED BY CODE" in txt
      and "**" not in txt and not os.path.exists(os.path.join(T, "seeded.db")), txt[:300])
os.environ["CHIP_HERD_DB"] = os.path.join(T, "seeded.db")
res = seed.apply(today=TODAY)
c = store.connect()
page_now = mp.pages("u1")["H"]
check("apply loads the proposal once, as the seed, and the herd page points at the herd book",
      "3 animals, 1 events" in res and c.execute("SELECT count(*) FROM events WHERE source LIKE 'seed:%'").fetchone()[0]
      == 1 and seed.POINTER_HEAD in page_now and "runs with the main group" in page_now
      and "already applied" in seed.apply(today=TODAY), (res, page_now[:200]))
c.close()
from skills.herd import tools as htools  # noqa: E402
check("the herd tools show once the book has animals", htools.chip_available() is True)
os.environ["CHIP_HERD_DB"] = os.path.join(tempfile.mkdtemp(prefix="herd_empty_"), "none.db")
check("a missing book hides them (no early herd_add colliding with the seed)",
      htools.chip_available() is False)

# 4 Dec 2026: four herd_log calls in one round opened the book at once on the first write
# after drafts.first_line shipped; three died on "duplicate column name". Same race, on purpose.
import sqlite3 as _sq, threading as _th  # noqa: E402
_errs = []
for _i in range(6):
    _p = os.path.join(T, f"race_{_i}.db")
    _c = _sq.connect(_p)
    _c.executescript(store.SCHEMA.replace("  first_line TEXT NOT NULL DEFAULT '',\n", ""))
    _c.close()
    _bar = _th.Barrier(4)
    def _open(p=_p, bar=_bar):
        bar.wait()
        try:
            store.connect(p).close()
        except Exception as e:
            _errs.append(f"{type(e).__name__}: {e}")
    _ts = [_th.Thread(target=_open) for _ in range(4)]
    [t.start() for t in _ts]
    [t.join() for t in _ts]
    _cols = {r[1] for r in _sq.connect(_p).execute("PRAGMA table_info(drafts)")}
    if "first_line" not in _cols:
        _errs.append(f"race_{_i}: no first_line")
check("four connections adding drafts.first_line at once all open the book (the column once)",
      not _errs, _errs[:3])

_hl = next(t for t in tools.CHIP_TOOLS if t["name"] == "herd_log")["description"]
check("herd_log logs only what has happened: a 'might' or a yes to Chip's own idea is a plan (6 Dec)",
      "ONLY WHAT HAS HAPPENED" in _hl and "'Might'" in _hl and "a yes to your own suggestion is a plan" in _hl
      and "Only the animals they named" in _hl, _hl)

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
