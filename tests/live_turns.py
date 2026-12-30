"""Live turn check: real worker loop, real models, captured Signal transport.

NOT part of the standalone suite (no test_ prefix): it calls the real model
APIs (a few cents) and needs the network. It is the check the stubbed tests
cannot make — the FIX-0006 404 passed every stubbed test.

For each inbound message it counts what would have reached the phone and
fails if any message produced more than one outbound message (reactions and
typing indicators excluded). Conversation history, buffers, fact extraction
and taxonomy are stubbed so nothing here lands in a real user's record.

    venv/bin/python3 tests/live_turns.py            # default cases
    venv/bin/python3 tests/live_turns.py "msg" ...  # your own messages, as the admin
    venv/bin/python3 tests/live_turns.py --as NAME "msg" ...   # as another household member
    venv/bin/python3 tests/live_turns.py --signal "msg" ...   # as a Signal message (origin "signal")
    CHIP_LIVE_FULL=1 venv/bin/python3 tests/live_turns.py ...  # print whole replies (default: 300 chars)
    venv/bin/python3 tests/live_turns.py --fresh "msg1" "msg2"  # a conversation from nothing: the
        # history is a temp store that these messages fill (not the person's real recent turns), so a
        # multi-message exchange can be replayed as it happened
    venv/bin/python3 tests/live_turns.py --signal --memory-dir DIR "msg1" ...  # 25 Dec 2026: replay
        # against memory as it stood on another day. DIR holds chip_context.db, chip_history.db and
        # pages/ (e.g. pulled from a nightly backup); temp copies of each are used and the run's
        # turns go into the history copy (implies --fresh, starting from that day's history)

--as implies --signal. A Signal-origin message reaches branches that act on real
state, so with it the harness points the context DB, the herd book and the receipts
record at temp copies and switches off the mail-offer, mail-rule, confirmation and plain heal
approval branches, Google writes and emails (email_me is offered, its send captured and printed). books_decide stays on: its store is the temp receipts
record (4 Dec). Without it, messages carry no origin, as before.
"""
import asyncio
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["CHIP_WORKLOG_DIR"] = tempfile.mkdtemp(prefix="live_turns_")
os.environ["CHIP_BUFFER_DIR"] = tempfile.mkdtemp(prefix="buffer_test_")  # never the real chat buffers
os.environ["CHIP_WORK_DB"] = os.path.join(os.environ["CHIP_WORKLOG_DIR"], "work.db")
# The training log (25 Dec 2026): always a temp DB, so a live test entry never lands in a
# person's real record. The plan workbook is read-only and stays the real one.
os.environ["CHIP_TRAINING_DB"] = os.path.join(os.environ["CHIP_WORKLOG_DIR"], "training.db")
# forms and the job search (27 Dec): a live run never makes a real form or changes a real profile
os.environ["CHIP_FORMS_DB"] = os.path.join(os.environ["CHIP_WORKLOG_DIR"], "forms.db")
os.environ["CHIP_JOB_SEARCH_DB"] = os.path.join(os.environ["CHIP_WORKLOG_DIR"], "job_search.db")
os.environ["CHIP_RESUMES_DB"] = os.path.join(os.environ["CHIP_WORKLOG_DIR"], "resumes.db")
os.environ["CHIP_RESUMES_OUT_DIR"] = os.path.join(os.environ["CHIP_WORKLOG_DIR"], "resumes_out")
os.environ["CHIP_TRAINING_EXPORT_DIR"] = os.path.join(os.environ["CHIP_WORKLOG_DIR"], "documents")
# The shared wine list and media catalog (27 Dec 2026): always temp copies (sqlite backup), so a live
# "we drank it, take it off" or a media edit never changes the real lists.
import sqlite3 as _sq  # noqa: E402
# A prepared copy may be passed in the same variable (e.g. a migration rehearsed on a temp list);
# it is copied too, so the run never writes it either.
for _env, _db in (("CHIP_LISTS_DB", "chip_lists.db"), ("CHIP_MEDIA_DB", "chip_media.db")):
    _src = os.environ.get(_env) or os.path.join(ROOT, "data", "memory", _db)
    os.environ[_env] = os.path.join(os.environ["CHIP_WORKLOG_DIR"], _db)
    if os.path.exists(_src):
        _a, _b = _sq.connect(f"file:{_src}?mode=ro", uri=True), _sq.connect(os.environ[_env])
        _a.backup(_b)
        _b.close()
        _a.close()
