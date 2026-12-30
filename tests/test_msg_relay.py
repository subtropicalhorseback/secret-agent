"""The message relay (25 Dec 2026).

A form of address is the same person, never somebody else to pass the message on to, and a
relay that went out is on record. Checks, with an INVENTED household:

  - a person is found by name or by any alias (case and dots ignored)
  - the recipient may be a several-word alias at the start of the text
  - the summarizer is told the recipient's other names are the same person, and how to
    address them
  - a delivered relay goes into the recipient's own history; an unconfirmed send says so
    and logs nothing
  - the msg_user tool's message goes out AS WRITTEN under
    "From <sender>:", with no model call; the !msg summary is Chip passing it on (never the
    sender's voice), carries none of the sender's other names, has no conversation section
    when there is no history, and a trailing "Note:" paragraph is dropped

Standalone, no pytest, no network. Exits non-zero on failure.
"""
import asyncio
import json
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="msg_relay_")
USERS_FILE = os.path.join(T, "users.json")
json.dump({"bot_number": "+15550000000", "users": {
    "+15550000001": {"name": "Ada", "tier": "admin"},
    "+15550000002": {"name": "Rosa", "tier": "admin", "aliases": ["Rosalind"], "address_as": "Dr. Ortiz"},
    "+15550000003": {"name": "Tim", "tier": "user", "child": True}}}, open(USERS_FILE, "w"))
os.environ["CHIP_USERS_FILE"] = USERS_FILE

import chip_config  # noqa: E402
import skills.history as history  # noqa: E402
history.HISTORY_DB = os.path.join(T, "history.db")
from skills import msg_relay as m  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


ADA, ROSA = "+15550000001", "+15550000002"

print("names and aliases")
check("by name", chip_config.phone_by_name("rosa") == ROSA)
check("by an alias, case and dots ignored",
      all(chip_config.phone_by_name(n) == ROSA for n in ("Dr. Ortiz", "dr ortiz", "ROSALIND")))
check("an unknown name is nobody", chip_config.phone_by_name("Dr. Smith") is None
      and chip_config.phone_by_name("") is None)
check("the form of address, else the name",
      chip_config.address_as(ROSA) == "Dr. Ortiz" and chip_config.address_as(ADA) == "Ada")
check("get_phone gives the canonical name for an alias", m.get_phone("dr. ortiz") == (ROSA, "Rosa"))

print("the recipient at the start of the text")
check("a several-word alias", m.split_recipient("Dr. Ortiz I have a question")
      == ("Dr. Ortiz", "I have a question"))
check("without the dot", m.split_recipient("dr ortiz: lunch at noon") == ("dr ortiz", "lunch at noon"))
check("a plain name", m.split_recipient("rosa the vet called") == ("rosa", "the vet called"))
check("all", m.split_recipient("all heads up") == ("all", "heads up"))
check("an unknown first word stays the recipient", m.split_recipient("bob hello") == ("bob", "hello"))

print("the summarizer's prompt")
PROMPTS = []


class FakeClient:
    def __init__(self, *a, **k):
        self.messages = self

    def create(self, **kw):
        PROMPTS.append(kw["messages"][0]["content"])
        return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text="A question about the key.")],
                                     stop_reason="end_turn")

m.anthropic.Anthropic = FakeClient
m.summarize_sync("Ada", "Rosa", "ask about the spare key", [], None, sender_phone=ADA, recipient_phone=ROSA)
p = PROMPTS[-1]
check("told the recipient's other names are the same person",
      "Dr. Ortiz" in p and "Rosalind" in p and "one and the same person" in p, p[:400])
check("told to address them directly and never ask them to pass it on",
      "directly as Dr. Ortiz" in p and "never ask them to pass anything on" in p, p[:400])
m.summarize_sync("Ada", "Tim", "", [], None, sender_phone=ADA, recipient_phone="+15550000003")
check("no names line for someone with no aliases", "same person" not in PROMPTS[-1])
m.summarize_sync("Rosa", "Ada", "the vet moved to Tuesday", [], None, sender_phone=ROSA, recipient_phone=ADA)
p = PROMPTS[-1]
check("the sender's other names never go in ('<name> (their full name)')",
      "Rosalind" not in p and "Dr. Ortiz" not in p, p[:500])
