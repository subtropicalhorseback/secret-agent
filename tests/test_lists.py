"""The shared wine list and media catalog, and the move out of memory facts (27 Dec 2026).

The adults share a wine list, palate notes and a media catalog, and who entered what is tracked;
opinions on one item are shared and also separable by who wrote them. Checks, with an INVENTED household
(Ada and Rosa share the lists; Tim is a child; Zed is an adult the lists don't serve) and invented wines:

  wine list: add / duplicate refused / stock events / edit by either / notes own-only / compare
  says "hasn't said" / remove refused while the other's notes are on it / the gate (own turn, a
  tainted turn's single add-note-stock, nothing else) / visibility / the per-message block
  media: shared columns added in place, titles grouped (case, article, TV season, remakes split),
  shared edit across a title, own-row rating and removal, compare, every reader skips removed rows
  migration: stage 1 from an invented inventory fact (model stubbed, code checks), applied once,
  facts archived; stage 2 labels, form (notes ticked, mixed unticked), ticks applied verbatim
  plumbing: core tools, recorded actions, the memory and thread-writer lines, provenance's
  allow_tainted

Standalone, no pytest, no network. Exits non-zero on failure.
"""
import json
import os
import sqlite3
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="lists_test_")
USERS_FILE = os.path.join(T, "users.json")
ADA, ROSA, TIM, ZED = "+15550000001", "+15550000002", "+15550000003", "+15550000004"
json.dump({"bot_number": "+15550000000", "users": {
    ADA: {"name": "Ada", "tier": "admin"}, ROSA: {"name": "Rosa", "tier": "admin"},
    TIM: {"name": "Tim", "tier": "user", "child": True}, ZED: {"name": "Zed", "tier": "admin"}}},
    open(USERS_FILE, "w"))
os.environ["CHIP_USERS_FILE"] = USERS_FILE
CFG = os.path.join(T, "lists.yaml")
open(CFG, "w").write("people: [ada, rosa]\n")
os.environ["CHIP_LISTS_CONFIG"] = CFG
os.environ["CHIP_LISTS_DB"] = os.path.join(T, "lists.db")
os.environ["CHIP_MEDIA_DB"] = os.path.join(T, "media.db")
os.environ["CHIP_CONTEXT_DB"] = os.path.join(T, "context.db")
os.environ["CHIP_LISTS_MIGRATE_DIR"] = os.path.join(T, "migrate")
os.environ["CHIP_FORMS_DB"] = os.path.join(T, "forms.db")

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:500]}")


# the media table as the real catalog has it (structure only)
mcon = sqlite3.connect(os.environ["CHIP_MEDIA_DB"])
mcon.executescript("""
CREATE TABLE media_reviews (id INTEGER PRIMARY KEY AUTOINCREMENT, user TEXT NOT NULL,
  media_type TEXT NOT NULL CHECK(media_type IN ('book','movie','tv')), title TEXT NOT NULL, creator TEXT,
  rating REAL CHECK(rating >= 0 AND rating <= 10), notes TEXT, genre TEXT, year_released INTEGER, season TEXT,
  date_reviewed TEXT, source TEXT DEFAULT 'manual', created_at TEXT DEFAULT (datetime('now')));
CREATE VIRTUAL TABLE media_reviews_fts USING fts5(title, creator, notes, genre, content='media_reviews', content_rowid='id');
CREATE TRIGGER mr_ai AFTER INSERT ON media_reviews BEGIN
  INSERT INTO media_reviews_fts(rowid, title, creator, notes, genre) VALUES (new.id, new.title, new.creator, new.notes, new.genre); END;
CREATE TRIGGER mr_au AFTER UPDATE ON media_reviews BEGIN
  INSERT INTO media_reviews_fts(media_reviews_fts, rowid, title, creator, notes, genre) VALUES ('delete', old.id, old.title, old.creator, old.notes, old.genre);
  INSERT INTO media_reviews_fts(rowid, title, creator, notes, genre) VALUES (new.id, new.title, new.creator, new.notes, new.genre); END;
""")
for row in [("rosa", "book", "The Glass Orchard", "M. Penrose", 8, "lovely", 2019, None),
            ("ada", "book", "glass orchard", "M. Penrose", 5, None, None, None),
            ("rosa", "tv", "Harbour Lights", None, 7, None, None, "1"),
            ("rosa", "tv", "Harbour Lights", None, 9, None, None, "2"),
            ("rosa", "movie", "Night Ferry", "A. Lund", 6, None, 1962, None),
            ("ada", "movie", "Night Ferry", "B. Okafor", 8, None, 2021, None),
            ("rosa", "book", "Salt Roads", "K. Ilves", 9, None, None, None)]:
    mcon.execute("INSERT INTO media_reviews (user, media_type, title, creator, rating, notes, year_released, season) "
                 "VALUES (?,?,?,?,?,?,?,?)", row)
