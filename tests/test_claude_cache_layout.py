"""Claude request layout for prompt caching (29 Nov 2026) and model-switch safety.

The system prompt holds only what doesn't change between
messages (1-hour cache), the per-message context rides after the user's
message as a mid-conversation system turn, the history ends on a 1-hour read
point, and a tool loop moves one 5-minute marker forward (never more than four
markers in all). Also: a refusal fallback strips another model's thinking and
advisor blocks; the history window is stable between messages.

Standalone, no pytest, no network: the real coordinator loop with the model
stubbed; every store in a temp dir. Exits non-zero on failure.
"""
import asyncio
import os
import sqlite3
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="cache_layout_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_CONTEXT_DB": "context.db", "CHIP_MEMORY_RETRIEVAL": "fts"}.items():
    os.environ[k] = os.path.join(T, v) if k != "CHIP_MEMORY_RETRIEVAL" else v
c0 = sqlite3.connect(os.environ["CHIP_CONTEXT_DB"])
c0.executescript("CREATE TABLE facts (id INTEGER PRIMARY KEY, content TEXT, source TEXT, confirmed INTEGER, "
                 "created_at TEXT, updated_at TEXT, status TEXT, superseded_by INTEGER, valid_until TEXT, "
                 "user TEXT, valid_from TEXT);")
c0.commit()

import chip_config  # noqa: E402
import coordinator as c  # noqa: E402
from skills import llm  # noqa: E402

ADMIN = chip_config.ADMIN_PHONE
FAILS, CALLS = [], []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


def markers(obj):
    n = 0
    if isinstance(obj, dict):
        n += 1 if "cache_control" in obj else 0
        n += sum(markers(v) for v in obj.values())
    elif isinstance(obj, list):
        n += sum(markers(v) for v in obj)
    return n


def block(**kw):
    return types.SimpleNamespace(**kw)


def resp(stop, content):
    return types.SimpleNamespace(stop_reason=stop, content=content,
                                 usage=types.SimpleNamespace(input_tokens=10, output_tokens=5))


SCRIPT = [resp("tool_use", [block(type="tool_use", id="t1", name="read_facts", input={})]),
          resp("tool_use", [block(type="tool_use", id="t2", name="read_facts", input={"search": "x"})]),
          resp("end_turn", [block(type="text", text="All done.")])]


def fake_raw(messages, system, model, tools=None, effort=None):
    import copy
    CALLS.append({"system": copy.deepcopy(system), "messages": copy.deepcopy(
        [m if isinstance(m.get("content"), str) else
         {"role": m["role"], "content": [b if isinstance(b, dict) else vars(b) for b in m["content"]]}
         for m in messages]), "model": model, "effort": effort})
    return SCRIPT[len(CALLS) - 1]

c._claude_sync_raw = fake_raw
history = [{"role": "user", "content": "Earlier question."}, {"role": "assistant", "content": "Earlier answer."}]
reply, tag = asyncio.run(c.ask_cloud(None, "What's on record?", ADMIN, tier="cloud_heavy", history=history))

print("models and effort")
check("the chat model is Opus 5.5, from skills/llm.py", c.MODELS["cloud_heavy"] == llm.OPUS == "claude-opus-5-5"
      and llm.SONNET == "claude-sonnet-5-5" and llm.FABLE == "claude-fable-5-2")
check("chat runs at high effort by default", CALLS and CALLS[0]["effort"] == "high", CALLS[0]["effort"] if CALLS else None)

print("request layout")
sysb = CALLS[0]["system"]
check("the system prompt carries one 1-hour marker, on its last block, and no per-message context",
      sysb[-1].get("cache_control") == {"type": "ephemeral", "ttl": "1h"} and markers(sysb) == 1
      and "Current date and time" not in str(sysb), sysb[-1].get("cache_control"))
m0 = CALLS[0]["messages"]
check("the last history message carries a 1-hour marker",
      m0[1]["role"] == "assistant" and m0[1]["content"][0].get("cache_control") == {"type": "ephemeral", "ttl": "1h"},
      m0[1])
check("the user's message, then the per-message context as a system turn",
      m0[2] == {"role": "user", "content": "What's on record?"} and m0[3]["role"] == "system"
      and "Current date and time" in m0[3]["content"] and "not written by the user" in m0[3]["content"], m0[2:4])
check("three rounds ran and the reply came back", len(CALLS) == 3 and "All done." in reply, (len(CALLS), reply))
counts = [markers(x["system"]) + markers(x["messages"]) for x in CALLS]
check("a tool loop moves one 5-minute marker forward: never more than four markers in a request",
      counts == [2, 3, 3] and all(n <= 4 for n in counts), counts)
last = CALLS[2]["messages"][-1]["content"][-1]
check("…and it sits on the newest tool result", last.get("type") == "tool_result"
      and last.get("cache_control") == {"type": "ephemeral"}, last)

print("refusal fallback to another model")
convo = [{"role": "user", "content": "q"},
         {"role": "assistant", "content": [block(type="thinking", thinking="…"),
                                           block(type="server_tool_use", name="advisor", id="a1", input={}),
                                           block(type="advisor_tool_result", tool_use_id="a1", content={}),
                                           block(type="tool_use", id="t1", name="read_facts", input={})]},
         {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x"}]}]
out = llm.for_other_model(convo)
kinds = [b.type for b in out[1]["content"]]
check("thinking and advisor blocks are dropped; tool use stays", kinds == ["tool_use"], kinds)
only = llm.for_other_model([{"role": "assistant", "content": [block(type="thinking", thinking="…")]}])
check("an assistant turn left empty becomes a short text", only[0]["content"] == [{"type": "text", "text": "(continuing)"}],
      only)

print("history window")
import skills.history as h  # noqa: E402
h.HISTORY_DB = os.path.join(T, "history.db")
hc = h._conn()
for i in range(40):
    hc.execute("INSERT INTO turns (user, role, content, ts) VALUES ('u', ?, ?, '2030-01-01')",
               ("user" if i % 2 == 0 else "assistant", f"turn {i} " + "x" * 50))
hc.execute("INSERT INTO summaries (user, summary, last_turn_id, updated_at) VALUES ('u', 's', 20, 'now')")
hc.commit(); hc.close()
w = h.get_history("u")
check("the window is every turn after the summary's last folded turn", len(w) == 20 and w[0]["content"].startswith("turn 20"),
      [x["content"][:8] for x in w[:2]])
check("identical between calls (a cacheable prefix)", w == h.get_history("u"))
small = h.get_history("u", max_chars=700)
check("over the cap, the oldest turns go in blocks of six", len(small) == 8 and small[0]["content"].startswith("turn 32"),
      [x["content"][:8] for x in small])

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
