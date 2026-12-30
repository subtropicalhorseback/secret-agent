#!/usr/bin/env python3
"""The real receive path, end to end, with a planted phrase and an invented key (29 Dec 2026 security triage).

Run:  venv/bin/python3 tests/test_receive_masking.py

coordinator.listen() reads three envelopes from a fake signal-cli daemon (the admin's number, taken from
chip_config at run time and never printed): plain text with a planted phrase and an invented key, an
attachment with a null message, and media_dispatch() gets a long-text attachment carrying the phrase and a
key. Checks: nothing the coordinator prints carries the phrase or the key; the queued turn and the saved and
inbox copies are masked; the turn's notice is waiting for the sender. Nothing is sent; no model is called.
"""

import asyncio
import contextlib
import io
import json
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="receive_mask_test_")
for var, sub in (("CHIP_WORKLOG_DIR", "worklog"), ("CHIP_BUFFER_DIR", "buffer"), ("CHIP_WEBLOG_DIR", "weblog"),
                 ("CHIP_INBOX_DIR", "inbox")):
    os.environ[var] = os.path.join(TMP, sub)
os.environ["CHIP_WEB_DB"] = os.path.join(TMP, "web.db")
os.environ["CHIP_WORK_DB"] = os.path.join(TMP, "work.db")
os.environ["CHIP_TRACE_LOG"] = os.path.join(TMP, "trace.log")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import chip_config          # noqa: E402
import coordinator          # noqa: E402
from skills import secrets_mask  # noqa: E402

FAILS = []


def check(label, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + label)
    if not ok:
        FAILS.append(f"{label}: {detail}")


PHRASE = "zebra quokka planted sentence"
FAKE_KEY = "sk-ant-" + "api03-" + "q" * 40
ADMIN = chip_config.ADMIN_PHONE
assert ADMIN in coordinator.USERS, "the admin is a user"


def envelope(ts, message=None, attachments=None):
    data = {"message": message}
    if attachments:
        data["attachments"] = attachments
    return {"jsonrpc": "2.0", "method": "receive",
            "params": {"envelope": {"sourceNumber": ADMIN, "timestamp": ts, "dataMessage": data}}}


async def fake_daemon(path, lines):
    async def handle(reader, writer):
        await reader.readline()                                     # subscribeReceive
        writer.write((json.dumps({"jsonrpc": "2.0", "result": {}, "id": 0}) + "\n").encode())
        for obj in lines:
            writer.write((json.dumps(obj) + "\n").encode())
        await writer.drain()
        await asyncio.sleep(3600)                                   # stay connected until cancelled
    return await asyncio.start_unix_server(handle, path=path)


async def run_listen():
    sock = os.path.join(TMP, "signal.sock")
    lines = [envelope(1798000000001, message=f"please remember {PHRASE} and {FAKE_KEY} ok"),
             envelope(1798000000002, message=None,
                      attachments=[{"id": "att-null-msg", "contentType": "image/jpeg"}])]
    server = await fake_daemon(sock, lines)
    saved = coordinator.SIGNAL_SOCKET
    coordinator.SIGNAL_SOCKET = sock
    task = asyncio.create_task(coordinator.listen(None))
    try:
        item = await asyncio.wait_for(coordinator.message_queue.get(), timeout=10)
        for _ in range(50):                                         # let the attachment envelope land too
            if any(k[0] == ADMIN for k in coordinator._pending_batches):
                break
            await asyncio.sleep(0.05)
        return item
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        server.close()
        coordinator.SIGNAL_SOCKET = saved


async def run_text_attachment():
    cfg = os.path.join(TMP, "signal_cfg")
    os.makedirs(os.path.join(cfg, "attachments"), exist_ok=True)
    open(os.path.join(cfg, "attachments", "att-long"), "w").write(f"long note: {PHRASE}\nkey {FAKE_KEY}\n")
    saved = (coordinator.SIGNAL_CONFIG_DIR, coordinator.SYNCTHING_DIR)
    coordinator.SIGNAL_CONFIG_DIR, coordinator.SYNCTHING_DIR = cfg, os.path.join(TMP, "syncthing")
    try:
        await coordinator.media_dispatch(None, ADMIN, "", {"id": "att-long", "contentType": "text/x-signal-plain"},
                                         "1798000000003")
        return await asyncio.wait_for(coordinator.message_queue.get(), timeout=5)
    finally:
        coordinator.SIGNAL_CONFIG_DIR, coordinator.SYNCTHING_DIR = saved


out = io.StringIO()
with contextlib.redirect_stdout(out):
    item = asyncio.run(run_listen())
    secrets_mask.take(ADMIN)                                        # clear the first turn's pending notice
    item2 = asyncio.run(run_text_attachment())
log = out.getvalue()

print("-- the receive loop --")
check("the plain message was queued", item.get("sender") == ADMIN and "please remember" in item.get("text", ""))
check("…with the key masked", FAKE_KEY not in item["text"] and secrets_mask.MASK in item["text"])
check("the attachment with a null message was batched, not dropped",
      any(k[0] == ADMIN for k in coordinator._pending_batches))
print("-- the long-text attachment --")
check("the text attachment was re-queued", PHRASE in (item2.get("text") or ""))
check("…masked", FAKE_KEY not in item2["text"] and secrets_mask.MASK in item2["text"])
saved_files = [os.path.join(dp, f) for dp, _, fs in os.walk(os.path.join(TMP, "syncthing")) for f in fs]
check("the saved copy is masked", saved_files and all(FAKE_KEY not in open(p, errors="replace").read()
                                                       for p in saved_files), len(saved_files))
inbox_files = [os.path.join(dp, f) for dp, _, fs in os.walk(os.environ["CHIP_INBOX_DIR"]) for f in fs]
check("the inbox copy exists and is masked", inbox_files and all(FAKE_KEY not in open(p, errors="replace").read()
                                                                 for p in inbox_files), len(inbox_files))
check("the turn's key notice is waiting for the sender", bool(secrets_mask.take(ADMIN)))
print("-- what the coordinator printed --")
check("the planted phrase never reached the log", PHRASE not in log)
check("the invented key never reached the log", FAKE_KEY not in log and "q" * 40 not in log)
check("the admin's number never reached the log", ADMIN not in log and ADMIN.lstrip("+") not in log)
check("the receive line shows a length", "chars" in log)

coordinator._pending_batches.clear()
import shutil  # noqa: E402
shutil.rmtree(TMP, ignore_errors=True)
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
