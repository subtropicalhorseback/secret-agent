"""Tool search for the admin's Claude turns (21 Dec 2026).

With TOOL_SEARCH = "owner", the admin's Claude turns load only tool_calling.CORE_TOOLS;
every other tool goes in the request marked defer_loading and Anthropic's server-side
BM25 tool search finds it inside the same call. Checks: the list shape, nothing leaks
into TOOL_DEFS or Gemini's list, other senders and fixed allowlists are untouched, the
cached system prompt carries one fixed note while the deferred names ride in the
per-message context, a found tool runs, and a pause_turn continues the turn.

Standalone, no pytest, no network: the real coordinator loop with the model stubbed;
every store in a temp dir. Exits non-zero on failure.
"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="tool_search_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_CONTEXT_DB": "context.db"}.items():
    os.environ[k] = os.path.join(T, v)
os.environ["CHIP_MEMORY_RETRIEVAL"] = "fts"
os.environ["CHIP_THREADS_MODE"] = "off"
c0 = sqlite3.connect(os.environ["CHIP_CONTEXT_DB"])
c0.executescript("CREATE TABLE facts (id INTEGER PRIMARY KEY, content TEXT, source TEXT, confirmed INTEGER, "
                 "created_at TEXT, updated_at TEXT, status TEXT, superseded_by INTEGER, valid_until TEXT, "
                 "user TEXT, valid_from TEXT);")
c0.commit()

import chip_config  # noqa: E402
import coordinator as c  # noqa: E402
from skills import tool_calling as tc  # noqa: E402

ADMIN = chip_config.ADMIN_PHONE
OTHER = next(p for p in c.USERS if p != ADMIN)
FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


def ns(**kw):
    return types.SimpleNamespace(**kw)


print("the tool list")
plain = tc.tools_for("admin")
before = json.dumps(tc.TOOL_DEFS, sort_keys=True)
dl = tc.claude_tools("admin", defer=True)
check("defer=False is the plain list", tc.claude_tools("admin", defer=False) == plain)
check("the BM25 tool search tool is added, last",
      dl[-1] == {"type": "tool_search_tool_bm25_20251119", "name": "tool_search_tool_bm25"}, dl[-1])
named = [t for t in dl if "name" in t and t.get("type") is None]
check("core tools load, every other tool is deferred",
      all(bool(t.get("defer_loading")) == (t["name"] not in tc.CORE_TOOLS) for t in named),
      [(t["name"], t.get("defer_loading")) for t in named][:10])
check("the same tools, in the same order", [t["name"] for t in named] == [t["name"] for t in plain])
check("most tools are deferred", len(tc.deferred_names(dl)) >= len(plain) - len(tc.CORE_TOOLS))
# 27 Dec 2026: wine_list is core but shown only in its people's turns (this test has no turn), so
# "exists" means defined, by the core list or an add-on skill
_defined = {t["name"] for t in tc.TOOL_DEFS} | {d["name"] for d in getattr(tc._skills, "DEFS", [])}
check("every core tool exists", tc.CORE_TOOLS <= _defined, tc.CORE_TOOLS - _defined)
check("TOOL_DEFS never carry defer_loading", json.dumps(tc.TOOL_DEFS, sort_keys=True) == before
      and not any("defer_loading" in t for t in tc.TOOL_DEFS))
check("Gemini's list never carries it", "defer_loading" not in json.dumps(tc.gemini_tools("admin")))
check("no deferred tool carries cache_control (a 400)",
      not any(t.get("defer_loading") and "cache_control" in t for t in dl))
check("byte-stable between calls (the core part is the cached prefix)",
      json.dumps(dl, sort_keys=True) == json.dumps(tc.claude_tools("admin", defer=True), sort_keys=True))
tok = tc.ALLOWED_TOOLS.set(frozenset({"read_facts", "search_vault", "web_search"}))
check("a fixed allowlist (a result turn) is never deferred",
      not tc.deferred_names(tc.claude_tools("admin", defer=True)))
tc.ALLOWED_TOOLS.reset(tok)

print("who gets it")
os.environ["CHIP_TOOL_SEARCH"] = "owner"
check("'owner': the admin's own phone", c.tool_search_on(ADMIN))
check("'owner': nobody else", not c.tool_search_on(OTHER))
os.environ["CHIP_TOOL_SEARCH"] = "off"
check("'off': nobody", not c.tool_search_on(ADMIN))

print("a turn with tool search on")
os.environ["CHIP_TOOL_SEARCH"] = "owner"
CALLS, RAN = [], []
DEFERRED = next(n for n in tc.deferred_names(dl) if n not in tc.MEMORY_TOOLS | tc.BOOK_TOOLS)
SCRIPT = [
    ns(stop_reason="pause_turn", content=[ns(type="text", text="Looking.")],
       usage=ns(input_tokens=10, output_tokens=5)),
    ns(stop_reason="tool_use", content=[
        ns(type="server_tool_use", id="srv1", name="tool_search_tool_bm25", input={"query": "the thing"}),
        ns(type="tool_search_tool_result", tool_use_id="srv1",
           content=ns(type="tool_search_tool_search_result", tool_references=[ns(type="tool_reference",
                                                                                 tool_name=DEFERRED)])),
        ns(type="tool_use", id="t1", name=DEFERRED, input={})],
       usage=ns(input_tokens=10, output_tokens=5)),
    ns(stop_reason="end_turn", content=[ns(type="text", text="All done.")],
       usage=ns(input_tokens=10, output_tokens=5)),
]


def fake_raw(messages, system, model, tools=None, effort=None):
    CALLS.append({"system": json.dumps(system), "messages": list(messages), "tools": tools})
    return SCRIPT[len(CALLS) - 1]


async def fake_exec(tool_name, tool_input, **kw):
    RAN.append(tool_name)
    return "ok"

c._claude_sync_raw = fake_raw
tc.execute_tool = fake_exec
reply, _ = asyncio.run(c.ask_cloud(None, "Do the thing.", ADMIN, tier="cloud_heavy", history=[]))
check("the turn finished with the model's reply", "All done." in reply and len(CALLS) == 3, (reply, len(CALLS)))
check("the request carried the deferred list", CALLS and tc.deferred_names(CALLS[0]["tools"])
      and CALLS[0]["tools"][-1].get("name") == "tool_search_tool_bm25")
check("the cached system prompt has the note and the deferred names",
      "MORE TOOLS ON DEMAND" in CALLS[0]["system"] and DEFERRED in CALLS[0]["system"].split("MORE TOOLS")[1])
check("...before the 1-hour marker, still one marker in the system prompt",
      CALLS[0]["system"].count("cache_control") == 1)
ctx = CALLS[0]["messages"][-1]
check("the per-message context doesn't repeat them", ctx["role"] == "system"
      and "tool_search_tool_bm25" not in ctx["content"], str(ctx)[:300])
check("a pause_turn is sent back and the model carries on",
      CALLS[1]["messages"][-1]["role"] == "assistant"
      and CALLS[1]["messages"][-1]["content"] is SCRIPT[0].content)
echoed = CALLS[2]["messages"][-2]
check("the search blocks go back unchanged", echoed["role"] == "assistant" and echoed["content"] is SCRIPT[1].content)
check("the found tool ran", RAN == [DEFERRED], RAN)
q, f = tc.searched_tools(SCRIPT[1])
check("searched_tools reads the query and what was found", q == ["the thing"] and f == [DEFERRED], (q, f))

print("other senders and the flag off")
CALLS.clear(); RAN.clear()
SCRIPT[:] = [ns(stop_reason="end_turn", content=[ns(type="text", text="Hi.")],
                usage=ns(input_tokens=10, output_tokens=5))] * 2
asyncio.run(c.ask_cloud(None, "Hello.", OTHER, tier="cloud_heavy", history=[]))
check("another sender's Claude turn loads every tool", CALLS and not tc.deferred_names(CALLS[0]["tools"])
      and "MORE TOOLS ON DEMAND" not in CALLS[0]["system"])
CALLS.clear()
os.environ["CHIP_TOOL_SEARCH"] = "off"
asyncio.run(c.ask_cloud(None, "Hello.", ADMIN, tier="cloud_heavy", history=[]))
check("flag off: the admin's turn loads every tool", CALLS and not tc.deferred_names(CALLS[0]["tools"])
      and not any(t.get("name") == "tool_search_tool_bm25" for t in CALLS[0]["tools"]))

print()
if FAILS:
    print(f"FAILED {len(FAILS)}:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("all tool-search checks passed")