check("never the sender's voice", "first person" not in p and "never in Rosa's voice" in p, p[:500])
check("no conversation section when there is no history", "RECENT CONVERSATION" not in p, p[:500])
check("told never to mention what it wasn't given", "Never mention what you were or weren't given" in p)
m.summarize_sync("Rosa", "Ada", "", [{"role": "user", "content": "tell Ada the vet moved"}], None,
                 sender_phone=ROSA, recipient_phone=ADA)
check("a conversation section when there is history", "RECENT CONVERSATION" in PROMPTS[-1]
      and "tell Ada the vet moved" in PROMPTS[-1])

print("a note the model wrote to itself")
check("a trailing Note paragraph is dropped",
      m.clean_summary("Rosa says the vet moved.\n\nNote: the recent conversation section was empty.")
      == "Rosa says the vet moved.")
check("...and a bracketed one", m.clean_summary("Rosa asks for eggs.\n\n(Note: no context given)")
      == "Rosa asks for eggs.")
check("a note inside the text stays", m.clean_summary("Note the gate code changed. Rosa says so.")
      == "Note the gate code changed. Rosa says so.")

print("the relay end to end")
SENT = []
SEND_OK = {"v": True}


async def fake_send(session, text, recipient=None, kind=None):
    SENT.append((recipient, text, kind))
    return SEND_OK["v"]

sys.modules["coordinator"] = types.SimpleNamespace(send_signal=fake_send, USERS=chip_config.USERS)
sys.modules["skills.analyze"] = types.SimpleNamespace(get_active_report=lambda s: None)
out, _ = asyncio.run(m.handle_msg(None, ADA, "Dr. Ortiz I have a question about the spare key", "", []))
check("sent to the person the alias names", SENT and SENT[-1][0] == ROSA and SENT[-1][2] == "relay", SENT)
check("the command says it was sent", out == "Sent to Rosa.", out)
check("under 'From <sender>:', no 'asked me to share'",
      SENT[-1][1].startswith("From Ada:\n\n") and "asked me to share" not in SENT[-1][1], SENT[-1][1][:200])


def stored(user):
    import sqlite3
    c = sqlite3.connect(history.HISTORY_DB)
    rows = c.execute("SELECT role, content FROM turns WHERE user=? ORDER BY id", (user,)).fetchall()
    c.close()
    return rows

rows = stored("rosa")
check("the relay is in the recipient's own history",
      rows and rows[-1][0] == "assistant" and rows[-1][1].startswith("[relayed from Ada] ")
      and "A question about the key." in rows[-1][1], rows[-1:])
check("...and nothing in the sender's", stored("ada") == [])
print("the msg_user tool: as written")
n_prompts = len(PROMPTS)
MSG = "Dr. Ortiz, Ada asks whether you can pick up the feed on Friday."
out, _ = asyncio.run(m.relay_as_written(None, ADA, "rosa", MSG))
check("no model call", len(PROMPTS) == n_prompts)
check("the text is the header and the message, unchanged", SENT[-1] == (ROSA, "From Ada:\n\n" + MSG, "relay"),
      SENT[-1])
check("a trailing Note in Chip's own message stays",
      asyncio.run(m.relay_as_written(None, ADA, "rosa", "Feed Friday.\n\nNote: bring the cooler."))
      and SENT[-1][1].endswith("Note: bring the cooler."), SENT[-1])
check("the tool is told not to repeat it", "as written" in out and "don't repeat" in out, out)
check("logged in the recipient's history as sent", stored("rosa")[-1][1].endswith("Note: bring the cooler."))
out, _ = asyncio.run(m.relay_as_written(None, ADA, "bob", "hi"))
check("an unknown recipient is refused", out.startswith("Unknown recipient 'bob'"), out)

print("the tool handler uses the as-written relay")
import inspect  # noqa: E402
import skills.tool_calling as tc  # noqa: E402
src = inspect.getsource(tc)
i = src.index('elif tool_name == "msg_user":')
check("msg_user calls relay_as_written, not the summarizer",
      "msg_relay.relay_as_written(" in src[i:i + 1500] and 'SKILL_REGISTRY["msg"]' not in src[i:i + 1500])

SEND_OK["v"] = False
n_before = len(stored("rosa"))
out, _ = asyncio.run(m.handle_msg(None, ADA, "rosa second note", "", []))
check("an unconfirmed send says it was NOT delivered", "NOT delivered to Rosa" in out, out)
check("...and is not logged as said", len(stored("rosa")) == n_before)

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall relay checks passed")
