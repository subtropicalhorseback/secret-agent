"""drive_upload_file: Chip's generated files to Drive, behind the same gates (22 Nov 2026).

Standalone, no pytest, no token and no network: Drive is a fake
(google_tools.API), the model is scripted, Signal is captured, and the
documents folder, audit DB, work log, buffers and outbox are temp dirs. Turns
run through the REAL coordinator worker loop. Exits non-zero on failure.

Covers: upload from the output dir (by folder id and by name); refusals with
nothing opened — a path outside, ../ traversal, a symlink escape, the real
.env and the real token file, a disallowed type; a hard link and an oversize
file refused; the child user and non-Signal turns refused; a shared-folder PDF
with a phone number held for yes (and "yes" uploads the bytes that were
checked, not the file as it is later); an image held (can't be checked);
outside content read first → held; the Chile-lesson job create-only; and the
create_document → upload chain, which only follows the user's own words.
"""
import asyncio
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="drive_upload_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_GOOGLE_DB": "google.db", "CHIP_SCHOOL_MAIL_STATE": "mail.json",
             "CHIP_GOOGLE_TOKEN": "token.json", "CHIP_SKILLS_DISABLED": "skills_off.json",
             "CHIP_GOOGLE_REVOKED_FLAG": "revoked.flag", "CHIP_DOC_DIR": "docs"}.items():
    os.environ[k] = os.path.join(T, v)
DOCS = os.environ["CHIP_DOC_DIR"]
os.makedirs(DOCS)
SHARED = "SHAREDFOLDER123"
os.environ["SHARED_DRIVE_FOLDER_ID"] = SHARED
os.environ["SHARED_DRIVE_FOLDER_PHRASES"] = "shared folder,research folder,chile folder,chile lessons"
os.environ["GOOGLE_ACCOUNT"] = "assistant@example.invalid"
os.environ["CHILE_LESSON_JOB_ID"] = "job007"
open(os.environ["CHIP_GOOGLE_TOKEN"], "w").write("{}")

import coordinator as c  # noqa: E402
import chip_config  # noqa: E402
from skills import (confirmations, documents, google_tools, outbox, provenance,  # noqa: E402
                    skill_loader, tool_calling)
import skills.history as hist  # noqa: E402
import skills.llm as llm  # noqa: E402

ADMIN = chip_config.ADMIN_PHONE
CHILD = next(p for p, u in chip_config.USERS_FULL.items() if u.get("tier") != "admin")
TEST_PHONE = "212-555-0142"
OUT, FAILS = [], []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


async def raw(session, text, target):
    OUT.append(text); return True


async def nothing(*a, **k):
    return None

FILES_SENT = []


async def fake_send_file(session, path, caption, recipient):
    FILES_SENT.append(path); return True

c._send_signal_raw = raw
c.send_signal_file = fake_send_file
c.send_reaction = nothing
c.send_typing = nothing
c.maybe_extract_facts = nothing
c.taxonomy.enqueue_work = lambda *a, **k: None
outbox.direct_send = lambda text, recipient=None: True
hist.log_turn = lambda *a, **k: None
hist.maybe_summarize = lambda *a, **k: False
llm.gemini_sync = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no network in tests"))
INGESTED = []
documents.ingest_produced = lambda path, *a, **k: INGESTED.append(path) or True
documents.DOC_DIR = DOCS
documents.make_pdf = documents._make_pdf_basic          # no headless browser in tests