mcon.commit()
mcon.close()

import chip_config  # noqa: E402
from skills import wine_list as W  # noqa: E402
from skills import media_list as ML  # noqa: E402
from skills import media_review as MR  # noqa: E402
from skills import lists_migrate as LM  # noqa: E402

STATE = {"v": "ok", "turn": 1}
W.GATE_STATE = lambda: STATE["v"]
W._turn_id = lambda: STATE["turn"]


def run(a, who=ADA):
    return W.run("wine_list", a, who)


print("who")
check("the config's people", W.people() == ["ada", "rosa"])
check("person_of: the two adults, not the child or another adult",
      (W.person_of(ADA), W.person_of(ROSA), W.person_of(TIM), W.person_of(ZED)) == ("ada", "rosa", "", ""))
check("the child is refused by the handler", "adults only" in run({"action": "on_hand"}, TIM))
check("so is an adult the lists don't serve", "adults only" in run({"action": "on_hand"}, ZED))

print("adding and stock")
r = run({"action": "add", "producer": "Zephyr Ridge", "name": "Cabernet", "vintage": 2019, "colour": "red",
         "bottles": 2, "words": "add the zephyr cab, two bottles"})
check("added with who entered it", r.startswith("Added C1 Zephyr Ridge Cabernet 2019 (red): ×2") and "Ada" in r, r)
check("a duplicate is refused and points at stock", "already on the list as C1" in
      run({"action": "add", "producer": "zephyr ridge", "name": "cabernet", "vintage": 2019}), "dup")
run({"action": "add", "producer": "Moraine Cellars", "name": "Riesling", "colour": "white"}, ROSA)
run({"action": "add", "producer": "Old Quarry", "vintage": 2016, "unconfirmed": True})
r = run({"action": "stock", "wine": "zephyr", "event": "drank", "words": "we drank the zephyr"}, ROSA)
check("Rosa drinks Ada's bottle: a stock change by her", "1 drunk" in r and "×1" in r and "Rosa" in r, r)
r = run({"action": "stock", "wine": "C1", "event": "opened"})
check("opened moves a bottle", "1 opened" in r and "none" not in r, r)
r = run({"action": "stock", "wine": "C1", "event": "drank"})
check("drank finishes the opened bottle first", "none on hand" in r, r)
check("drinking past zero is refused", "fix the count" in run({"action": "stock", "wine": "C1", "event": "drank"}))
check("bought adds bottles", "×3" in run({"action": "stock", "wine": "C1", "event": "bought", "bottles": 3}))
check("count sets them", "×2" in run({"action": "stock", "wine": "C1", "event": "count", "bottles": 2}))
r = run({"action": "stock", "wine": "Old Quarry", "event": "confirm"}, ROSA)
check("confirm clears unconfirmed", "unconfirmed" not in r and "confirmed" in r.lower(), r)
c = W.connect()
w = c.execute("SELECT * FROM wines WHERE id=1").fetchone()
check("changed_by follows the last change", w["changed_by"] == "ada" and w["entered_by"] == "ada")
ch = c.execute("SELECT * FROM changes WHERE kind='wine' AND row=1 ORDER BY id").fetchall()
check("every change logged, with before and after", [x["action"] for x in ch] ==
      ["add", "drank", "opened", "drank", "bought", "count"] and all(x["after"] for x in ch), [x["action"] for x in ch])
check("...and their words", ch[1]["words"] == "we drank the zephyr" and ch[1]["person"] == "rosa")
c.close()

