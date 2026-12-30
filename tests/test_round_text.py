"""The reply is every round's text (25 Dec 2026).

When the model wrote its answer AND called a tool in the same response (remember_fact, most
often), the tool loop kept only the next round's text, so the person got "I've also saved
that..." without the answer (20 turns, 14-24 Dec, both model families). Checks, on the real
coordinator loop with the model stubbed:

  - text beside a tool call, then a short confirmation: both are sent, in order
  - a later round that rewrites the earlier one in full: only the rewrite
  - a blank last round: the earlier text
  - the forced final (steps ran out) joins too
  - a scheduled job keeps the last round only, and a blank last round stays its silence
  - the Gemini loop does the same
  - the prompt tells the model that text beside a tool call is sent

Standalone, no pytest, no network; every store in a temp dir. Exits non-zero on failure.
"""
import asyncio
import os
import sqlite3
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="round_text_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_CONTEXT_DB": "context.db"}.items():
    os.environ[k] = os.path.join(T, v)
os.environ["CHIP_MEMORY_RETRIEVAL"] = "fts"
os.environ["CHIP_THREADS_MODE"] = "off"
os.environ["CHIP_TOOL_SEARCH"] = "off"
c0 = sqlite3.connect(os.environ["CHIP_CONTEXT_DB"])
c0.executescript("CREATE TABLE facts (id INTEGER PRIMARY KEY, content TEXT, source TEXT, confirmed INTEGER, "
                 "created_at TEXT, updated_at TEXT, status TEXT, superseded_by INTEGER, valid_until TEXT, "
                 "user TEXT, valid_from TEXT);")
c0.commit()

import chip_config  # noqa: E402
import coordinator as c  # noqa: E402
from skills import send_gate  # noqa: E402
from skills import tool_calling as tc  # noqa: E402

ADMIN = chip_config.ADMIN_PHONE
FAILS = []

ANSWER = ("Skip the butter and you have a oat porridge with a date syrup in place of honey. "
          "The sweet-to-cloying reports are fair: that syrup runs sweeter than plain honey, so a "
          "ginger-forward jar keeps the spicy edge you like.")
CONFIRM = "I've also saved that you like your porridge a little spicy."
REWRITE = ("Skip the butter and you have a oat porridge with a date syrup where the honey goes. "
           "The sweet-to-cloying reports are fair, since that syrup runs sweeter than plain honey; a "
           "ginger-forward jar keeps the spicy edge you like, and it is easy to find locally.")


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


def ns(**kw):
    return types.SimpleNamespace(**kw)


def resp(stop, *blocks):
    return ns(stop_reason=stop, content=list(blocks), usage=ns(input_tokens=10, output_tokens=5))


def text(t):
    return ns(type="text", text=t)


def tool(name, i="t1"):
    return ns(type="tool_use", id=i, name=name, input={})


RAN = []


async def fake_exec(tool_name, tool_input, **kw):
    RAN.append(tool_name)
    return "ok"

tc.execute_tool = fake_exec


def run_claude(script, origin=None):
    calls = []

    def fake_raw(messages, system, model, tools=None, effort=None):
        calls.append(system)
        return script[len(calls) - 1]
    c._claude_sync_raw = fake_raw
    tok = send_gate.begin(ADMIN, origin=origin, internal=origin == "scheduled_job") if origin else None
    try:
        reply, _ = asyncio.run(c.ask_cloud(None, "Question.", ADMIN, tier="cloud_heavy", history=[]))
    finally:
        if tok is not None:
            send_gate._turn.reset(tok)
    return reply, calls


print("the helper")
check("rounds join in order", c._join_rounds([ANSWER, CONFIRM]) == ANSWER + "\n\n" + CONFIRM)
check("a full rewrite replaces the earlier text", c._join_rounds([ANSWER, REWRITE]) == REWRITE)
check("a short line that repeats words doesn't replace the answer",
      c._join_rounds([ANSWER, "The butter is skipped; the spicy edge is saved."]).startswith(ANSWER))
check("blank rounds are skipped", c._join_rounds(["", ANSWER, "  ", ""]) == ANSWER)
check("nothing at all is empty", c._join_rounds(["", None]) == "")

print("the Claude loop")
reply, _ = run_claude([resp("tool_use", text(ANSWER), tool("remember_fact")), resp("end_turn", text(CONFIRM))])
check("the answer beside the tool call is sent, then the confirmation",
      reply.startswith(ANSWER) and reply.endswith(CONFIRM), reply)
reply, _ = run_claude([resp("tool_use", text(ANSWER), tool("remember_fact")), resp("end_turn", text(REWRITE))])
check("a rewrite after the tool replaces the first draft", reply == REWRITE, reply)
reply, _ = run_claude([resp("tool_use", text(ANSWER), tool("remember_fact")), resp("end_turn")])
check("a blank last round keeps the answer", reply == ANSWER, reply)
reply, _ = run_claude([resp("tool_use", tool("remember_fact")), resp("end_turn", text(ANSWER))])
check("no text before the tool: the last round, as before", reply == ANSWER, reply)

