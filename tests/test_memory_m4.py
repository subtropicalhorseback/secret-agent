#!/usr/bin/env python3
"""
Memory M4 (21 Dec 2026): recall reads the conversation, and the prompt diet.

- recall_query joins the message, the person's previous message and Chip's last reply;
- facts go in once (get_rag_context with_facts=False where the caller injects them);
- the vault's automatic injection has a calibrated cosine floor (RAG_THRESHOLD 0.58);
- the media catalog goes in only when the conversation is about books, film or TV;
- owner_only skill tools are offered only in the admin's own turns;
- Gemini: systemInstruction holds only the stable prompt, the per-message context rides
  after the message in the user's turn (implicit caching);
- the context block shows thread notes when they're on, the old summary otherwise.
Standalone, no network (the aiohttp session and retrieval are faked), invented text.
"""
import asyncio
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="memory_m4_")
for k, v in {"CHIP_WORKLOG_DIR": "worklog", "CHIP_BUFFER_DIR": "buffers", "CHIP_WEBLOG_DIR": "weblog",
             "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db", "CHIP_OUTBOX_DIR": "outbox"}.items():
    os.environ[k] = os.path.join(TMP, v)
os.environ["CHIP_THREADS_MODE"] = "off"

import coordinator as c  # noqa: E402
import chip_config  # noqa: E402
from skills import call_logger, history, threads, skill_loader, send_gate, llm  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  [{str(detail)[:300]}]" if not cond else ""))
    if not cond:
        FAILS.append(name)


history.HISTORY_DB = os.path.join(TMP, "history.db")
history._conn().close()
ADMIN = chip_config.ADMIN_PHONE
OTHER_ADMIN = next((p for p, u in chip_config.USERS.items() if u.get("tier") == "admin" and p != ADMIN), None)
NAME = chip_config.USERS[ADMIN]["name"].lower()

print("the recall query")
hist = [{"role": "user", "content": "Which example lamp fits under a loft shelf? " + "x" * 400},
        {"role": "assistant", "content": "The example Lantern 125 is lower and wider. " + "y" * 900}]
q = c.recall_query("go ahead", hist)
check("starts with the message", q.startswith("go ahead"), q[:40])
check("carries the end of the previous message, trimmed",
      "x" * 50 in q and len(q.split("\n")[1]) <= c.RECALL_PREV_CHARS, len(q.split("\n")[1]))
check("carries the start of Chip's last reply, trimmed",
      "example Lantern 125" in q and len(q.split("\n")[2]) <= c.RECALL_REPLY_CHARS)
check("no history: just the message", c.recall_query("hello there", []) == "hello there")

print("facts go in once")
calls = {"facts": 0, "rag": []}
real_rf, real_rr = c.retrieve_facts_rag, c.retrieve_rag
c.retrieve_facts_rag = lambda *a, **k: (calls.__setitem__("facts", calls["facts"] + 1), "a fact")[1]
c.retrieve_rag = lambda q, domain=None, top_k=5, min_cos=None: (calls["rag"].append(min_cos), ("vault", 0.7, ["f"]))[1]
ctx, _, _ = c.get_rag_context("q", None, ADMIN, False)
check("with_facts=False: no facts lookup, no CONFIRMED FACTS block",
      calls["facts"] == 0 and "CONFIRMED FACTS" not in ctx, ctx)
ctx, _, _ = c.get_rag_context("q", None, ADMIN)
check("default still includes them (archive, skills)", calls["facts"] == 1 and "CONFIRMED FACTS" in ctx)
check(f"the vault's automatic injection asks for cosine >= {c.RAG_THRESHOLD}",
      calls["rag"] == [c.RAG_THRESHOLD, c.RAG_THRESHOLD] and c.RAG_THRESHOLD == 0.58, calls["rag"])
c.retrieve_facts_rag, c.retrieve_rag = real_rf, real_rr
src = open(os.path.join(ROOT, "coordinator.py")).read()
check("the three callers that inject facts themselves pass with_facts=False",
      src.count("get_rag_context, payload, None, sender, False)") == 2
      and "get_rag_context, rag_query, domain, sender, False)" in src)
check("and they retrieve facts with the recall query",
      src.count("retrieve_facts_rag, _rq, 8, sender") == 2 and "retrieve_facts_rag, recall_q, 8, sender" in src)

print("the media catalog")
check("a TV question wants it", c.wants_catalog("Would we enjoy the tv show Example Bay?"))
check("a follow-up wants it through the person's previous message",
      c.wants_catalog("The second was our favorite.", [
          {"role": "user", "content": "Find us a new show"},
          {"role": "assistant", "content": "Here are three you might like."}]))
check("a follow-up wants it through a clearly-media reply",
      c.wants_catalog("The second was our favorite.", [
          {"role": "user", "content": "Anything new?"},
          {"role": "assistant", "content": "Here are three series you might like."}]))
check("a reply's everyday 'recommends' doesn't pull the catalog",
      not c.wants_catalog("How long should the example steak rest?", [
          {"role": "user", "content": "How long will the example lasagna take?"},
          {"role": "assistant", "content": "About five hours; the recipe recommends resting it, and read the "
                                           "label on the pasta, it shows the time."}]))