print("edits by either person")
r = run({"action": "edit", "wine": "C1", "region": "Hollow Valley", "words": "it's from hollow valley"}, ROSA)
check("Rosa fixes Ada's wine", "Changed region" in r and "Rosa" in r, r)
check("nothing to change says so", "Nothing to change" in run({"action": "edit", "wine": "C1", "region": "Hollow Valley"}))

print("notes: each person's own, the venn")
r = run({"action": "note", "wine": "C1", "note": "Big and dark, loved it with the brisket", "verdict": "likes",
         "rating": 8})
check("Ada's note on C1", r.startswith("Saved N1 Ada: likes, 8/10") and "C1" in r, r)
s = run({"action": "show", "wine": "C1"})
check("show: her note, and Rosa hasn't said", "N1 Ada" in s and "Rosa hasn't said." in s, s)
check("show: entered by and the stock history", "Entered by Ada" in s and "Stock:" in s and "drank" in s, s)
cmp = run({"action": "compare"})
check("compare: only Ada likes it, Rosa hasn't said", "Ada likes, Rosa hasn't said" in cmp and "C1" in cmp, cmp)
check("...and says missing means hasn't said", "haven't said" in cmp, cmp)
run({"action": "note", "wine": "C1", "note": "Too much oak for me", "verdict": "dislikes"}, ROSA)
cmp = run({"action": "compare"})
check("compare: they differ", "they differ" in cmp and "Rosa dislikes" in cmp, cmp)
check("Rosa can't change Ada's note", "only they change it" in
      run({"action": "change_note", "note_id": "N1", "note": "x"}, ROSA))
check("...or void it", "only they can take it back" in run({"action": "void_note", "note_id": "N1"}, ROSA))
r = run({"action": "change_note", "note_id": "N2", "note": "Too much oak, but the second glass was better",
         "verdict": "mixed"}, ROSA)
check("her own change replaces it", "N2 replaced by N3 Rosa: mixed" in r, r)
c = W.connect()
check("the old note is kept, void", c.execute("SELECT void, replaced_by FROM wine_notes WHERE id=2").fetchone()[:] == (1, 3))
c.close()
r = run({"action": "note", "general": True, "note": "Prefers cool-climate reds, nothing jammy"}, ROSA)
check("a palate note about no one wine", "(palate)" in r and "their palate notes" in r, r)
r = run({"action": "note", "on_note": "N1", "note": "Agree on the brisket", "verdict": "likes"}, ROSA)
check("a note answering another note sits on its wine", "(on N1)" in r and "C1" in r, r)
check("notes lists the palate notes", "cool-climate" in run({"action": "notes", "who": "rosa"}))

print("removing")
r = run({"action": "remove", "wine": "C1", "why": "duplicate"}, ROSA)
check("removal refused while it carries the other's notes", "carries Ada's notes" in r and "stock change" in r, r)
check("a removal needs a reason that isn't drinking", "stock change" in run({"action": "remove", "wine": "C2"}, ROSA))
r = run({"action": "remove", "wine": "C2", "why": "entered by mistake"}, ROSA)
check("her own entry with no other notes comes off", "Removed C2" in r, r)
check("gone from on_hand and find", "Moraine" not in run({"action": "on_hand"}) and
      "Moraine" not in run({"action": "find", "text": "moraine"}))
check("...but kept on record", "removed" in run({"action": "show", "wine": "C2"}))
check("drunk history", "C1 Zephyr Ridge Cabernet 2019" in run({"action": "drunk"}))
run({"action": "add", "producer": "Zephyr Ridge", "name": "Cabernet", "vintage": 2021})
check("two vintages: words without a year are ambiguous", "several wines match" in
      run({"action": "show", "wine": "zephyr cabernet"}))
check("...a year in the words decides", run({"action": "show", "wine": "zephyr 2021"}).startswith("C4 "))

print("the gate")
STATE["v"] = "no"
check("not their own turn: a write is refused", run({"action": "add", "producer": "Castello Finto"})
      .startswith("Not changed: the wine list only changes"))
