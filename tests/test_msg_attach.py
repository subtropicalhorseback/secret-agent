"""msg_user_file sends a file Chip made, unchanged, to a household member (FIX-0022).

Checks: files resolve only inside the documents folder (a traversal, an absolute path
outside it and a symlink out of it are refused), an oversize file is refused, the
send to the child user carries the exact bytes of the source file, today's Chile
lesson is picked by code (lesson 15, not 1; the newest copy), a scheduled job can
send only to its own person, and a non-admin's own message can't use the tool.
Standalone, no pytest, no network: the coordinator's file send is a fake that reads
the file it is handed. Household names come from chip_config. Exits non-zero on failure.
"""
import asyncio
import hashlib
import os
import sys
import tempfile
import types
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="msg_attach_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_DOC_DIR": "documents"}.items():
    os.environ[k] = os.path.join(T, v)
DOCS = os.environ["CHIP_DOC_DIR"]
OUTSIDE = os.path.join(T, "outside")
os.makedirs(DOCS)
os.makedirs(OUTSIDE)
# FIX-0023: the pipeline's record and PDF folder are temp too (never the real grounded DB)
os.environ["CHIP_GROUNDED_DB"] = os.path.join(T, "grounded.db")
os.environ["CHIP_CHILE_PDF_DIR"] = os.path.join(T, "chile_pdf")
os.makedirs(os.environ["CHIP_CHILE_PDF_DIR"])

SENT = []      # (recipient, path, bytes, caption, kind)


async def fake_send_file(session, filepath, caption, recipient=None, kind=None, _gated=False):
    with open(filepath, "rb") as f:
        SENT.append((recipient, filepath, f.read(), caption, kind))
    return True

sys.modules["coordinator"] = types.SimpleNamespace(send_signal_file=fake_send_file)

import chip_config  # noqa: E402
from skills import msg_attach as ma, send_gate, skill_loader  # noqa: E402
from skills.chile import syllabus, tools as chile_tools  # noqa: E402

FAILS = []


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        FAILS.append(what)