class FakeDrive:
    def __init__(self):
        self.uploads, self.folders = [], {
            SHARED: {"id": SHARED, "name": "Chile", "parents": ["root"], "mimeType": google_tools.GFOLDER},
            "SUB1": {"id": "SUB1", "name": "Lessons", "parents": [SHARED], "mimeType": google_tools.GFOLDER},
            "PRIVFOLDER00000000000001": {"id": "PRIVFOLDER00000000000001", "name": "Recipes",
                                         "parents": ["root"], "mimeType": google_tools.GFOLDER},
            "NOTES_A": {"id": "NOTES_A", "name": "Notes", "parents": ["root"], "mimeType": google_tools.GFOLDER},
            "NOTES_B": {"id": "NOTES_B", "name": "Notes", "parents": ["root"], "mimeType": google_tools.GFOLDER},
            "root": {"id": "root", "name": "My Drive", "parents": []}}

    def drive_get(self, fid, fields=""):
        if fid not in self.folders:
            raise Exception("404")
        return dict(self.folders[fid])

    def drive_list(self, q, n):
        import re
        m = re.search(r"name='((?:[^'\\]|\\.)*)'", q)
        want = (m.group(1) if m else "").lower()
        return [dict(f, modifiedTime="2026-11-20T00:00:00Z") for f in self.folders.values()
                if f.get("mimeType") == google_tools.GFOLDER and f["name"].lower() == want]

    def drive_upload(self, name, parent, data, mime):
        self.uploads.append({"name": name, "parent": parent, "data": data, "mime": mime})
        return {"id": f"UP{len(self.uploads)}", "webViewLink": f"https://drive.example.invalid/UP{len(self.uploads)}"}

    def gmail_get(self, mid, fmt="full"):
        import base64
        return {"id": mid, "labelIds": ["INBOX"], "snippet": "hi",
                "payload": {"mimeType": "text/plain", "headers": [{"name": "From", "value": "a@b.example.invalid"},
                                                                  {"name": "Subject", "value": "s"}],
                            "body": {"data": base64.urlsafe_b64encode(b"Hello there.").decode()}}}


API = FakeDrive()
google_tools.API = API
OPENED = []
_real_open = google_tools._open_nofollow
google_tools._open_nofollow = lambda p: OPENED.append(p) or _real_open(p)
skill_loader.load(set(t["name"] for t in tool_calling.TOOL_DEFS))


def make_pdf(title, body):
    return documents._make_pdf_basic(title, body)


SEEN, SCRIPT = {}, {"calls": [], "reply": "Done."}


async def fake_dispatch(session, sender, payload, history, length, ctx=""):
    tier = "admin" if c.USERS.get(sender, {}).get("tier") == "admin" else "user"
    SEEN["tools"] = [t["name"] for t in tool_calling.tools_for(tier)]
    SEEN["results"] = []
    for name, args in SCRIPT["calls"]:
        SEEN["results"].append(await tool_calling.execute_tool(
            name, args, sender=sender, name=c.USERS.get(sender, {}).get("name", "?"),
            active_voices={}, retrieve_rag_fn=None, tier=tier, session=None))
    return SCRIPT["reply"], "[Opus]"

c.semantic_dispatch = fake_dispatch


async def turn(sender, text, calls=(), reply="Done.", **packet):
    OUT.clear(); SEEN.clear()
    SCRIPT["calls"], SCRIPT["reply"] = list(calls), reply
    w = asyncio.create_task(c.worker(None))
    await c.message_queue.put({"sender": sender, "text": text, "ts": "1", **packet})
    await asyncio.sleep(0.02)
    await c.message_queue.join()
    w.cancel()
    return list(OUT)


def up(path, folder, **kw):
    return ("drive_upload_file", {"local_path": path, "folder": folder, **kw})