SIGNAL = "--signal" in sys.argv or "--as" in sys.argv
if SIGNAL:   # temp copies: a Signal-origin turn may edit memory or the herd book
    import shutil
    _d = os.environ["CHIP_WORKLOG_DIR"]
    for _env, _db in (("CHIP_CONTEXT_DB", "chip_context.db"), ("CHIP_HERD_DB", "chip_herd.db")):
        _src = os.path.join(ROOT, "data", "memory", _db)
        os.environ[_env] = os.path.join(_d, _db)
        if os.path.exists(_src):
            shutil.copy2(_src, os.environ[_env])
    # Receipts: temp record, originals and folder (a prepared temp record may be passed
    # in CHIP_RECEIPTS_DB; never the live one).
    _live_rc = os.path.join(ROOT, "data", "memory", "chip_receipts.db")
    if os.path.abspath(os.environ.get("CHIP_RECEIPTS_DB") or _live_rc) == _live_rc:
        os.environ["CHIP_RECEIPTS_DB"] = os.path.join(_d, "chip_receipts.db")
        if os.path.exists(_live_rc):
            shutil.copy2(_live_rc, os.environ["CHIP_RECEIPTS_DB"])
    # Mail rules (21 Dec 2026): a temp copy of the mail state, so "quiet <sender>" in a
    # live turn never writes a real rule.
    _live_mail = os.path.join(ROOT, "data", "school_mail.json")
    os.environ["CHIP_SCHOOL_MAIL_STATE"] = os.path.join(_d, "school_mail.json")
    if os.path.exists(_live_mail):
        shutil.copy2(_live_mail, os.environ["CHIP_SCHOOL_MAIL_STATE"])
    os.environ.setdefault("CHIP_RECEIPTS_FILES", os.path.join(_d, "receipt_originals"))
    os.environ.setdefault("CHIP_RECEIPTS_DIR", os.path.join(_d, "receipts_out"))
MEMDIR = None
if "--memory-dir" in sys.argv:   # 25 Dec 2026: memory as it stood on another day (temp copies)
    import shutil
    _i = sys.argv.index("--memory-dir")
    if len(sys.argv) <= _i + 1 or not os.path.isfile(os.path.join(sys.argv[_i + 1], "chip_context.db")):
        sys.exit("--memory-dir DIR: DIR must hold chip_context.db (and chip_history.db, pages/)")
    MEMDIR = os.path.abspath(sys.argv[_i + 1])
    _d = os.environ["CHIP_WORKLOG_DIR"]
    os.environ["CHIP_CONTEXT_DB"] = os.path.join(_d, "memory_context.db")
    shutil.copy2(os.path.join(MEMDIR, "chip_context.db"), os.environ["CHIP_CONTEXT_DB"])
    if os.path.isdir(os.path.join(MEMDIR, "pages")):
        os.environ["CHIP_MEMORY_PAGES_DIR"] = os.path.join(_d, "pages")
        shutil.copytree(os.path.join(MEMDIR, "pages"), os.environ["CHIP_MEMORY_PAGES_DIR"])

import aiohttp  # noqa: E402
import coordinator as c  # noqa: E402
import chip_config  # noqa: E402
from skills import worklog  # noqa: E402

ADMIN = chip_config.ADMIN_PHONE
OUT = []          # (recipient, text)
REACT = []


async def raw(session, text, target):
    OUT.append((target, text)); return True


async def file_send(session, filepath, caption, recipient=None, kind=None, _gated=False):
    if not _gated:
        from skills import send_gate
        ok, _k, _w = send_gate.decide(recipient, caption, kind=kind or "file")
        if not ok:
            return False
    OUT.append((recipient, f"[file] {os.path.basename(filepath)} {caption}")); return True


async def reaction(recipient, ts, emoji, remove=False):
    REACT.append(emoji)


async def nothing(*a, **k):
    return None


c._send_signal_raw = raw
c.send_signal_file = file_send
c.send_reaction = reaction
c.send_typing = nothing
_real_log_to_buffer = c.log_to_buffer
c.log_to_buffer = lambda *a, **k: None
c.maybe_extract_facts = nothing
c.taxonomy.enqueue_work = lambda *a, **k: None
import skills.history as _h  # noqa: E402
_h.maybe_summarize = lambda *a, **k: False
FRESH = "--fresh" in sys.argv or MEMDIR is not None
if FRESH:   # 6 Dec 2026: an empty temp history the run's own turns go into (buffers are temp already)
    _h.HISTORY_DB = os.path.join(os.environ["CHIP_WORKLOG_DIR"], "history.db")
    if MEMDIR and os.path.isfile(os.path.join(MEMDIR, "chip_history.db")):
        shutil.copy2(os.path.join(MEMDIR, "chip_history.db"), _h.HISTORY_DB)  # that day's history
    c.log_to_buffer = _real_log_to_buffer