check("a recipe question doesn't", not c.wants_catalog("How long does the example lasagna bake?"))
check("'max temperature' isn't a streaming service", not c.wants_catalog("What is the max temperature?"))
real_cat = c._get_media_catalog
c._get_media_catalog = lambda sender: "[BOOK] Example Title — 9/10"
_, semi, _ = c.load_context_blocks(ADMIN, catalog=False)
check("catalog=False leaves it out", semi == "", semi)
_, semi, _ = c.load_context_blocks(ADMIN)
check("catalog=True (default) keeps it", "Example Title" in semi, semi)
c._get_media_catalog = real_cat

print("owner-only tools")
check("email_me, mail_rule, herd_add and herd_update are owner_only",
      {"email_me", "mail_rule", "herd_add", "herd_update"} <= skill_loader.OWNER_ONLY, skill_loader.OWNER_ONLY)
tok = send_gate.begin(ADMIN, "1", internal=False, text="hi", origin="signal")
mine = {d["name"] for d in skill_loader.visible_defs("admin")}
send_gate.end(tok)
check("the admin's own turn is offered them", "mail_rule" in mine, sorted(mine)[:10])
if OTHER_ADMIN:
    tok = send_gate.begin(OTHER_ADMIN, "1", internal=False, text="hi", origin="signal")
    theirs = {d["name"] for d in skill_loader.visible_defs("admin")}
    held = skill_loader.withheld_writes("admin")
    send_gate.end(tok)
    check("another admin's turn is not", not (theirs & skill_loader.OWNER_ONLY), theirs & skill_loader.OWNER_ONLY)
    check("…nor told they're held back", not (set(held) & skill_loader.OWNER_ONLY), held)
    check("…other admin tools still are", len(theirs) > 10)

print("Gemini: stable systemInstruction, per-message context after the message")


class FakeAioResp:
    def __init__(self, data):
        self._d = data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    async def json(self):
        return self._d


class FakeSession:
    def __init__(self):
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append(json)
        return FakeAioResp({"candidates": [{"content": {"parts": [{"text": "Fine."}]}, "finishReason": "STOP"}],
                            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2}})


real_log = call_logger.log_model_call
call_logger.log_model_call = lambda **kw: None
try:
    s = FakeSession()
    sender = OTHER_ADMIN or ADMIN
    out = asyncio.run(c.ask_cloud(s, "How is the example garden?", sender, tier="cloud_neon",
                                  rag_facts="The example garden has six beds.",
                                  history=[{"role": "user", "content": "earlier"},
                                           {"role": "assistant", "content": "earlier reply"}]))
    p = s.calls[0]
    sysi = p["systemInstruction"]["parts"][0]["text"]
    last = p["contents"][-1]
    check("the model answered", out[0].startswith("Fine"), out)
    check("systemInstruction has no clock and no per-message facts",
          "Current date and time" not in sysi and "six beds" not in sysi, sysi[-300:])
    check("the user's turn is the message, then the context",
          last["role"] == "user" and last["parts"][0]["text"] == "How is the example garden?"
          and last["parts"][1]["text"].startswith("CONTEXT FOR THIS MESSAGE")
          and "Current date and time" in last["parts"][1]["text"] and "six beds" in last["parts"][1]["text"],
          last)
    check("history goes before it unchanged", p["contents"][0]["parts"][0]["text"] == "earlier")
finally:
    call_logger.log_model_call = real_log

print("the context block: thread notes when on, the old summary when off")
hc = history._conn()
hc.execute("INSERT INTO summaries (user, summary, last_turn_id, updated_at) VALUES (?,?,0,'x')",
           (NAME, "OLD-SUMMARY-TEXT"))
hc.commit()
hc.close()
_, _, vol = c.load_context_blocks(ADMIN)
check("flag off: CONVERSATION MEMORY from the summary", "OLD-SUMMARY-TEXT" in vol and "RECENT THREADS" not in vol)
os.environ["CHIP_THREADS_MODE"] = "on"
threads._mode_cache["t"] = 0.0
threads.init(NAME, 0)
tc = threads._conn()
from datetime import datetime  # noqa: E402
now = datetime.now().isoformat(timespec="seconds")
tc.execute("INSERT INTO threads (user, title, status, note, first_turn_id, last_turn_id, first_ts, last_ts, "
           "created_at, updated_at) VALUES (?, 'Example orchard', 'open', 'Planning six example trees.', 1, 1, "
           "?, ?, ?, ?)", (NAME, now, now, now, now))
tc.commit()
tc.close()
_, semi, vol = c.load_context_blocks(ADMIN, thread_extra=[(99, "Older match", "settled", "2026-01-01T00:00:00",
                                                          "From long ago.")])
check("flag on: RECENT THREADS replaces the summary, in the cached semi block",
      "RECENT THREADS" in semi and "Example orchard" in semi and "OLD-SUMMARY-TEXT" not in semi + vol
      and "Example orchard" not in vol, semi[-500:])
check("matched older threads ride in the per-message context, not the cached block",
      "EARLIER THREADS THAT MATCH" in vol and "Older match" in vol and "Older match" not in semi)
_, semi2, _ = c.load_context_blocks(ADMIN, thread_extra=[(98, "Another match", "open", "2026-02-01T00:00:00",
                                                          "Different.")])
check("a different match leaves the cached block byte-identical", semi2 == semi)
os.environ["CHIP_THREADS_MODE"] = "off"
threads._mode_cache["t"] = 0.0

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: " + ", ".join(FAILS))
    sys.exit(1)
print("ALL PASS")
