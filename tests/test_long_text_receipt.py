"""Signal's long-message attachment is the message, never a receipt (6 Dec 2026).

Signal sends a long message as a cut-off body plus the full text in a text/x-signal-plain
attachment. When the text mentions "receipt", that attachment must not go to the receipt
reader as a picture, and the message must get its answer. Standalone, no pytest: the real coordinator worker, Signal
captured, the model stubbed, the Signal attachment dir and syncthing/media in a temp dir,
invented text. Exits non-zero on failure."""
import asyncio
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="long_text_receipt_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "SIGNAL_CONFIG_DIR": "signal"}.items():
    os.environ[k] = os.path.join(T, v)
os.makedirs(os.path.join(T, "signal", "attachments"))

import coordinator as c  # noqa: E402
import chip_config  # noqa: E402
import skills.history as hist  # noqa: E402
from skills import receipts as rc  # noqa: E402

c.SYNCTHING_DIR = os.path.join(T, "syncthing")
ADMIN = chip_config.ADMIN_PHONE
FAILS, SENT, DISPATCHED, READ = [], [], [], []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


async def raw(session, text, target):
    SENT.append(text)
    return True


async def nothing(*a, **k):
    return None

c._send_signal_raw = raw
c.send_reaction = nothing
c.send_typing = nothing
c.maybe_extract_facts = nothing
c.taxonomy.enqueue_work = lambda *a, **k: None
hist.log_turn = lambda *a, **k: None
hist.maybe_summarize = lambda *a, **k: False
rc.photo_reply = lambda *a, **k: READ.append(a) or "Receipt held as 2026 #99"


async def dispatch(session, sender, payload, history, length, ctx=""):
    DISPATCHED.append(payload)
    return "Read it. Here is the short version.", "[Opus]"

c.semantic_dispatch = dispatch

FULL = ("Wellness summary as of a Friday. Keep the receipt for every purchase. "
        + "Plenty of detail follows. " * 120 + "THE LAST LINE.")
BODY = FULL[:2000]


def attach(att_id, text):
    with open(os.path.join(T, "signal", "attachments", att_id), "w") as f:
        f.write(text)
    return {"id": att_id, "contentType": "text/x-signal-plain"}


async def main():
    workers = [asyncio.create_task(c.worker(None)) for _ in range(2)]
    await asyncio.sleep(0.05)

    print("a long message that mentions \"receipt\"")
    await c.message_queue.put({"sender": ADMIN, "text": BODY, "attachment": attach("long1", FULL),
                               "ts": "1", "origin": "signal"})
    await asyncio.wait_for(c.message_queue.join(), timeout=30)
    check("the receipt reader is never called", not READ, READ)
    check("the whole message goes to the chat turn, end included",
          any("THE LAST LINE." in p for p in DISPATCHED), [p[-80:] for p in DISPATCHED])
    check("it is answered", any("short version" in s for s in SENT), SENT)
    check("no receipt reply", not any("Receipt" in s for s in SENT), SENT)

    print("the batch path: the long text alone is answered as text")
    DISPATCHED.clear()
    await c.media_dispatch_batch(None, ADMIN, BODY, [attach("long2", FULL + " BATCH.")], "2")
    await asyncio.wait_for(c.message_queue.join(), timeout=30)
    check("re-queued as the full message", any("BATCH." in p for p in DISPATCHED), [p[-80:] for p in DISPATCHED])

    print("split_long_text")
    photo = {"id": "p1", "contentType": "image/jpeg"}
    files, long_ = c.split_long_text([attach("long3", "full text"), photo])
    check("keeps the real files and returns the full text", files == [photo] and long_ == "full text",
          (files, long_))
    check("a MIME with parameters still counts as the long text",
          c.split_long_text([{"id": "long3", "contentType": "text/x-signal-plain; charset=utf-8"}])[0] == [])

    for w in workers:
        w.cancel()


asyncio.run(main())
print(f"\n{'FAILED: ' + '; '.join(FAILS) if FAILS else 'all checks passed'}")
sys.exit(1 if FAILS else 0)