check("...a read still works", "On hand" in run({"action": "on_hand"}))
STATE.update(v="tainted", turn=50)
r = run({"action": "add", "producer": "Castello Finto", "words": "add this"})
check("a photo turn: one add", r.startswith("Added C5"), r)
check("...a second write in that turn is refused", "one change" in
      run({"action": "stock", "wine": "C5", "event": "bought"}))
STATE["turn"] = 51
check("...an edit waits for a plain message", "waits for a plain message" in
      run({"action": "edit", "wine": "C5", "region": "x"}))
check("...a stock change is allowed in a new photo turn", "added" in
      run({"action": "stock", "wine": "C5", "event": "bought"}).lower())
STATE["v"] = "ok"

print("visibility")
import types as _t  # noqa: E402
from skills import send_gate  # noqa: E402
_raw = send_gate.raw
for who, want in ((ADA, True), (ROSA, True), (ZED, False), (TIM, False)):
    send_gate.raw = lambda w=who: _t.SimpleNamespace(sender=w)
    check(f"chip_available for {chip_config.name_by_phone(who)}", W.chip_available() is want)
send_gate.raw = lambda: None
check("no turn: hidden", W.chip_available() is False)
send_gate.raw = _raw
check("the tools are admin tier (no any_user flag) and not 'write'",
      not any(t.get("any_user") or t.get("write") for t in W.CHIP_TOOLS + ML.CHIP_TOOLS))

print("the per-message block")
b = W.context_block(ADA, "what wine should we open with lamb tonight?")
check("on wine talk: the on-hand list, marked as the record", b.startswith("WINE ON HAND") and
      "never stock" in b and "C1 Zephyr Ridge" in b, b[:300])
check("...not a removed wine", "Moraine" not in b)
check("nothing on other subjects", W.context_block(ADA, "what's the weather tomorrow?") == "")
check("nothing for the child or Zed", W.context_block(TIM, "which wine?") == "" and W.context_block(ZED, "wine?") == "")
b = W.context_block(ROSA, "is the zephyr any good")
check("a producer on the list counts as wine talk, and its notes come along",
      b and "N1 Ada on C1" in b and "Notes on record" in b, b)
check("Chip's last reply counts only by clear wine words",
      W.context_block(ADA, "sounds good", "", "that would pair well with rice") == "" and
      W.context_block(ADA, "sounds good", "", "that wine is a good pick") != "")
b = W.context_block(ROSA, "something not jammy, a cool climate wine")
check("matching palate notes come along", "cool-climate" in b, b)
c = W.connect()
c.execute("UPDATE wines SET on_hand=0, opened=0 WHERE id=4")
c.commit()
c.close()
check("a wine with no bottles isn't on hand", "C4 " not in W.context_block(ADA, "wine?").split("Notes")[0])

print("media: shared columns in place")
con = MR.connect()
cols = {r[1] for r in con.execute("PRAGMA table_info(media_reviews)")}
check("columns added, rows kept", {"changed_by", "removed_at"} <= cols and
      con.execute("SELECT count(*) FROM media_reviews").fetchone()[0] == 7)
MR.ensure_schema(con)
check("ensure_schema twice is harmless", True)
con.close()


def mrun(a, who=ADA):
    return ML.run("media_list", a, who)


con = MR.connect()
gs = ML.groups(ML._rows(con))
con.close()
heads = sorted(ML.head(g) for g in gs)
check("titles: case and a leading article don't split one", sum("Glass Orchard" in h for h in heads) == 1, heads)
check("TV seasons are separate titles", sum("Harbour Lights" in h for h in heads) == 2, heads)
check("a remake (different director, years apart) is its own title", sum("Night Ferry" in h for h in heads) == 2, heads)
s = mrun({"action": "show", "item": "Salt Roads"})
check("show: Rosa's entry, and Ada hasn't said", "Rosa (#7" in s and "Ada hasn't said." in s, s)
s = mrun({"action": "show", "item": "#1"})
check("show by number: both entries on one title", "Rosa (#1" in s and "Ada (#2" in s, s)
r = mrun({"action": "edit", "item": "#2", "title": "The Glass Orchard", "year_released": 2018,
          "words": "it came out in 2018"})