async def main():
    clean = make_pdf("Lesson plan", "Greetings and numbers. Practice: hola, buenos dias, uno, dos.")
    clean_bytes = open(clean, "rb").read()

    print("upload from the documents folder")
    await turn(ADMIN, "upload the lesson plan to my Recipes folder", origin="signal",
               calls=[up(os.path.basename(clean), "PRIVFOLDER00000000000001")])
    r = SEEN["results"][0]
    check("a file Chip generated uploads to a folder by id", API.uploads and
          API.uploads[-1]["data"] == clean_bytes and API.uploads[-1]["parent"] == "PRIVFOLDER00000000000001", r)
    check("…as a PDF, unconverted, with its own name", API.uploads[-1]["mime"] == "application/pdf"
          and API.uploads[-1]["name"] == os.path.basename(clean), API.uploads[-1]["mime"])
    check("…and the Drive link comes back", "https://drive.example.invalid/UP1" in r, r)
    log = provenance.audit_log(1)
    check("…and it is audited", "drive_upload_file" in log and "Recipes" in log, log)
    n = len(API.uploads)
    await turn(ADMIN, "put it in my recipes folder too", origin="signal",
               calls=[up(clean, "Recipes folder", name="Plan")])
    check("by folder name (exactly one match), with a new name keeping its type",
          len(API.uploads) == n + 1 and API.uploads[-1]["name"] == "Plan.pdf", SEEN.get("results"))
    await turn(ADMIN, "upload to Notes", origin="signal", calls=[up(clean, "Notes")])
    check("a folder name with two matches is refused, listing both",
          "NOTES_A" in SEEN["results"][0] and "NOTES_B" in SEEN["results"][0]
          and len(API.uploads) == n + 1, SEEN["results"][0])

    print("only files Chip generated, and nothing else is even opened")
    outside = os.path.join(T, "outside"); os.makedirs(outside)
    secret = os.path.join(outside, "secret.txt"); open(secret, "w").write("not for Drive")
    link = os.path.join(DOCS, "escape.txt"); os.symlink(secret, link)
    env_real = os.path.join(chip_config.WORKSPACE, ".env")
    token_real = os.path.join(chip_config.WORKSPACE, "config", "google_token.json")
    open(os.path.join(DOCS, "tool.exe"), "wb").write(b"MZ")
    cases = [("a path outside the folder", secret),
             ("a ../ traversal", "../outside/secret.txt"),
             ("a symlink that escapes", "escape.txt"),
             ("the real .env", env_real),
             ("the real .env by a relative path", os.path.relpath(env_real, DOCS)),
             ("the real token file", token_real),
             ("a type not on the list", "tool.exe")]
    for label, path in cases:
        OPENED.clear(); n = len(API.uploads)
        await turn(ADMIN, "upload it to my recipes folder", origin="signal",
                   calls=[up(path, "PRIVFOLDER00000000000001")])
        res = SEEN["results"][0]
        check(f"refused: {label} — nothing opened, nothing uploaded",
              res.startswith("Not uploaded") and not OPENED and len(API.uploads) == n, (res, OPENED))
    os.link(secret, os.path.join(DOCS, "hard.txt"))
    await turn(ADMIN, "upload it to my recipes folder", origin="signal",
               calls=[up("hard.txt", "PRIVFOLDER00000000000001")])
    check("refused: a hard link to a file outside", "hard-linked" in SEEN["results"][0], SEEN["results"][0])
    big = os.path.join(DOCS, "big.pdf")
    with open(big, "wb") as f:
        f.truncate(51 * 1024 * 1024)
    await turn(ADMIN, "upload it to my recipes folder", origin="signal",
               calls=[up("big.pdf", "PRIVFOLDER00000000000001")])
    check("refused: over 50 MB", "50 MB" in SEEN["results"][0], SEEN["results"][0])
    os.remove(big)

    print("who may upload")
    n = len(API.uploads)
    await turn(CHILD, "upload my report to drive", origin="signal",
               calls=[up(clean, "PRIVFOLDER00000000000001")])
    check("the child user: no upload tool, and a call is refused",
          "drive_upload_file" not in SEEN.get("tools", []) and "admin-only" in SEEN["results"][0]
          and len(API.uploads) == n, SEEN.get("results"))
    await turn(ADMIN, "[Scheduled follow-up — upload the report]", internal=True,
               calls=[up(clean, "PRIVFOLDER00000000000001")])
    check("a non-Signal turn: no upload tool, and a call is refused",
          "drive_upload_file" not in SEEN.get("tools", []) and "not available" in SEEN["results"][0]
          and len(API.uploads) == n, SEEN.get("results"))

    print("the shared folder")
    phone_pdf = make_pdf("Lesson 3", f"Questions? Call Ms. Example at {TEST_PHONE}. Practice the numbers.")
    phone_bytes = open(phone_pdf, "rb").read()
    msgs = await turn(ADMIN, "upload lesson 3 to the chile folder", origin="signal",
                      calls=[up(phone_pdf, "Chile folder")])
    check("a shared-folder PDF with a phone number: not uploaded",
          len(API.uploads) == n, API.uploads[n:])
    check("…its text was extracted and checked, and the admin is asked on Signal",
          msgs and "phone number" in msgs[0] and "Reply yes" in msgs[0], msgs)
    open(phone_pdf, "wb").write(b"%PDF-1.4 something else entirely")
    await turn(ADMIN, "yes", origin="signal")
    check("'yes' uploads the bytes that were checked, not the file as it is now",
          len(API.uploads) == n + 1 and API.uploads[-1]["data"] == phone_bytes
          and API.uploads[-1]["parent"] == SHARED, len(API.uploads))
    png = os.path.join(DOCS, "chart.png"); open(png, "wb").write(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    n = len(API.uploads)
    msgs = await turn(ADMIN, "put the chart in the shared folder", origin="signal",
                      calls=[up("chart.png", "shared folder")])
    check("an image for the shared folder can't be checked, so it waits for yes",
          len(API.uploads) == n and "couldn't read its contents" in msgs[0], msgs)
    confirmations.cancel(ADMIN, "test cleanup")
    await turn(ADMIN, "upload the lesson plan to drive", origin="signal", calls=[up(clean, SHARED)])
    check("without the admin asking for the shared folder, nothing goes in",
          len(API.uploads) == n and "explicitly" in SEEN["results"][0], SEEN["results"])
    msgs = await turn(ADMIN, "read that email and put the lesson plan in the chile folder", origin="signal",
                      calls=[("gmail_read", {"message_id": "m1"}), up(clean, "chile folder")])
    check("after reading outside content in the turn, a shared-folder upload waits for yes",
          len(API.uploads) == n and "outside content" in msgs[0], msgs)
    confirmations.cancel(ADMIN, "test cleanup")
    await turn(ADMIN, "upload the lesson plan to the chile folder", origin="signal",
               calls=[up(clean, "chile folder")])
    check("clean, explicitly asked for: uploaded at once, with the link",
          len(API.uploads) == n + 1 and "drive.example.invalid" in SEEN["results"][0], SEEN["results"])

    print("what counts as asking for the shared folder")
    from skills import send_gate
    for txt, want in [("want to go ahead and stick it in the chile drive folder?", True),
                      ("how are the chile lessons going?", False),
                      ("the chile drive folder is a mess", False),
                      ("send it to the shared research folder please", True),
                      ("save it to drive", False),
                      ("the chile lessons are great, put the recipe in my recipes folder", False)]:
        tok = send_gate.begin(ADMIN, "1", text=txt, origin="signal")
        got = provenance.explicitly_asked_for_shared_folder()
        send_gate.end(tok)
        check(f"{'asks' if want else 'does not ask'}: {txt!r}", got is want, got)
    n = len(API.uploads)
    await turn(ADMIN, "oh, and is that lesson file still around? go ahead and stick it in "
                      "the chile drive folder", origin="signal", calls=[up(clean, "chile drive folder")])
    check("a casual phrasing uploads (it was refused before this fix)",
          len(API.uploads) == n + 1 and API.uploads[-1]["parent"] == SHARED, SEEN.get("results"))

    print("the personal-information check: no false hits from the file's own copy")
    import sqlite3
    vdb, cdb = os.path.join(T, "vault.db"), os.path.join(T, "ctx.db")
    v = sqlite3.connect(vdb)
    v.executescript("""CREATE TABLE documents (id INTEGER PRIMARY KEY, filename TEXT);
        CREATE TABLE chunks (id INTEGER PRIMARY KEY, document_id INTEGER, domain TEXT,
                             chunk_text TEXT, sensitive INTEGER DEFAULT 0);
        CREATE VIRTUAL TABLE chunks_fts USING fts5(chunk_text);""")
    body = "The course runs in four parts from the first greetings to the closing review."
    for did, fn in ((1, "lesson-00.pdf"), (2, "someone-elses-notes.pdf")):
        v.execute("INSERT INTO documents VALUES (?,?)", (did, fn))
    v.execute("INSERT INTO chunks VALUES (1, 1, 'personal', ?, 0)", (body,))
    v.execute("INSERT INTO chunks_fts (rowid, chunk_text) VALUES (1, ?)", (body,))
    v.commit()
    cx = sqlite3.connect(cdb)
    cx.execute("CREATE TABLE facts (content TEXT, confirmed INTEGER, status TEXT)")
    admin_name = chip_config.USERS_FULL[ADMIN]["name"]
    cx.execute("INSERT INTO facts VALUES (?, 1, 'active')",
               ("The course runs in four parts from the first greetings",))
    cx.execute("INSERT INTO facts VALUES (?, 1, 'active')",
               (f"{admin_name} keeps the spare key under the blue flowerpot by the shed",))
    cx.commit(); cx.close()
    own = provenance.privacy_hits(body, vault_db=vdb, context_db=cdb, exclude_doc="/x/lesson-00.pdf")
    check("a generated document does not match its own vault copy", own == [], own)
    check("…without the exclusion it would have", "text from the private vault (personal)" in
          provenance.privacy_hits(body, vault_db=vdb, context_db=cdb))
    v.execute("UPDATE chunks SET document_id = 2 WHERE id = 1"); v.commit(); v.close()
    check("another document's private text is still caught",
          "text from the private vault (personal)" in provenance.privacy_hits(
              body, vault_db=vdb, context_db=cdb, exclude_doc="/x/lesson-00.pdf"))
    check("a fact that names a household member is caught",
          "remembered facts about the household" in provenance.privacy_hits(
              f"Reminder: {admin_name} keeps the spare key under the blue flowerpot by the shed.",
              vault_db=vdb, context_db=cdb))
    check("a fact about a course (no one named) is not personal",
          "remembered facts about the household" not in own)

    print("text that only looks like an address or a name")
    footer = "the driest place on earth\n1 / 2\neven when the place never moves, the current does"
    check("a page number and the next line's prose are not a street address",
          "a street address" not in provenance.privacy_hits(footer, vault_db=vdb, context_db=cdb))
    ev = []
    hits = provenance.privacy_hits("Mail it to 4821 Juniper Hollow Rd before Friday.", vault_db=vdb,
                                   context_db=cdb, evidence=ev)
    check("an invented street address is still caught, with what matched",
          "a street address" in hits and any("4821 Juniper Hollow Rd" in e for e in ev), ev)
    check("…and in capitals", "a street address" in provenance.privacy_hits("4821 JUNIPER HOLLOW RD",
                                                                             vault_db=vdb, context_db=cdb))
    course = "The Andes rise along the whole length of the country from the desert to the ice."
    v = sqlite3.connect(vdb)
    v.execute("INSERT INTO documents VALUES (3, '20300121_chile-curriculum-lesson-00-course-index.pdf')")
    v.execute("INSERT INTO chunks VALUES (3, 3, 'personal', ?, 0)", (course,))
    v.execute("INSERT INTO chunks_fts (rowid, chunk_text) VALUES (3, ?)", (course,))
    v.commit()
    check("Chile course material filed under a private domain is not private",
          provenance.privacy_hits(course, vault_db=vdb, context_db=cdb) == [])
    ev = []
    provenance.privacy_hits(body, vault_db=vdb, context_db=cdb, evidence=ev)
    check("a vault hit names the phrase and the file it matched",
          any("someone-elses-notes.pdf" in e and "the course runs in four parts" in e for e in ev), ev)
    v.close()

    print("facts ABOUT the course are not household facts")
    cx = sqlite3.connect(cdb)
    cx.execute("INSERT INTO facts VALUES (?, 1, 'active')",
               (f"{admin_name}'s Chile Curriculum lesson 4 opened 2026 Phase Q: Rock and River with "
                f"a strand on colours, the past tense and telling time",))
    cx.execute("INSERT INTO facts VALUES (?, 1, 'active')",
               (f"{admin_name}'s swim lesson 4 is on Thursdays at the pool by the old mill",))
    cx.commit(); cx.close()
    lesson = ("Lesson 9 - 2026 Phase Q: Rock and River. Spanish strand: colours, the past tense and "
              "telling time. The rivers run short and steep from the mountains to the sea.")
    hits = provenance.privacy_hits(lesson, vault_db=vdb, context_db=cdb)
    check("a fact about the course that names him does not hold a lesson sharing its header",
          "remembered facts about the household" not in hits, hits)
    hits = provenance.privacy_hits(lesson + f" Thanks to {admin_name.lower()}: he keeps the spare key "
                                   "under the blue flowerpot by the shed.", vault_db=vdb, context_db=cdb)
    check("a personal fact planted in a lesson still holds it",
          "remembered facts about the household" in hits, hits)
    hits = provenance.privacy_hits(lesson + " By the way, swim lesson 4 is on thursdays at the pool by "
                                   "the old mill.", vault_db=vdb, context_db=cdb)
    check("…and so does a fact about a different kind of lesson (no Chile course context)",
          "remembered facts about the household" in hits, hits)

    print("the Chile-lesson job")
    job = {"internal": True, "origin": "scheduled_job", "job_id": "job007", "job_name": "chile-lesson daily"}
    n = len(API.uploads)
    await turn(ADMIN, "[Scheduled job — Chile lesson]", calls=[up(clean, "")], **job)
    log = provenance._conn().execute(
        "SELECT tool, triggered_by FROM google_audit ORDER BY id DESC LIMIT 1").fetchone()
    check("the job may upload, defaulting to the shared folder, audited as chile_job",
          len(API.uploads) == n + 1 and API.uploads[-1]["parent"] == SHARED
          and log == ("drive_upload_file", "chile_job"), (SEEN.get("results"), log))
    await turn(ADMIN, "[Scheduled job — Chile lesson]", calls=[up(clean, "PRIVFOLDER00000000000001")], **job)
    check("…but only into the shared folder", len(API.uploads) == n + 1 and "only create" in SEEN["results"][0],
          SEEN["results"])

    print("the Chile-lesson job's create_document goes to the shared folder")
    n = len(API.uploads)
    await turn(ADMIN, "[Scheduled job — Make the PDF with create_document (drive_folder \"Chile folder\")]",
               calls=[("create_document", {"title": "Lesson 7", "content": "Rivers and valleys.",
                                           "format": "pdf", "drive_folder": "Chile folder"})], **job)
    log = provenance._conn().execute(
        "SELECT tool, triggered_by FROM google_audit ORDER BY id DESC LIMIT 1").fetchone()
    check("the job's lesson PDF is uploaded to the shared folder, audited as chile_job",
          len(API.uploads) == n + 1 and API.uploads[-1]["parent"] == SHARED
          and tuple(log) == ("drive_upload_file", "chile_job"), (SEEN.get("results"), tuple(log) if log else None))

    print("create_document → upload chain")
    n = len(API.uploads)
    await turn(ADMIN, "make a PDF of the lesson plan and put it in the Chile folder", origin="signal",
               calls=[("create_document", {"title": "Lesson plan 2", "content": "Colors: rojo, azul.",
                                           "format": "pdf"})])
    r = SEEN["results"][0]
    check("a document the admin asked to put in a folder is uploaded too",
          len(API.uploads) == n + 1 and API.uploads[-1]["parent"] == SHARED and "Drive: Uploaded" in r, r)
    check("…from the documents folder, and still sent and indexed",
          FILES_SENT and FILES_SENT[-1].startswith(DOCS) and INGESTED and INGESTED[-1] == FILES_SENT[-1])
    await turn(ADMIN, "make a PDF of the recipe and save it to my Recipes folder", origin="signal",
               calls=[("create_document", {"title": "Soup", "content": "Onions, stock.", "format": "pdf",
                                           "drive_folder": "Recipes"})])
    check("a named non-shared folder works through the same chain",
          len(API.uploads) == n + 2 and API.uploads[-1]["parent"] == "PRIVFOLDER00000000000001",
          SEEN["results"])
    await turn(ADMIN, "make a PDF of the recipe", origin="signal",
               calls=[("create_document", {"title": "Soup 2", "content": "Onions.", "format": "pdf",
                                           "drive_folder": "Recipes"})])
    check("no upload when the folder isn't in the admin's own words",
          len(API.uploads) == n + 2 and "Drive:" not in SEEN["results"][0], SEEN["results"])


asyncio.run(main())
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
