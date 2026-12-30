"""The shared bar list: spirits and liqueurs, a copy of the wine list's design (27 Dec 2026, FIX-0030).

Checks, with an INVENTED household (Ada and Rosa share the lists; Tim is a child; Zed is an adult the
lists don't serve) and invented bottles:
  who / add with who entered it / duplicates (a different cask is a different bottle) / ABV and proof /
  stock events (finished, opened with a fill level, bought, count, confirm) / finished bottles leave
  on_hand and show under drunk with their history / edit by either / notes: each person's own, only the
  writer changes or voids, answers, palate notes, "hasn't said" / remove only for mistakes and never
  over the other's notes / the write gate shared with the wine list / S<n> and SN<n> ids never taken
  for wine C<n> or N<n> / the wine tables untouched / the BAR ON HAND block / visibility / the skill
  loader picks the tool up with the wine list's action set.

Standalone, no pytest, no network. Exits non-zero on failure.
"""
import asyncio
import json
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="bar_list_test_")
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
os.environ["CHIP_FORMS_DB"] = os.path.join(T, "forms.db")
os.environ["CHIP_SKILLS_DISABLED"] = os.path.join(T, "skills_disabled.json")
for _env in ("CHIP_WORKLOG_DIR", "CHIP_WEBLOG_DIR", "CHIP_BUFFER_DIR"):
    os.environ[_env] = os.path.join(T, _env.lower())
os.environ["CHIP_WEB_DB"] = os.path.join(T, "web.db")
os.environ["CHIP_WORK_DB"] = os.path.join(T, "work.db")

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:500]}")


import chip_config  # noqa: E402
from skills import wine_list as W  # noqa: E402
from skills import bar_list as B  # noqa: E402

STATE = {"v": "ok", "turn": 1}
W.GATE_STATE = lambda: STATE["v"]       # the bar list uses the wine list's gate
W._turn_id = lambda: STATE["turn"]


def run(a, who=ADA):
    return B.run("bar_list", a, who)


def wine(a, who=ADA):
    return W.run("wine_list", a, who)