check("Ada fixes the title's shared fields across both entries", "on 2 entries" in r and "(2018)" in r, r)
con = MR.connect()
check("...Rosa's row changed too, changed_by Ada", con.execute(
    "SELECT title, year_released, changed_by FROM media_reviews WHERE id=1").fetchone() == ("The Glass Orchard", 2018, "ada"))
check("...and logged per row", con.execute("SELECT count(*) FROM media_changes WHERE action='edit'").fetchone()[0] == 2)
con.close()
r = mrun({"action": "rate", "item": "Salt Roads", "rating": 6, "notes": "slow start"})
check("rating a title she hadn't logged adds her own entry", "Added Ada's entry" in r and "6/10" in r, r)
con = MR.connect()
check("...Rosa's entry untouched", con.execute("SELECT rating, notes FROM media_reviews WHERE id=7").fetchone() == (9, None))
new = con.execute("SELECT user, creator FROM media_reviews WHERE user='ada' AND title='Salt Roads'").fetchone()
check("...with the title's shared fields", new == ("ada", "K. Ilves"), new)
con.close()
r = mrun({"action": "rate", "item": "#2", "rating": 7})
check("re-rating changes her own row", "now: 7/10" in r, r)
r = mrun({"action": "rate", "title": "Cold Harbour", "media_type": "book", "rating": 8}, ROSA)
check("a new title through rate", "Logged as Rosa's" in r and "Cold Harbour" in r, r)
check("removing another's entry is refused", "you have no entry" in mrun({"action": "remove", "item": "Harbour Lights"})
      or "several titles" in mrun({"action": "remove", "item": "Harbour Lights"}))
r = mrun({"action": "remove", "item": "#2"})
check("taking back her own entry", "Took back your entry #2" in r and "title stays" in r, r)
con = MR.connect()
check("...kept on record", con.execute("SELECT removed_by FROM media_reviews WHERE id=2").fetchone()[0] == "ada")
con.close()
check("removed rows are skipped by the person's catalog", all("Glass Orchard" not in str(x) for x in MR._load_catalog("ada")))
con = MR.connect()
check("log_media's insert doesn't reuse a removed row",
      MR._insert(con, "ada", "book", "The Glass Orchard", None, 4, None) == "inserted")
con.close()
cmp = mrun({"action": "compare", "media_type": "book"})
check("compare: ratings apart, only one, and hasn't-said wording", "ratings 3+ apart (2)" in cmp
      and "only Rosa (1; Ada hasn't said)" in cmp and "Cold Harbour" in cmp, cmp)
mrun({"action": "rate", "item": "Salt Roads", "rating": 8})
check("close ratings: both logged", "both logged (1)" in mrun({"action": "compare", "media_type": "book"}))
check("the child is pointed back to log_media", "log_media" in mrun({"action": "show", "item": "#1"}, TIM))
STATE["v"] = "tainted"
STATE["turn"] = 60
check("a photo turn: one rating allowed", "Logged" in mrun({"action": "rate", "title": "Paper Moons",
                                                            "media_type": "book", "rating": 5}))
check("...an edit waits", "waits for a plain message" in mrun({"action": "edit", "item": "#1", "genre": "x"}))
STATE["v"] = "ok"
src = {p: open(os.path.join(ROOT, p)).read() for p in ("coordinator.py", "skills/tool_calling.py")}
check("search_media and the catalog skip removed rows",
      "FROM media_reviews WHERE removed_at IS NULL" in src["skills/tool_calling.py"]
      and "WHERE user=? AND removed_at IS NULL" in src["coordinator.py"])

print("migration, stage 1")
ctx = sqlite3.connect(os.environ["CHIP_CONTEXT_DB"])
ctx.executescript("""CREATE TABLE facts (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL, source TEXT,
  confirmed INTEGER DEFAULT 0, created_at DATETIME DEFAULT CURRENT_TIMESTAMP, updated_at DATETIME,
  status TEXT DEFAULT 'active', superseded_by INTEGER, valid_until TEXT, user TEXT DEFAULT 'ada', valid_from TEXT);
CREATE TABLE fact_history (id INTEGER PRIMARY KEY AUTOINCREMENT, fact_id INTEGER, old_content TEXT, new_content TEXT,
  changed_at TEXT, change_type TEXT, changed_by TEXT);""")