def write(path, n, seed):
    data = (b"%PDF-1.4\n" + hashlib.sha256(seed.encode()).digest() * (n // 32 + 1))[:n]
    with open(path, "wb") as f:
        f.write(data)
    return data


ADMIN = chip_config.ADMIN_PHONE
OTHERS = [p for p in chip_config.USERS if p != ADMIN]
CHILD = next((p for p in OTHERS if chip_config.is_child(p)), OTHERS[0] if OTHERS else None)
if CHILD is None or chip_config.USERS[CHILD]["tier"] == "admin":
    print("FAIL no non-admin household member in config to test with")
    sys.exit(1)
CHILD_NAME = chip_config.name_by_phone(CHILD)
ADMIN_NAME = chip_config.name_by_phone(ADMIN)

report = write(os.path.join(DOCS, "20300322_120000_report.pdf"), 4000, "report")
write(os.path.join(OUTSIDE, "secret.pdf"), 3000, "secret")
os.symlink(os.path.join(OUTSIDE, "secret.pdf"), os.path.join(DOCS, "link.pdf"))
write(os.path.join(DOCS, "big.pdf"), 6000, "big")


def refused(names, label):
    try:
        ma.resolve(names)
        check(False, f"{label} is refused")
    except Exception as e:
        check(type(e).__name__ == "UploadRefused", f"{label} is refused ({e})")


# 1. resolution: inside the documents folder only
got = ma.resolve(["20300322_120000_report.pdf"])
check(len(got) == 1 and got[0][0] == os.path.realpath(os.path.join(DOCS, "20300322_120000_report.pdf")),
      "a file in the documents folder resolves")
refused(["../outside/secret.pdf"], "a ../ traversal")
refused([os.path.join(OUTSIDE, "secret.pdf")], "an absolute path outside the documents folder")
refused(["/etc/passwd"], "a system file")
refused(["link.pdf"], "a symlink out of the documents folder")
refused([], "no file at all")

# 2. oversize
_max = ma.MAX_BYTES
ma.MAX_BYTES = 5000
refused(["big.pdf"], "a file over the size cap")
ma.MAX_BYTES = _max


async def run_tool(turn_sender, inp, internal=False, job=None, origin="signal"):
    tok = send_gate.begin(turn_sender, "1", internal=internal, text="test", origin=origin, job=job)
    try:
        avail = ma.chip_available()
        res = await ma.chip_tool("msg_user_file", inp, sender=turn_sender,
                                 tier=chip_config.USERS[turn_sender]["tier"], session=None)
    finally:
        send_gate.end(tok)
    return avail, res

JOB = ("job_test", "test-lesson-job")

# 3. a scheduled job for the child sends him the exact bytes
SENT.clear()
avail, res = asyncio.run(run_tool(CHILD, {"recipient": CHILD_NAME, "message": "Here you go",
                                          "files": ["20300322_120000_report.pdf"]},
                                  internal=True, job=JOB, origin="scheduled_job"))
check(avail, "offered in a scheduled job's turn for a non-admin")
check(len(SENT) == 1 and SENT[0][0] == CHILD and SENT[0][4] == "file", f"one file send to the child ({res})")
check(SENT and SENT[0][2] == report and hashlib.sha256(SENT[0][2]).hexdigest() ==
      hashlib.sha256(open(os.path.join(DOCS, "20300322_120000_report.pdf"), "rb").read()).hexdigest(),
      "the send carries the source file's exact bytes")
check(SENT and SENT[0][3] == "Here you go", "the message is the caption, as written")
check("no text" in res, "the model is told the job's reply is already sent")

# 4. the job can't send to anyone else
SENT.clear()
_, res = asyncio.run(run_tool(CHILD, {"recipient": ADMIN_NAME, "message": "hi",
                                      "files": ["20300322_120000_report.pdf"]},
                              internal=True, job=JOB, origin="scheduled_job"))
check(not SENT and res.startswith("Not sent"), "a job turn can't send to someone other than its person")

# 5. a non-admin's own message: not offered, not run
SENT.clear()
avail, res = asyncio.run(run_tool(CHILD, {"recipient": CHILD_NAME, "message": "hi",
                                          "files": ["20300322_120000_report.pdf"]}))
check(not avail and not SENT and res.startswith("Not sent"), "a non-admin's own message can't use it")

# 6. an internal turn that is not a job (a follow-up) is not a job
SENT.clear()
avail, res = asyncio.run(run_tool(CHILD, {"recipient": CHILD_NAME, "message": "hi",
                                          "files": ["20300322_120000_report.pdf"]}, internal=True))
check(not avail and not SENT, "a non-admin follow-up turn can't use it")

# 7. an admin's turn sends to the child; a stranger and a traversal are refused
SENT.clear()
avail, res = asyncio.run(run_tool(ADMIN, {"recipient": CHILD_NAME, "message": "for you",
                                          "files": ["20300322_120000_report.pdf"]}))
check(avail and len(SENT) == 1 and SENT[0][0] == CHILD and SENT[0][2] == report, f"admin → child sent ({res})")
SENT.clear()
_, res = asyncio.run(run_tool(ADMIN, {"recipient": "nobody-here", "message": "x",
                                      "files": ["20300322_120000_report.pdf"]}))
check(not SENT and res.startswith("Not sent"), "a recipient outside the household is refused")
_, res = asyncio.run(run_tool(ADMIN, {"recipient": CHILD_NAME, "message": "x",
                                      "files": ["../outside/secret.pdf"]}))
check(not SENT and res.startswith("Not sent"), f"a traversal through the tool is refused ({res})")

# 8. today's Chile lesson, picked by code
lesson1 = write(os.path.join(DOCS, "20300322_085900_chile-curriculum-lesson-1-intro.pdf"), 1000, "l1")
write(os.path.join(DOCS, "20300322_090100_chile-curriculum-lesson-15-review.pdf"), 1000, "old15")
lesson15 = write(os.path.join(DOCS, "20300322_090400_chile-curriculum-lesson-15-review.pdf"), 1200, "new15")
write(os.path.join(DOCS, "20300321_090100_chile-curriculum-lesson-15-review.pdf"), 900, "yday")
_load, _today = syllabus.load, syllabus.lesson_today
syllabus.load = lambda data=None: {"course": {"interim_last_lesson": 15}}
LESSON = {"n": 15}
syllabus.lesson_today = lambda today, data=None: dict(LESSON) if LESSON else None
try:
    p, why = chile_tools.todays_lesson_pdf(date(2030, 3, 22))
    check(p and os.path.basename(p) == "20300322_090400_chile-curriculum-lesson-15-review.pdf",
          f"today's lesson is lesson 15's newest copy dated today ({p and os.path.basename(p)})")
    SENT.clear()
    _orig = chile_tools.todays_lesson_pdf
    chile_tools.todays_lesson_pdf = lambda today=None, *a, **k: _orig(date(2030, 3, 22), *a, **k)
    _, res = asyncio.run(run_tool(CHILD, {"recipient": CHILD_NAME, "message": "Today's lesson",
                                          "chile_lesson_today": True},
                                  internal=True, job=JOB, origin="scheduled_job"))
    check(len(SENT) == 1 and SENT[0][2] == lesson15 and SENT[0][2] != lesson1,
          f"chile_lesson_today sends that file byte-for-byte ({res})")
    LESSON = None
    SENT.clear()
    _, res = asyncio.run(run_tool(CHILD, {"recipient": CHILD_NAME, "message": "x",
                                          "chile_lesson_today": True},
                                  internal=True, job=JOB, origin="scheduled_job"))
    check(not SENT and "not a lesson day" in res, f"no lesson today = nothing sent ({res})")
    check("no text" in res, "a job run with no lesson is told to end with no text")
    LESSON = {"n": 16}
    p, why = _orig(date(2030, 3, 25))
    check(p is None and "pipeline" in why, "a pipeline lesson is reported, not guessed")
    chile_tools.todays_lesson_pdf = _orig
finally:
    syllabus.load, syllabus.lesson_today = _load, _today

# 9. the loader finds the skill and lets a non-admin's job turn see it
check("msg_attach" in skill_loader.candidates(), "the skill loader finds msg_attach")
check(ma.CHIP_TOOLS[0].get("any_user") and not ma.CHIP_TOOLS[0].get("write"),
      "any_user (gated in code), not a write tool (scheduled turns hold writes back)")

# 10. pipeline lessons (FIX-0023): the build the shared folder got, from data/chile/pdf
from skills.chile import build as chile_build  # noqa: E402
from skills.grounded import store  # noqa: E402
PDF = os.environ["CHIP_CHILE_PDF_DIR"]
gc = store.connect()


def lesson_row(n, v, status, reason, drive=None, signal=None):
    path = os.path.join(PDF, f"lesson-{n:03d}-t-{v}.pdf")
    data = write(path, 1500 + v, f"lesson{n}v{v}")
    did = f"chile-{n}-v{v}"
    gc.execute("INSERT INTO chile_lessons (n, version, deliver_on, status, reason, draft_id, pdf_path, pdf_sha256, "
               "built_at, dated, run_id, sources_json) VALUES (?,?,?,?,?,?,?,?,?,0,'r','[]')",
               (n, v, "2030-03-25", status, reason, did, path, hashlib.sha256(data).hexdigest(), "t"))
    for ch, st in (("signal", signal), ("drive", drive)):
        if st:
            gc.execute("INSERT INTO deliveries (draft_id, channel, status, ref, at) VALUES (?,?,?,?,?)",
                       (did, ch, st, "", "t"))
    gc.commit()
    return path, data


async def job_send(inp):
    SENT.clear()
    return (await run_tool(CHILD, inp, internal=True, job=JOB, origin="scheduled_job"))[1]

LESSON_ARGS = {"recipient": CHILD_NAME, "message": "Today's lesson", "chile_lesson_today": True}
_load, _today = syllabus.load, syllabus.lesson_today
syllabus.load = lambda data=None: {"course": {"interim_last_lesson": 15}}
LESSON = {"n": 16}
syllabus.lesson_today = lambda today, data=None: dict(LESSON) if LESSON else None
try:
    lesson_row(16, 1, "built", chile_build.SHADOW, drive="shadow", signal="shadow")
    res = asyncio.run(job_send(LESSON_ARGS))
    check(not SENT and "shadow" in res and "no text" in res, f"a shadow build sends nothing ({res})")
    lesson_row(16, 2, "held_privacy", "privacy", drive="held", signal="sent")
    res = asyncio.run(job_send(LESSON_ARGS))
    check(not SENT and "not been delivered" in res, f"a held build sends nothing ({res})")
    lesson_row(16, 3, "delivered_partial", None, drive="failed", signal="sent")
    res = asyncio.run(job_send(LESSON_ARGS))
    check(not SENT, f"a build Drive never got (delivered_partial, drive failed) sends nothing ({res})")
    p4, d4 = lesson_row(16, 4, "delivered", None, drive="sent", signal="sent")
    res = asyncio.run(job_send(LESSON_ARGS))
    check(len(SENT) == 1 and SENT[0][0] == CHILD and SENT[0][2] == d4 and SENT[0][2] == open(p4, "rb").read()
          and hashlib.sha256(SENT[0][2]).hexdigest() == gc.execute(
              "SELECT pdf_sha256 FROM chile_lessons WHERE n=16 AND version=4").fetchone()[0],
          f"the delivered pipeline PDF goes out hash-identical to the file and the record ({res})")
    p5, d5 = lesson_row(16, 5, "delivered", None, drive="sent", signal="sent")
    res = asyncio.run(job_send(LESSON_ARGS))
    check(len(SENT) == 1 and SENT[0][2] == d5, "with two delivered versions, the later Drive delivery is sent")
    open(p5, "ab").write(b"tampered")
    res = asyncio.run(job_send(LESSON_ARGS))
    check(not SENT and "no longer matches" in res, f"a PDF changed since delivery sends nothing ({res})")
    LESSON = None
    res = asyncio.run(job_send(LESSON_ARGS))
    check(not SENT and "not a lesson day" in res, f"no lesson today sends nothing ({res})")
    for f in (p4, "../chile_pdf/" + os.path.basename(p4), os.path.basename(p4)):
        res = asyncio.run(job_send({"recipient": CHILD_NAME, "message": "x", "files": [f]}))
        check(not SENT, f"files[] can't reach the pipeline folder: {f} ({res})")
    _, res = asyncio.run(run_tool(ADMIN, {"recipient": CHILD_NAME, "message": "x", "files": [p4]}))
    check(not SENT and res.startswith("Not sent"), "not from an admin's turn either")
finally:
    syllabus.load, syllabus.lesson_today = _load, _today
    gc.close()

# 11. lesson 15 from the documents folder still resolves for its date (a whole, invented syllabus)
_days = [f"2030-03-{d:02d}" for d in (4, 5, 6, 7, 8, 11, 12, 13, 14, 15, 18, 19, 20, 21, 22, 25, 26, 27, 28, 29)]
_WHOLE = {"course": {"start": _days[0], "end": _days[-1], "skip": [], "interim_last_lesson": 15},
          "phases": [{"n": 1, "title": "Land", "lessons": [1, 20], "strand": "present", "round": 2}],
          "lessons": [{"n": i, "topic": f"Topic {i}", "anchors": ["a", "b", "c"]} for i in range(1, 21)]}
syllabus.validate(_WHOLE)
_load = syllabus.load
syllabus.load = lambda data=None: _WHOLE
try:
    p, why = chile_tools.todays_lesson_pdf(date(2030, 3, 22))
    check(p and os.path.basename(p) == "20300322_090400_chile-curriculum-lesson-15-review.pdf",
          f"lesson 15 resolves for 2030-03-22 from the documents folder ({p and os.path.basename(p)} {why or ''})")
except Exception as e:
    check(False, f"lesson 15 resolves for 2030-03-22 ({type(e).__name__}: {e})")
finally:
    syllabus.load = _load

if FAILS:
    print(f"\n{len(FAILS)} FAILED")
    sys.exit(1)
print("\nall msg_attach checks passed")
