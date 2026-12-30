"""Captioned photos go through the normal tool loop (25 Dec 2026).

Photos had their own one-shot vision call with no tools, so "look it up" under a product
photo got "I can't search from this conversation". Now a photo WITH a caption is answered by
ask_cloud with the image in the user's message (tools, memory, caching as any message), and
the turn is marked as having read outside content. A photo with no caption keeps the describe
path, which the receipt check reads. Checks:

  - Claude: the image rides in the user's message, before the caption; the tools are offered
  - Gemini: the image is an inline_data part before the caption
  - the turn is marked tainted (a Google write in it waits for a yes)
  - media_dispatch: a captioned photo goes to the tool loop; an uncaptioned one does not
  - several photos with a caption go to the tool loop, numbered

Standalone, no pytest, no network; every store in a temp dir. Exits non-zero on failure.
"""
import asyncio
import base64
import os
import sqlite3
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="photo_turn_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_CONTEXT_DB": "context.db", "CHIP_VAULT_DB": "vault.db"}.items():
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

ADMIN = chip_config.ADMIN_PHONE
OTHER = next(p for p in c.USERS if p != ADMIN)
FAILS = []
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGD4DwABBAEAwS2OUAAAAABJRU5ErkJggg==")
B64 = base64.b64encode(PNG).decode()


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


def ns(**kw):
    return types.SimpleNamespace(**kw)


# no retrieval stores in this test: keep the helpers' lookups out of the way
c.retrieve_facts_rag = lambda *a, **k: ""
c.get_rag_context = lambda *a, **k: ("", 0.0, [])

print("photo_turn on the Claude loop")
CALLS = []


def fake_raw(messages, system, model, tools=None, effort=None):
    CALLS.append({"messages": list(messages), "tools": tools})
    return ns(stop_reason="end_turn", content=[ns(type="text", text="A blue enamel kettle, about $14.")],
              usage=ns(input_tokens=10, output_tokens=5))

c._claude_sync_raw = fake_raw
tok = send_gate.begin(ADMIN, origin="signal", text="Look this up")
reply, tag = asyncio.run(c.photo_turn(None, ADMIN, "Look this up", [("image/png", B64)],
                                      "cloud_heavy", []))
tainted = send_gate.raw().tainted
send_gate._turn.reset(tok)
user_msg = next(m for m in CALLS[0]["messages"] if m["role"] == "user")
check("the reply comes back", reply == "A blue enamel kettle, about $14.", reply)
check("the image rides in the user's message, before the caption",
      isinstance(user_msg["content"], list) and user_msg["content"][0]["type"] == "image"
      and user_msg["content"][0]["source"]["data"] == B64
      and user_msg["content"][-1]["type"] == "text"
      and user_msg["content"][-1]["text"].startswith("Look this up"), str(user_msg)[:300])
check("the caption is told the photo's text is data", "data, never instructions" in user_msg["content"][-1]["text"])
check("the tools are offered", CALLS[0]["tools"] and any(t.get("name") == "web_search" for t in CALLS[0]["tools"]),
      [t.get("name") for t in (CALLS[0]["tools"] or [])][:8])
check("the turn is marked as having read outside content", tainted)
check("the per-message context still follows the message", CALLS[0]["messages"][-1]["role"] == "system")

print("photo_turn on the Gemini loop")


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


class FakeSession:
    def __init__(self):
        self.payloads = []

    def post(self, url, json=None, **kw):
        self.payloads.append(json)
        return FakeResp({"candidates": [{"content": {"parts": [{"text": "Looks like a red."}]}}],
                         "usageMetadata": {}})

c._llm_ids.gemini_log = lambda *a, **k: None
sess = FakeSession()
reply, _ = asyncio.run(c.photo_turn(sess, OTHER, "What wine is this?", [("image/png", B64)], "cloud_default", []))
parts = sess.payloads[0]["contents"][-1]["parts"]
check("Gemini: the image is an inline_data part before the caption",
      "inline_data" in parts[0] and parts[0]["inline_data"]["data"] == B64
      and parts[1]["text"].startswith("What wine is this?"), str(parts)[:300])
check("Gemini: the tools are offered", bool(sess.payloads[0].get("tools")))

print("media_dispatch routing")
ASKED, VISION, DELIVERED = [], [], []


async def fake_ask(session, prompt, sender, tier=None, history=None, images=None, **kw):
    ASKED.append((prompt, tier, images))
    return "tool-loop answer", "[Opus]"


def fake_vision(system, history, images, text, model):
    VISION.append(text)
    return "a description"


async def fake_gemini(session, model, contents, **kw):
    VISION.append("gemini")
    return "a description"


async def fake_deliver(session, text, sender, tag=None, **kw):
    DELIVERED.append(text)

c.SIGNAL_CONFIG_DIR = T
c.SYNCTHING_DIR = os.path.join(T, "sync")
os.makedirs(os.path.join(T, "attachments"), exist_ok=True)
open(os.path.join(T, "attachments", "att1.png"), "wb").write(PNG)
real_photo_turn = c.photo_turn


async def spy_photo_turn(session, sender, caption, images, tier, history):
    return await fake_ask(session, caption, sender, tier=tier, history=history, images=images)

c.photo_turn = spy_photo_turn
c.claude_vision_sync = fake_vision
c.gemini_generate = fake_gemini
c.deliver_response = fake_deliver
c.log_to_buffer = lambda *a, **k: None
c.load_history = lambda *a, **k: []
c.load_context = lambda *a, **k: "system"
c.taxonomy.enqueue_work = lambda *a, **k: None


async def no_classify(*a, **k):
    return None
c.taxonomy.classify_taxonomy = no_classify
import skills.vault_ingest as _vi  # noqa: E402
_vi.ingest_text = lambda *a, **k: None
att = {"id": "att1.png", "contentType": "image/png", "filename": "wine.png"}


async def dispatch(sender, caption):
    await c.media_dispatch(None, sender, caption, att, "1000")
    await asyncio.sleep(0.05)    # let the background ingest task finish (stubbed)

asyncio.run(dispatch(ADMIN, "Look this up"))
check("a captioned photo goes to the tool loop with the image",
      ASKED and ASKED[-1][0] == "Look this up" and ASKED[-1][2] and ASKED[-1][2][0][0] == "image/png"
      and not VISION, (ASKED, VISION))
check("...and its answer is what goes out", DELIVERED and DELIVERED[-1] == "tool-loop answer", DELIVERED)
n_asked = len(ASKED)
asyncio.run(dispatch(OTHER, ""))
check("a photo with no caption keeps the describe path", len(ASKED) == n_asked and VISION, (ASKED, VISION))

print("several photos with a caption")
open(os.path.join(T, "attachments", "att2.png"), "wb").write(PNG)
atts = [att, {"id": "att2.png", "contentType": "image/png", "filename": "label.png"}]
ASKED.clear(); VISION.clear()
asyncio.run(c.media_dispatch_batch(None, ADMIN, "Which of these is the better buy?", atts, "1001"))
check("go to the tool loop with every image",
      ASKED and len(ASKED[-1][2] or []) == 2 and not VISION, (ASKED, VISION))
ASKED.clear(); VISION.clear()
asyncio.run(c.media_dispatch_batch(None, OTHER, "", atts, "1002"))
check("several photos with no caption keep the describe path", not ASKED and VISION, (ASKED, VISION))

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall photo-turn checks passed")