INV = ("Wine on hand as of 2 Jan: Reds: Larkspur Syrah 2020, Quillon Tempranillo (entered by Rosa). Whites: Brightwater "
       "Albariño 2023. Unconfirmed: Fenwick 2015. The 2018 Tallis Merlot was drunk 1 Jan.")
ctx.execute("INSERT INTO facts (id, content, user, created_at) VALUES (900, ?, 'ada', '2027-01-02 10:00:00')", (INV,))
ctx.execute("INSERT INTO facts (id, content, user, created_at) VALUES (901, 'Ada says the Larkspur Syrah 2020 was "
            "peppery and she loved it.', 'ada', '2026-12-20 10:00:00')")
ctx.execute("INSERT INTO facts (id, content, user) VALUES (902, 'Ada prefers dry whites with oysters and finds oaky "
            "wines tiring.', 'ada')")
ctx.execute("INSERT INTO facts (id, content, user) VALUES (903, 'Ada tried the Corvo Nero Rosso wine at a dinner and found it "
            "thin.', 'ada')")
ctx.execute("INSERT INTO facts (id, content, user) VALUES (904, 'Ada bought a bottle of Corvo Nero Rosso and a gift "
            "for her sister birthday, and she was tired from work.', 'ada')")
ctx.execute("INSERT INTO facts (id, content, user) VALUES (905, 'Ada likes rye whiskey neat.', 'ada')")
ctx.execute("INSERT INTO facts (id, content, user) VALUES (906, 'Rosa liked the Larkspur Syrah.', 'rosa')")
ctx.commit()
ctx.close()
LM_DB = os.path.join(T, "lists2.db")


def s1_model(prompt, schema):
    assert "FACT #900" in prompt and "Rosa" in prompt
    return {"wines": [
        {"source_text": "Larkspur Syrah 2020", "producer": "Larkspur", "name": "Syrah", "vintage": 2020, "colour": "red",
         "on_hand": 1, "opened": 0, "unconfirmed": False, "entered_by": "Ada"},
        {"source_text": "Quillon Tempranillo (entered by Rosa)", "producer": "Quillon", "name": "Tempranillo",
         "colour": "red", "on_hand": 1, "opened": 0, "unconfirmed": False, "entered_by": "rosa"},
        {"source_text": "Brightwater Albariño 2023", "producer": "Brightwater", "name": "Albariño", "vintage": 2023,
         "colour": "white", "on_hand": 1, "opened": 0, "unconfirmed": False, "entered_by": "ada"},
        {"source_text": "Fenwick 2015", "producer": "Fenwick", "vintage": 2015, "on_hand": 0, "opened": 0,
         "unconfirmed": True, "entered_by": "ada"},
        {"source_text": "2018 Tallis Merlot was drunk 1 Jan", "producer": "Tallis", "name": "Merlot", "vintage": 2018,
         "colour": "red", "on_hand": 0, "opened": 0, "unconfirmed": False, "entered_by": "ada", "drunk_on": "2027-01-01",
         "drunk_recorded_by": "ada"}]}


LM.MODEL = s1_model
plan = LM.stage1_plan([900])
check("a clean plan from the fact", not plan["errors"] and len(plan["wines"]) == 5, plan["errors"])
tbl = LM.plan_table(plan)
check("the table names who entered each and the drunk date", "Quillon Tempranillo | 1 unopened | entered by Rosa"
      in tbl.replace(" (red)", "") and "drunk 2027-01-01" in tbl, tbl)


def bad_model(prompt, schema):
    out = s1_model(prompt, schema)
    out["wines"].append({"source_text": "Phantom Pinot 2019", "producer": "Phantom", "on_hand": 1, "opened": 0,
                         "unconfirmed": False, "entered_by": "ada"})
    out["wines"].append({"source_text": "Brightwater Albariño 2023", "producer": "Brightwater", "on_hand": 1, "opened": 0,
                         "unconfirmed": False, "entered_by": "tim"})
    return out


LM.MODEL = bad_model
bad = LM.stage1_plan([900])
check("a wine the facts don't name is caught", any("Phantom" in e and "source words" in e for e in bad["errors"]), bad["errors"])
check("...so is a person the lists don't serve", any("'tim'" in e for e in bad["errors"]), bad["errors"])
try:
    LM.apply_stage1(bad, lists_path=LM_DB)
    check("a plan with problems is refused", False)
