"""Vault routing: whole-word phrases, and never a raw vault dump as a reply.

Standalone, no pytest. Vault phrases come from the loaded routing constants at
run time (no household vocabulary here). Model calls and RAG are stubbed.
Exits non-zero on failure.
"""
import asyncio
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="vault_route_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf"}.items():
    os.environ[k] = os.path.join(T, v)
os.environ["CHIP_WEB_DB"] = os.path.join(T, "web.db"); os.environ["CHIP_WORK_DB"] = os.path.join(T, "work.db")

import coordinator as c  # noqa: E402
import chip_config  # noqa: E402

FAILS = []
ADMIN = chip_config.ADMIN_PHONE


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {detail}")


pasted = ("a separate fix should be you automatically knowing when a fix is done "
          "[Chip] FIX-0009 done: sign-in works. Status: built, not verified. "
          "Details: 'fix: status FIX-0009'.")
r = c.quick_route(pasted, ADMIN)
check("a pasted 'Details:' line does not route to the raw vault", (r or {}).get("route") != "vault_only", r)
check("'ls:' only counts at the start of a message", not c._phrase_hit("ls:", "these details: here")
      and c._phrase_hit("ls:", "ls: skills"))
phrases = [p for p in (getattr(c._RC, "VAULT_PHRASES", []) or []) if not p.endswith(":")]
if phrases:
    p = phrases[0]
    r = c.quick_route(f"hey, {p} the thing we talked about last week please", ADMIN)
    check("a real vault phrase in prose still routes as a vault search",
          (r or {}).get("route") == "vault_only", (p, r))
    check("…but not inside another word", not c._phrase_hit(p, "x" + p.replace(" ", "") + "x"))


async def dispatch():
    calls = []

    async def fake_route(session, query, sender):
        return {"route": "vault_only", "intent": "vault_search", "rag_domains": [],
                "context_sections": [], "doc_hints": []}

    async def fake_ask(session, user_text, sender, tier="cloud_default", rag_context=None, **kw):
        calls.append((tier, rag_context))
        return "Here's what the vault says, in a sentence.", "[Opus]"

    c.route = fake_route
    c.get_rag_context = lambda q, d, s, with_facts=True: ("CONFIRMED FACTS:\n- raw fact\nKNOWLEDGE VAULT:\n[doc] raw hit", 0.95, ["doc.pdf"])
    c.retrieve_facts_rag = lambda *a, **k: ""
    c.ask_cloud = fake_ask
    ans, tag = await c.semantic_dispatch(None, ADMIN, "find my notes on the trailer", [], "default")
    return ans, tag, calls

ans, tag, calls = asyncio.run(dispatch())
check("a high-scoring vault question is answered by the model, not dumped",
      "CONFIRMED FACTS" not in ans and calls, (ans, tag))
check("the vault hits are given to the model as context",
      calls and calls[0][1] and "raw hit" in calls[0][1], calls)
check("it uses the user's own model", calls and calls[0][0] == c.USERS[ADMIN]["default_model"], calls)

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