else:
    _h.log_turn = lambda *a, **k: None  # every history write, deferred turns included
if MEMDIR:
    c.CONTEXT_DB = os.environ["CHIP_CONTEXT_DB"]
if SIGNAL:   # branches that act on real state when a message comes from Signal
    from skills import confirmations as _cf, provenance as _pv, school_mail as _sm, self_heal as _sh
    c.CONTEXT_DB = os.environ["CHIP_CONTEXT_DB"]
    _sm.take_offer = lambda *a, **k: None
    # mail rules run for real against the temp mail state (CHIP_SCHOOL_MAIL_STATE above)
    _cf.pending = lambda *a, **k: None
    _sh.parse_approval = lambda *a, **k: None
    _LOCAL_WRITES = {"books_decide", "email_me"}   # books_decide writes only the temp receipts record above
    # email_me (15 Dec 2026) is offered so the model's use of it can be seen, but its one send is
    # captured here: nothing reaches Gmail. Every other mail and Google write stays off.
    from skills import google_tools as _gt

    def _captured_send(raw):
        import base64 as _b64, email as _em
        from email import policy as _pol
        m = _em.message_from_bytes(_b64.urlsafe_b64decode(raw), policy=_pol.default)
        body = m.get_body(("plain",))
        print(f"   [email_me CAPTURED, not sent] subject={m['Subject']!r} "
              f"body={len(body.get_content()) if body else 0} chars "
              f"files={[a.get_filename() for a in m.iter_attachments()]}")
        return {"id": "captured"}
    _gt.API.gmail_send = _captured_send
    _pv_write_allowed = _pv.write_allowed
    _pv.write_allowed = lambda tool=None, *a, **k: tool in _LOCAL_WRITES and _pv_write_allowed(tool)

DEFAULT = ["quick: what is 17 times 23",
           "fix: status",
           "fix: status FIX-0003"]


FAILURE_WORDING = ("failed on my end", "It's in the log", "didn't get a usable answer",
                   "couldn't put an answer together")


async def main(msgs, expect=None, sender=None):
    sender = sender or ADMIN
    fails = []
    async with aiohttp.ClientSession() as s:
        w = asyncio.create_task(c.worker(s))
        for i, m in enumerate(msgs):
            OUT.clear(); REACT.clear()
            pkt = {"sender": sender, "text": m, "ts": str(1000 + i)}
            if SIGNAL:
                pkt["origin"] = "signal"
            await c.message_queue.put(pkt)
            await c.message_queue.join()
            await asyncio.sleep(0.5)
            if "⏳" in REACT:          # deferred: wait for the result turn
                for _ in range(1500):
                    if REACT[-1] in ("✅", "❌"):
                        break
                    await asyncio.sleep(1)
            n = sum(1 for _, t in OUT if not t.startswith("[file]"))
            nf = len(OUT) - n
            print(f"\n>>> {m}\n    {n} message(s) + {nf} attachment(s), reactions {REACT or '-'}")
            for _, t in OUT:
                print("    | " + (t if os.getenv("CHIP_LIVE_FULL") else t[:300]).replace("\n", "\n    | "))
            if n != 1:
                fails.append(f"{m!r}: {n} text messages")
            texts = " ".join(t for _, t in OUT if not t.startswith("[file]"))
            if any(w in texts for w in FAILURE_WORDING):
                fails.append(f"{m!r}: the reply is a failure message")
            # --expect "4|four": any alternative, case-insensitive
            if expect and not any(alt.lower() in texts.lower() for alt in expect.split("|")):
                fails.append(f"{m!r}: the reply does not contain {expect!r}")
        w.cancel()
    v = [r for r in worklog.read(event="send") if r.get("violation")]
    print(f"\ngate violations logged: {len(v)}")
    for r in v:
        print(f"    {r['violation']} | {r['preview'][:80]}")
    if fails or v:
        print("\nFAILED: " + "; ".join(fails + [f"{len(v)} gate violation(s)"]))
        sys.exit(1)
    print("\nall messages answered exactly once")


_args = sys.argv[1:]
_expect = _as = None
while _args[:1] in (["--expect"], ["--as"], ["--signal"], ["--fresh"], ["--memory-dir"]):
    if _args[0] in ("--signal", "--fresh"):
        _args = _args[1:]
        continue
    if len(_args) < 2:
        break
    if _args[0] == "--expect":
        _expect = _args[1]
    elif _args[0] == "--memory-dir":
        pass   # read at import time above
    else:
        _as = chip_config.phone_by_name(_args[1])
        if not _as:
            sys.exit(f"no household member called {_args[1]}")
    _args = _args[2:]
asyncio.run(main(_args or DEFAULT, _expect, _as))