def wine_tables():
    c = W.connect()
    try:
        return {t: [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY id")]
                for t in ("wines", "wine_notes", "changes")}
    finally:
        c.close()


print("who")
check("the lists config's people", B.people() == ["ada", "rosa"])
check("the child is refused by the handler", "adults only" in run({"action": "on_hand"}, TIM))
check("so is an adult the lists don't serve", "adults only" in run({"action": "on_hand"}, ZED))
check("an unknown tool name is refused", "unknown tool" in B.run("wine_list", {"action": "on_hand"}, ADA))

print("a wine already on the shared lists DB")
wine({"action": "add", "producer": "Zephyr Ridge", "name": "Cabernet", "vintage": 2019, "colour": "red"})
wine({"action": "note", "wine": "C1", "note": "dark and plummy", "verdict": "likes"})
WINE_BEFORE = wine_tables()
check("wine C1 and N1 exist", WINE_BEFORE["wines"] and WINE_BEFORE["wine_notes"])

print("adding, with who entered it")
r = run({"action": "add", "producer": "Harrow Glen", "name": "Single Cask", "category": "whiskey", "age": 12,
         "proof": 94, "cask": "cask 006", "detail": "single malt", "words": "add the harrow glen"})
check("added as S1 with who entered it", r.startswith("Added S1 Harrow Glen Single Cask 12 year") and "Ada" in r, r)
check("proof read as ABV and shown both ways", "47% ABV / 94 proof" in r, r)
check("the category and cask on the line", "whiskey" in r and "cask 006" in r, r)
r = run({"action": "add", "producer": "Lantern", "name": "Navy Strength Gin", "category": "gin", "abv": 57},
        ROSA)
check("Rosa adds S2, entered by Rosa", r.startswith("Added S2") and "entered by Rosa" in r, r)
check("a duplicate is refused and points at stock", "already on the bar list as S1" in
      run({"action": "add", "producer": "harrow glen", "name": "single cask", "age": "12 year",
           "cask": "Cask 006"}), "dup")
r = run({"action": "add", "producer": "Harrow Glen", "name": "Single Cask", "age": 12, "cask": "cask 011",
         "category": "whisky"})
check("a different cask is a different bottle (S3), 'whisky' read as whiskey", r.startswith("Added S3") and
      "whiskey" in r, r)
run({"action": "add", "producer": "Copper Kettle", "name": "1888", "category": "bourbon", "bottles": 3,
     "unconfirmed": True})
run({"action": "add", "producer": "Vela", "name": "Rosso", "category": "vermouth", "unconfirmed": True}, ROSA)
c = B.connect()
rows = {s["id"]: s for s in c.execute("SELECT * FROM spirits")}
c.close()
check("entered_by recorded per person", (rows[1]["entered_by"], rows[2]["entered_by"], rows[5]["entered_by"]) ==
      ("ada", "rosa", "rosa"))
check("aliases: bourbon -> whiskey, vermouth -> vermouth/aperitif",
      rows[4]["category"] == "whiskey" and rows[5]["category"] == "vermouth/aperitif")
check("a bad category is refused", "category is one of" in run({"action": "add", "producer": "X", "category":
                                                                "moonshine soda"}))
check("ABV out of range is refused", "abv is a percent" in run({"action": "add", "producer": "Y", "abv": 140}))

print("on_hand: counts every bottle, unconfirmed ones said, who entered each")
r = run({"action": "on_hand"})
check("header counts bottles (never calls listed ones unopened), unconfirmed said",
      r.startswith("Bar on hand (7 bottles;") and "unopened" not in r.split("\n")[0] and
      "2 of the 5 bottlings unconfirmed" in r, r)
check("each line says who entered it", "S2 Lantern Navy Strength Gin" in r and "entered by Rosa" in r and
      "entered by Ada" in r, r)
check("unconfirmed bottles are listed as such", "S4 Copper Kettle 1888 (whiskey): ×3, unconfirmed" in r, r)
check("category filter", run({"action": "on_hand", "category": "gin"}).count("\nS") == 1)
r = run({"action": "add", "producer": "Brume", "name": "Amaro", "category": "amaro", "opened": 1, "fill": "half"})
check("an already-open bottle added alone is one opened bottle, not two",
      r.startswith("Added S6 Brume Amaro (liqueur/amaro): 1 opened (about half left)") and "×" not in r and
      "unopened" not in r, r)
r = run({"action": "on_hand"})
check("...and the header counts it once, as opened", r.startswith("Bar on hand (8 bottles, 1 of them opened;"), r)

print("ids: S<n> and SN<n>, never wine C<n> / N<n>")
check("C1 is refused as a wine", "isn't a bar bottle" in run({"action": "show", "spirit": "C1"}))
check("S1 finds the bottle", run({"action": "show", "spirit": "S1"}).startswith("S1 Harrow Glen"))
check("a bare number that is no id reads as label words ('1888')",
      run({"action": "show", "spirit": "1888"}).startswith("S4 Copper Kettle"))
check("label words find a bottle", run({"action": "show", "spirit": "the lantern gin"}).startswith("S2 "))
check("words matching two bottles ask which", "several bottles match" in
      run({"action": "show", "spirit": "harrow glen single cask"}))

print("stock events")
r = run({"action": "stock", "spirit": "S1", "event": "opened", "fill": "half", "words": "opened the harrow"}, ROSA)
check("Rosa opens Ada's bottle, with a fill level", "1 opened" in r and "about half left" in r and "Rosa" in r, r)
r = run({"action": "stock", "spirit": "S1", "event": "confirm", "fill": "1/4"})
check("the fill level moves on an opened bottle", "about 1/4 left" in r, r)
check("fill needs an opened bottle", "fill is for an opened bottle" in
      run({"action": "stock", "spirit": "S2", "event": "confirm", "fill": "half"}))
r = run({"action": "on_hand"})
check("an opened bottle stays on hand", "S1 Harrow Glen" in r and "1 opened" in r, r)
r = run({"action": "stock", "spirit": "S1", "event": "drank", "words": "we killed the harrow"})
check("'drank' is read as finished; the opened bottle goes first", "1 finished" in r and "none on hand" in r, r)
check("finishing past zero is refused", "fix the count" in run({"action": "stock", "spirit": "S1",
                                                                 "event": "finished"}))
check("bought adds bottles", "×2" in run({"action": "stock", "spirit": "S1", "event": "bought", "bottles": 2}))
r = run({"action": "stock", "spirit": "S1", "event": "count", "bottles": 1, "opened": 1, "fill": "3/4"})
check("count sets unopened and opened, with a level", "1 unopened, 1 opened (about 3/4 left)" in r, r)
r = run({"action": "stock", "spirit": "Copper Kettle", "event": "confirm"}, ROSA)
check("confirm clears unconfirmed", "unconfirmed" not in r and "confirmed on hand" in r.lower(), r)
check("an unknown event is refused", "event is one of" in run({"action": "stock", "spirit": "S1",
                                                                "event": "spilled"}))
c = B.connect()
ch = c.execute("SELECT * FROM spirit_changes WHERE kind='spirit' AND row=1 ORDER BY id").fetchall()
s1 = c.execute("SELECT * FROM spirits WHERE id=1").fetchone()
c.close()
check("every change logged, with before and after", [x["action"] for x in ch] ==
      ["add", "opened", "confirm", "finished", "bought", "count"] and all(x["after"] for x in ch),
      [x["action"] for x in ch])
check("...with who made it and their words", ch[1]["person"] == "rosa" and ch[1]["words"] == "opened the harrow")
check("entered_by stays, changed_by follows the last change", s1["entered_by"] == "ada" and
      s1["changed_by"] == "ada")

print("a finished unconfirmed bottle leaves on_hand and shows under drunk")
r = run({"action": "stock", "spirit": "Vela Rosso", "event": "finished"})
check("finishing the single unconfirmed bottle", "1 finished" in r and "none on hand" in r, r)
check("off on_hand", "Vela" not in run({"action": "on_hand"}))
r = run({"action": "drunk"})
check("drunk lists finished bottles, newest first, with who recorded it",
      r.startswith("Finished (newest first):") and r.index("S5 Vela Rosso") < r.index("S1 Harrow Glen") and
      "recorded by Ada" in r, r)
r = run({"action": "show", "spirit": "S5"})
check("show keeps the bottle and its stock history", "S5 Vela Rosso" in r and "finished 1 (Ada)" in r and
      "add 1 (Rosa)" in r, r)
r = run({"action": "history", "spirit": "S5"})
check("history on the bottle", "Ada finished S5" in r and "Rosa add S5" in r, r)

print("edits by either person")
r = run({"action": "edit", "spirit": "S1", "detail": "Speyside-style single malt", "words": "fix the detail"}, ROSA)
check("Rosa fixes Ada's bottle", "Changed detail" in r and "Rosa" in r, r)
r = run({"action": "edit", "spirit": "S2", "proof": 110})
check("Ada fixes Rosa's ABV by proof", "Changed abv" in r and "55% ABV / 110 proof" in r, r)
check("nothing to change says so", "Nothing to change" in run({"action": "edit", "spirit": "S2", "abv": 55}))
c = B.connect()
s2 = c.execute("SELECT * FROM spirits WHERE id=2").fetchone()
c.close()
check("an edit keeps who entered it", s2["entered_by"] == "rosa" and s2["changed_by"] == "ada")

print("notes: each person's own")
r = run({"action": "note", "spirit": "S1", "note": "Honeyed, a little hot at the end", "verdict": "likes",
         "rating": 8})
check("Ada's note is SN1", r.startswith("Saved SN1 Ada: likes, 8/10") and "S1" in r, r)
r = run({"action": "note", "spirit": "S2", "note": "Too much juniper for me", "verdict": "dislikes"}, ROSA)
check("Rosa's note is SN2", r.startswith("Saved SN2 Rosa: dislikes"), r)
check("Rosa can't change Ada's note", "only they change it" in
      run({"action": "change_note", "note_id": "SN1", "note": "rewritten"}, ROSA))
check("Rosa can't void Ada's note", "only they can take it back" in
      run({"action": "void_note", "note_id": "SN1"}, ROSA))
check("Ada can't change Rosa's note", "only they change it" in
      run({"action": "change_note", "note_id": "SN2", "verdict": "likes"}))
check("Ada can't void Rosa's note", "only they can take it back" in run({"action": "void_note", "note_id": "SN2"}))
check("a wine note id is refused", "is a wine note" in run({"action": "void_note", "note_id": "N1"}))
r = run({"action": "note", "on_note": "SN1", "note": "Not hot to me at all", "verdict": "likes"}, ROSA)
check("Rosa answers Ada's note", "(on SN1)" in r and r.startswith("Saved SN3 Rosa"), r)
r = run({"action": "change_note", "note_id": "SN1", "rating": 9, "words": "make it a 9"})
check("Ada changes her own note: replaced, kept on record", r.startswith("SN1 replaced by SN4 Ada: likes, 9/10"), r)
check("a replaced note can't be changed again", "already replaced" in
      run({"action": "change_note", "note_id": "SN1", "rating": 7}))
r = run({"action": "void_note", "note_id": "SN2"}, ROSA)
check("Rosa voids her own note", "SN2 voided" in r, r)
run({"action": "note", "general": True, "note": "I like a bitter aperitif before dinner"}, ROSA)
r = run({"action": "notes"})
check("palate notes (no one bottle)", "SN5 Rosa (palate)" in r, r)
check("notes by person and words", "SN5" in run({"action": "notes", "who": "rosa", "text": "bitter"}) and
      "No palate notes" in run({"action": "notes", "who": "ada"}))
r = run({"action": "show", "spirit": "S2"})
check("show: a missing opinion is said as missing", "Ada hasn't said." in r and "Rosa hasn't said." in r, r)
r = run({"action": "compare"})
check("compare: both like S1", "both like:\n  S1 Harrow Glen" in r, r)
run({"action": "note", "spirit": "S4", "note": "smooth", "verdict": "likes"})
r = run({"action": "compare"})
check("compare: one likes, the other hasn't said", "Ada likes, Rosa hasn't said:\n  S4" in r, r)
c = B.connect()
n = c.execute("SELECT * FROM spirit_notes WHERE id=1").fetchone()
c.close()
check("a note keeps the words as given", n["words"] == "Honeyed, a little hot at the end" and n["void"] == 1 and
      n["replaced_by"] == 4)

print("remove: mistakes only")
check("remove needs a why", "say why" in run({"action": "remove", "spirit": "S3"}))
check("remove refused while the other's notes are on it", "carries Rosa's notes" in
      run({"action": "remove", "spirit": "S1", "why": "duplicate"}))
r = run({"action": "remove", "spirit": "S3", "why": "duplicate entry"})
check("own mistaken entry removed, kept on record", "Removed S3" in r and "S3" not in run({"action": "on_hand"}), r)
check("a removed bottle still shows by id", "[removed: duplicate entry]" in run({"action": "show", "spirit": "S3"}))

print("the write gate (the wine list's, shared)")
STATE["v"] = "no"
check("not their own turn: refused", run({"action": "add", "producer": "Nope"}).startswith("Not changed") and
      "bar list" in run({"action": "add", "producer": "Nope"}))
check("...reads still work", run({"action": "on_hand"}).startswith("Bar on hand"))
STATE.update(v="tainted", turn=50)
check("a tainted turn: one add", run({"action": "add", "producer": "Photo Rum", "category": "rum"})
      .startswith("Added"))
check("...and no second change", "one change to the bar list at most" in
      run({"action": "stock", "spirit": "Photo Rum", "event": "bought"}))
STATE["turn"] = 51
check("a tainted turn: edit waits for a plain message", "waits for a plain message" in
      run({"action": "edit", "spirit": "S2", "detail": "x"}))
STATE["v"] = "ok"

print("the wine list is untouched")
check("wines, wine notes and wine changes unchanged by every bar write", wine_tables() == WINE_BEFORE)
check("wine history has no bar rows", " S" not in wine({"action": "history"}).replace("Changes", ""))
check("wine C1 still C1", wine({"action": "show", "wine": "C1"}).startswith("C1 Zephyr Ridge"))

print("the BAR ON HAND block")
b = B.context_block(ADA, "what should I make, a negroni or a manhattan?")
check("on bar talk: the on-hand list, marked as the record", b.startswith("BAR ON HAND") and "record" in b and
      "S2 Lantern" in b and "S3 " not in b, b)
check("nothing on other subjects", B.context_block(ADA, "what's the weather tomorrow?") == "")
check("nothing for the child or Zed", B.context_block(TIM, "any whiskey?") == "" and
      B.context_block(ZED, "any whiskey?") == "")
b = B.context_block(ROSA, "is the harrow glen any good")
check("a producer on the list brings its notes", "SN4 Ada on S1" in b and "SN3 Rosa on S1" in b, b)
check("Chip's last reply counts only by clear bar words",
      B.context_block(ADA, "sounds good", "", "that would pair well with rice") == "" and
      B.context_block(ADA, "sounds good", "", "that bourbon is a good pick") != "")
run({"action": "add", "producer": "Quill", "name": "Gold Port Reserve Finished Rye", "category": "whiskey"})
check("ordinary label words don't make bar talk ('finished', 'gold', 'port', 'rye')",
      B.context_block(ADA, "I finished the letter, then the gold paint on the port side railing") == "" and
      B.context_block(ADA, "the cereal rye is up in the north pasture") == "")
check("...nor 'in good spirits'; 'what spirits do we have' is", B.context_block(ADA, "she's in good spirits") == ""
      and B.context_block(ADA, "what spirits do we have?") != "")
b = B.context_block(ADA, "how's the quill?")
check("a producer's own word still is", b.startswith("BAR ON HAND") and "Quill Gold Port Reserve Finished Rye" in b, b)

print("visibility and the tool")
from skills import send_gate  # noqa: E402
_raw = send_gate.raw
for who, want in ((ADA, True), (ROSA, True), (TIM, False), (ZED, False)):
    send_gate.raw = lambda w=who: types.SimpleNamespace(sender=w)
    check(f"chip_available for {chip_config.name_by_phone(who)}", B.chip_available() is want)
send_gate.raw = _raw
check("same action set as wine_list", B.ACTIONS == W.ACTIONS and B.WRITES == W.WRITES)
tool = B.CHIP_TOOLS[0]
check("the tool says it is the record and keeps spirits out of memory facts",
      "record of the spirits" in tool["description"] and "never into memory facts" in tool["description"] and
      "never infer stock from photos, receipts" in tool["description"])
check("not a provenance 'write' tool (reads stay offered), admin tier like the wine list",
      not tool.get("write") and not tool.get("any_user"))
r = asyncio.run(B.chip_tool("bar_list", {"action": "find", "text": "gin"}, sender=ADA, tier="admin", session=None))
check("chip_tool runs the handler", r.startswith("S2 Lantern"), r)
from skills import tool_calling as tc  # noqa: E402,F401  (loads the add-on skills)
from skills import skill_loader  # noqa: E402
check("the skill loader loaded bar_list with no name clash", "bar_list" in skill_loader.LOADED and
      skill_loader.HANDLERS.get("bar_list", ("",))[0] == "bar_list", skill_loader.ERRORS.get("bar_list"))

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall bar-list checks passed")