except LM.MigrateError:
    check("a plan with problems is refused", True)
r = LM.apply_stage1(plan, lists_path=LM_DB)
check("applied: five wines, the fact archived", r["wines"] == 5 and r["facts_archived"] == 1, r)
c = W.connect(LM_DB)
rows = {x["producer"]: x for x in c.execute("SELECT * FROM wines")}
check("entered_by from the fact", rows["Quillon"]["entered_by"] == "rosa" and rows["Larkspur"]["entered_by"] == "ada")
check("the drunk bottle: none on hand, a drank change on its date",
      rows["Tallis"]["on_hand"] == 0 and c.execute("SELECT at FROM changes WHERE action='drank'").fetchone()[0]
      .startswith("2027-01-01"))
check("unconfirmed kept", rows["Fenwick"]["unconfirmed"] == 1)
c.close()
ctx = sqlite3.connect(os.environ["CHIP_CONTEXT_DB"])
check("the fact is archived with a note, never deleted", ctx.execute(
    "SELECT f.status, h.changed_by FROM facts f JOIN fact_history h ON h.fact_id=f.id WHERE f.id=900").fetchone()
      == ("archived", "lists_migrate"))
ctx.close()
try:
    LM.apply_stage1(plan, lists_path=LM_DB)
    check("stage 1 runs once", False)
except LM.MigrateError:
    check("stage 1 runs once", True)

print("linking a fact's wine to the list")
_rows = [{"id": 1, "producer": "Larkspur", "name": "Syrah", "vintage": 2020},
         {"id": 2, "producer": "Quillon", "name": "Cab", "vintage": None},
         {"id": 3, "producer": "Brightwater", "name": None, "vintage": None},
         {"id": 4, "producer": "Ostra Hill", "name": "Cabernet Sauvignon", "vintage": 2023}]
check("a grape word alone never links another producer's wine",
      LM.match_existing(_rows, "Volta Nera", "Cabernet Sauvignon", 2023) is None)
check("the same producer and bottling links (cab = cabernet; a blank vintage fits when names agree)",
      (LM.match_existing(_rows, "Quillon", "Cabernet Sauvignon", 2019) or {}).get("id") == 2)
check("the same producer, another bottling, doesn't", LM.match_existing(_rows, "Brightwater", "Pinot Noir", 2021) is None)
check("a producer-only entry takes only a producer-only mention",
      (LM.match_existing(_rows, "Chateau Brightwater", "", None) or {}).get("id") == 3)
check("vintages that differ don't link", LM.match_existing(_rows, "Larkspur", "Syrah", 2018) is None)
check("the producer repeated as the bottling still links a producer-only entry",
      (LM.match_existing(_rows, "Chateau Brightwater", "Château Brightwater", None) or {}).get("id") == 3)
c = W.connect(LM_DB)
try:
    W.find_wine(c, "the 2023 cabernet sauvignon")
    check("the tool's lookup: grape words alone don't pick another producer's wine", False)
except W.WineError:
    check("the tool's lookup: grape words alone don't pick another producer's wine", True)
check("...but a grape only one wine has, with every word fitting, does",
      W.find_wine(c, "syrah")["producer"] == "Larkspur")
c.close()

print("migration, stage 2")
cands = LM.stage2_candidates("ada", lists_path=LM_DB)
check("candidates: her wine facts only, not Rosa's", {f["id"] for f in cands} >= {901, 902, 903, 904}
      and 906 not in {f["id"] for f in cands}, [f["id"] for f in cands])


def s2_model(prompt, schema):
    return {"facts": [
        {"id": 901, "kind": "wine", "producer": "Larkspur", "name": "Syrah", "vintage": 2020, "verdict": "likes"},
        {"id": 902, "kind": "palate"},
        {"id": 903, "kind": "wine", "producer": "Corvo Nero", "name": "Rosso", "verdict": "dislikes"},
        {"id": 904, "kind": "mixed"},
        {"id": 905, "kind": "not_wine"}]}


