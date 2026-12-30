"""The admin's response to a memory review becomes exact changes, applied on a yes.

Standalone, no pytest, no network: invented review part and facts in temp stores,
the model stubbed. Exits non-zero on failure.
"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="memory_import_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_CONTEXT_DB": "context.db", "CHIP_GOOGLE_DB": "google.db",
             "CHIP_MEMORY_REVIEW_DIR": "review", "CHIP_MEMORY_IMPORT_DIR": "imports",
             "CHIP_SKILLS_DISABLED": "skills_off.json"}.items():
    os.environ[k] = os.path.join(T, v)
DB = os.environ["CHIP_CONTEXT_DB"]
c0 = sqlite3.connect(DB)
c0.executescript("""
CREATE TABLE facts (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL, source TEXT, confirmed INTEGER DEFAULT 0,
  created_at TEXT, updated_at TEXT, status TEXT DEFAULT 'active', superseded_by INTEGER, valid_until TEXT,
  user TEXT DEFAULT 'ada', valid_from TEXT);
CREATE TABLE fact_history (id INTEGER PRIMARY KEY AUTOINCREMENT, fact_id INTEGER, old_content TEXT, new_content TEXT,
  changed_at TEXT, change_type TEXT, changed_by TEXT);
""")
ROWS = [(1, "The farm has twelve example llamas.", "active", None, "2026-01-01"),
        (2, "The example barn is unpainted.", "active", None, "2026-01-02"),
        (3, "The pond is shallow.", "superseded", 4, "2026-01-03"),
        (4, "The pond is shallow and spring-fed.", "active", None, "2026-01-04"),
        (5, "The old tractor was sold.", "archived", None, "2026-01-05"),
        (6, "Someone else's fact.", "active", None, "2026-01-06")]
for i, t, st, sup, d in ROWS:
    c0.execute("INSERT INTO facts (id, content, confirmed, created_at, status, superseded_by, user) VALUES (?,?,1,?,?,?,?)",
               (i, t, d, st, sup, "other" if i == 6 else "ada"))
c0.execute("INSERT INTO facts (content, confirmed, created_at, status, user) VALUES "
           "('A fact saved after the review.', 1, '2031-01-01T00:00:00', 'active', 'ada')")
c0.commit()
os.makedirs(os.path.join(os.environ["CHIP_MEMORY_REVIEW_DIR"], "out"))
open(os.path.join(os.environ["CHIP_MEMORY_REVIEW_DIR"], "out", "A.md"), "w").write("""# Example land

## Animals
- Keeps twelve example llamas. {{2030-01-01 · 1}}
- The example barn is unpainted. {{2030-01-02 · 2}}
- The pond is shallow and spring-fed. {{2030-01-04 · 3, 4}}