print("the forced final")
caps = (c.TOOL_ROUND_CAP, c.MEMORY_ROUND_CAP, c.BOOKS_ROUND_CAP)
c.TOOL_ROUND_CAP, c.MEMORY_ROUND_CAP, c.BOOKS_ROUND_CAP = 1, 0, 0
reply, calls = run_claude([resp("tool_use", text("Part one of the answer."), tool("web_search")),
                           resp("end_turn", text("Part two, from what the search found."))])
c.TOOL_ROUND_CAP, c.MEMORY_ROUND_CAP, c.BOOKS_ROUND_CAP = caps
check("the forced final joins the earlier text",
      reply == "Part one of the answer.\n\nPart two, from what the search found." and len(calls) == 2,
      (reply, len(calls)))

print("a scheduled job")
reply, _ = run_claude([resp("tool_use", text("Checking the inbox."), tool("remember_fact")),
                       resp("end_turn", text("   "))], origin="scheduled_job")
check("a blank last round is still the job's silence", reply == "", repr(reply))
reply, _ = run_claude([resp("tool_use", text("Checking the inbox."), tool("remember_fact")),
                       resp("end_turn", text("Two new messages."))], origin="scheduled_job")
check("otherwise the last round only", reply == "Two new messages.", reply)

print("the prompt")
_, calls = run_claude([resp("end_turn", text("Hi."))])
check("the cached system prompt says text beside a tool call is sent",
      "TEXT BESIDE A TOOL CALL IS SENT" in str(calls[0]), str(calls[0])[:200])

print("the Gemini loop")


class FakeResp:
    def __init__(self, data):
        self.data = data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    async def json(self):
        return self.data


def gem(parts):
    return {"candidates": [{"content": {"parts": parts}}], "usageMetadata": {}}


class FakeSession:
    def __init__(self, script):
        self.script, self.n = script, 0

    def post(self, url, **kw):
        self.n += 1
        return FakeResp(self.script[self.n - 1])

c._llm_ids.gemini_log = lambda *a, **k: None
OTHER = next((p for p, u in c.USERS.items() if "gemini" in c.MODELS.get(u.get("default_model", ""), "")), None)
gem_tier = "cloud_default"
sess = FakeSession([gem([{"text": ANSWER}, {"functionCall": {"name": "remember_fact", "args": {}}}]),
                    gem([{"text": CONFIRM}])])
reply, _ = asyncio.run(c.ask_cloud(sess, "Question.", OTHER or ADMIN, tier=gem_tier, history=[]))
check("Gemini: the answer beside the call, then the confirmation",
      reply.startswith(ANSWER) and reply.endswith(CONFIRM) and sess.n == 2, (reply, sess.n))
sess = FakeSession([gem([{"text": ANSWER}, {"functionCall": {"name": "web_search", "args": {}}}]),
                    gem([{"thought": True, "text": "thinking"}, {"text": REWRITE}])])
reply, _ = asyncio.run(c.ask_cloud(sess, "Question.", OTHER or ADMIN, tier=gem_tier, history=[]))
check("Gemini: a rewrite after a search replaces the first answer, thoughts never sent",
      reply == REWRITE, reply)

print("the action record (25 Dec)")
import skills.history as _h  # noqa: E402
_h.HISTORY_DB = os.path.join(T, "history.db")
tok = send_gate.begin(ADMIN, origin="signal", text="Apologise to them for me.")
tc.record_action("msg_user", "Sent to Rosa.\nmore detail")
tc.record_action("web_search", "ten results")            # a read: not recorded
tc.record_action("remember_fact", "Saved #12.")
c.log_to_buffer(ADMIN, "Apologise to them for me.", "[Opus] Done, I sent it.")
send_gate._turn.reset(tok)
row = sqlite3.connect(_h.HISTORY_DB).execute(
    "SELECT content FROM turns WHERE role='assistant' ORDER BY id DESC LIMIT 1").fetchone()[0]
check("the stored turn ends with what the write tools did, reads left out",
      row == "Done, I sent it.\n[done this turn: msg_user: Sent to Rosa. · remember_fact: Saved #12.]", row)
tok = send_gate.begin(ADMIN, origin="signal", text="Hi")
c.log_to_buffer(ADMIN, "Hi", "Hello.")
send_gate._turn.reset(tok)
row = sqlite3.connect(_h.HISTORY_DB).execute(
    "SELECT content FROM turns WHERE role='assistant' ORDER BY id DESC LIMIT 1").fetchone()[0]
check("a turn whose tools changed nothing stores the reply alone", row == "Hello.", row)
check("the prompt says the record is code's and never to write one",
      "[done this turn:" in tc.TOOL_VISIBILITY_NOTE and "never write one" in tc.TOOL_VISIBILITY_NOTE)

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall round-text checks passed")