LM.MODEL = s2_model
p2 = LM.stage2_plan("ada", lists_path=LM_DB)
items = {it["id"]: it for it in p2["items"]}
check("labelled: a wine on the list is linked", items[901]["wine"] is not None and items[901]["verdict"] == "likes")
check("a wine not on the list becomes a tasted wine (its producer is in the fact)",
      items[903]["new_wine"] == {"producer": "Corvo Nero", "name": "Rosso", "vintage": None}, items[903])
check("not-wine facts aren't offered", 905 not in items)
spec = LM.form_spec(p2, "Rosa")
qs = {q["label"].split(" (")[0]: q for q in spec["questions"]}
check("the form: notes ticked, mixed unticked", qs["Notes on wines"]["prefill_many"] and
      qs["Mixed with other personal content"]["prefill_many"] == [], list(qs))
check("...it says who will see them", "Rosa can read it" in spec["intro"])
from skills import forms  # noqa: E402
forms.validate_spec(spec) if hasattr(forms, "validate_spec") else None
LM.save_plan(p2, LM.STAGE2_PLAN)
_wdb = os.environ["CHIP_LISTS_DB"]
os.environ["CHIP_LISTS_DB"] = LM_DB
answers = {q["key"]: q["prefill_many"] for q in spec["questions"]}
res = LM.on_wine_notes_form(ADA, answers, spec)
check("the form's ticks applied", res.startswith("wine notes: 3 shared notes saved, 3 facts moved"), res)
c = W.connect(LM_DB)
n = c.execute("SELECT * FROM wine_notes WHERE source='fact #901'").fetchone()
check("the note is the fact word for word, as hers", n["words"].startswith("Ada says the Larkspur") and n["person"] == "ada"
      and n["verdict"] == "likes" and n["wine"] is not None)
check("the palate fact is a general note", c.execute("SELECT wine FROM wine_notes WHERE source='fact #902'").fetchone()[0] is None)
check("the tasted wine was added with no stock", c.execute("SELECT on_hand FROM wines WHERE producer='Corvo Nero'").fetchone()[0] == 0)
c.close()
ctx = sqlite3.connect(os.environ["CHIP_CONTEXT_DB"])
st = dict(ctx.execute("SELECT id, status FROM facts").fetchall())
check("ticked facts archived; the mixed one and the whiskey stay; Rosa's untouched",
      st[901] == st[902] == st[903] == "archived" and st[904] == st[905] == st[906] == "active", st)
ctx.close()
check("applying again adds nothing", LM.on_wine_notes_form(ADA, answers, spec).startswith("wine notes: 0 shared notes"))
check("someone else's answer to the form is refused", "someone else's" in LM.on_wine_notes_form(ROSA, answers, spec))
os.environ["CHIP_LISTS_DB"] = _wdb
check("the form handler is registered", "wine_notes" in forms.HANDLERS)

print("plumbing")
from skills import tool_calling as tc  # noqa: E402
check("wine_list is a core tool (not deferred behind update_memory)", "wine_list" in tc.CORE_TOOLS)
check("the list writes are recorded on the turn", {"wine_list", "media_list"} <= tc.RECORDED_TOOLS)
check("...their reads aren't", {"on_hand", "show", "compare"} <= tc.READ_ACTIONS)
rf = next(t for t in tc.TOOL_DEFS if t["name"] == "remember_fact")["description"]
um = next(t for t in tc.TOOL_DEFS if t["name"] == "update_memory")["description"]
check("remember_fact and update_memory point wine at wine_list", "wine_list" in rf and "wine_list" in um)
check("the thread writer keeps wine out of facts", "shared wine list keeps them" in
      open(os.path.join(ROOT, "skills", "threads.py")).read())
from skills import provenance  # noqa: E402
turn = types.SimpleNamespace(internal=False, origin="signal", tainted=True)
_cur = send_gate.current
send_gate.current = lambda: turn
check("provenance: a tainted turn is refused by default", provenance.memory_edit_allowed() is False)
check("...and allowed with allow_tainted", provenance.memory_edit_allowed(allow_tainted=True) is True)
turn.origin = "form"
check("...but never a turn that isn't their own message", provenance.memory_edit_allowed(allow_tainted=True) is False)
send_gate.current = _cur

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall shared-list checks passed")