### Open questions
1. Are the llamas still on the farm? The record says twelve.
2. Is the barn painted yet?
""")

from skills import confirmations, memory_import as mi, send_gate, tool_calling  # noqa: E402
import chip_config  # noqa: E402

ADMIN = chip_config.ADMIN_PHONE
FAILS, CALLS = [], []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


def fake_model(prompt, schema):
    CALLS.append(prompt)
    return {"ops": [
        {"question": "A1", "kind": "replace", "ids": [1], "text": "The example llamas were sold in 2030.", "why": "answer"},
        {"question": "A2", "kind": "retire", "ids": [99], "text": "", "why": "not in part"}]}


print("the response format and deterministic lines")
check("the line format names questions, fix, drop, add and keep",
      all(w in mi.RESPONSE_FORMAT for w in ("A1:", "fix #123", "drop #456", "add:", "keep A3")))
ops, answers, ignored = mi.parse_lines("""A1: they were given to a neighbour in 2030
fix #2: The example barn was painted red in 2030.
drop #3
add [A]: The farm has a new example well.
keep A2
a stray line that is not a change
""")
check("fix / drop / add are read by code; answers are kept for the model",
      [o["kind"] for o in ops] == ["replace", "retire", "add"] and set(answers) == {"A1", "A2"} and ignored == 1,
      (ops, answers, ignored))

print("propose: nothing changes, every id checked")
prop = mi.propose("""A1: they were given to a neighbour in 2030
A2: yes, red
fix #2: The example barn was painted red in 2030.
drop #3
drop #5
fix #6: Not mine to change.
add: The farm has a new example well.
""", user="ada", json_call=fake_model, source="response.pdf")
kinds = [(o["kind"], o["ids"]) for o in prop["ops"]]
check("the model sees the part, the questions and the answers", CALLS and "PART A" in CALLS[0]
      and "Are the llamas still on the farm?" in CALLS[0] and "given to a neighbour" in CALLS[0])
check("an answer becomes an op on that part's ids; an id outside the part is dropped",
      ("replace", [1]) in kinds and any("ids [99] are not in part A" in n for n in prop["notes"]), (kinds, prop["notes"]))
check("an id replaced since the review is followed to the fact that stands now (#3 -> #4)",
      ("retire", [4]) in kinds and any("#3 was replaced since the review; using #4" in n for n in prop["notes"]),
      prop["notes"])
check("an id retired since is skipped and said so; another user's fact is refused",
      any("#5: already archived" in n for n in prop["notes"]) and any("#6: not this user's fact" in n for n in prop["notes"])
      and not any(6 in o["ids"] for o in prop["ops"]), prop["notes"])
check("facts saved after the review are listed as not covered",
      [x["text"] for x in prop["not_covered"]] == ["A fact saved after the review."], prop["not_covered"])
check("nothing changed in memory yet", c0.execute("SELECT status FROM facts WHERE id=1").fetchone()[0] == "active")
s = mi.summary(prop)
check("the summary shows each change in plain words", "replace #1 with: The example llamas were sold" in s
      and "retire #4" in s and "add: The farm has a new example well." in s, s)

print("apply: once, with history")
res = mi.apply(prop["id"])
f1 = c0.execute("SELECT status, superseded_by FROM facts WHERE id=1").fetchone()
check("replace supersedes the old fact with the new one", f1[0] == "superseded" and f1[1]
      and c0.execute("SELECT content FROM facts WHERE id=?", (f1[1],)).fetchone()[0] == "The example llamas were sold in 2030.",
      f1)
check("retire archives; add inserts; both recorded in history",
      c0.execute("SELECT status FROM facts WHERE id=4").fetchone()[0] == "archived"
      and c0.execute("SELECT COUNT(*) FROM facts WHERE content='The farm has a new example well.'").fetchone()[0] == 1
      and c0.execute("SELECT COUNT(*) FROM fact_history WHERE changed_by='review_import'").fetchone()[0] >= 4, res)
check("applying twice does nothing the second time", "already applied" in mi.apply(prop["id"]))

print("the tool: propose, then apply only on the admin's yes")
WELL = c0.execute("SELECT id FROM facts WHERE content='The farm has a new example well.'").fetchone()[0]
open(os.path.join(T, "resp.txt"), "w").write(f"drop #{WELL}\n")
from skills import documents  # noqa: E402
documents.find_readable = lambda name: os.path.join(T, "resp.txt")
name = chip_config.USERS[ADMIN]["name"].lower()


def tool(args, tier="admin"):
    tok = send_gate.begin(ADMIN, "1", text="x", origin="signal")
    try:
        return asyncio.run(tool_calling.execute_tool("memory_import", args, sender=ADMIN, name=name, active_voices={},
                                                     retrieve_rag_fn=None, tier=tier))
    finally:
        send_gate.end(tok)

# the admin's facts in this store are owned by 'ada'; make the tool's user match
c0.execute("UPDATE facts SET user=? WHERE user='ada'", (name,)); c0.commit()
out = tool({"action": "propose", "filename": "resp.txt"})
pid = out.split("Proposal id: ")[1].split(".")[0] if "Proposal id: " in out else ""
check("propose through the tool shows the change and changes nothing", f"retire #{WELL}" in out and pid
      and c0.execute("SELECT status FROM facts WHERE id=?", (WELL,)).fetchone()[0] == "active", out)
check("a non-admin can't use it", "admin-only" in tool({"action": "format"}, tier="user"))
out = tool({"action": "apply", "proposal": pid})
check("apply waits for a yes", "Waiting for the admin's yes" in out and confirmations.pending(ADMIN)
      and c0.execute("SELECT status FROM facts WHERE id=?", (WELL,)).fetchone()[0] == "active", out)
res = confirmations.confirm(ADMIN)
check("…and the yes applies it", "applied" in (res or "")
      and c0.execute("SELECT status FROM facts WHERE id=?", (WELL,)).fetchone()[0] == "archived", res)
check("memory_import counts against the memory budget", "memory_import" in tool_calling.MEMORY_TOOLS)

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
