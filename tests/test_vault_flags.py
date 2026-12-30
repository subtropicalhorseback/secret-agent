#!/usr/bin/env python3
"""
Sensitive vault documents (29 Dec 2026, security triage F-06).

- one rule sets the flag on every path into the vault, on the document and all its chunks;
- a flagged chunk leaves automatic context and search at once (the in-memory matrix follows the flag);
- the admin is asked, once, before flagged documents are searched; his next message decides, in his own words;
  nobody else, no scheduled turn and no turn that read outside content gets there;
- card and account numbers are masked to the last 4 on their way into a prompt;
- the backfill applies exactly the saved proposal.
Standalone, no network (embeddings and the yes/no model are faked), invented text.
"""
import asyncio
import json
import os
import re
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="vault_flags_")
for k, v in {"CHIP_WORKLOG_DIR": "worklog", "CHIP_BUFFER_DIR": "buffers", "CHIP_WEBLOG_DIR": "weblog",
             "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db", "CHIP_OUTBOX_DIR": "outbox",
             "CHIP_GOOGLE_DB": "google.db", "CHIP_VAULT_DB": "vault.db", "CHIP_CONTEXT_DB": "context.db",
             "CHIP_VAULT_FLAGS_DIR": "audit"}.items():
    os.environ[k] = os.path.join(TMP, v)
os.environ["CHIP_THREADS_MODE"] = "off"
VDB = os.environ["CHIP_VAULT_DB"]

import chip_config  # noqa: E402
# The rules under test, whatever this household's own config says
chip_config.ALWAYS_SENSITIVE = {"personal", "finance"}
chip_config.SENSITIVITY_IMMUNE = {"learning"}
chip_config.DOMAIN_ALIASES = {"banking": "finance", "legal": "personal"}
chip_config.BUSINESS_DOMAIN = "workshop"
chip_config.RAG_DEFAULT_EXCLUDE = {"private", "briefs"}

import coordinator as c  # noqa: E402
import dream_cycle  # noqa: E402
from skills import (confirmations, history, pdf_watcher, provenance, school_mail, send_gate, tool_calling,  # noqa: E402
                    vault_flags as F, vault_ingest as V)
from skills.secrets_mask import mask_digits  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  [{str(detail)[:300]}]" if not cond else ""))
    if not cond:
        FAILS.append(name)


ADMIN = chip_config.ADMIN_PHONE
OTHER = next(p for p in chip_config.USERS if p != ADMIN)
history.HISTORY_DB = os.path.join(TMP, "history.db")
history._conn().close()

db = sqlite3.connect(VDB)
db.executescript("""
CREATE TABLE documents (id INTEGER PRIMARY KEY, filename TEXT, domain TEXT, source_type TEXT, chunk_count INTEGER,
  file_hash TEXT, ingested_at TEXT, sensitive INTEGER DEFAULT 0, doc_created_at TEXT, read_state TEXT);
CREATE TABLE chunks (id INTEGER PRIMARY KEY, document_id INTEGER, domain TEXT, chunk_index INTEGER, chunk_text TEXT,
  embedding TEXT, created_at TEXT, sensitive INTEGER DEFAULT 0);
CREATE VIRTUAL TABLE chunks_fts USING fts5(chunk_text, content='chunks', content_rowid='id');
CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
  INSERT INTO chunks_fts(rowid, chunk_text) VALUES (new.id, new.chunk_text); END;
CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
  INSERT INTO chunks_fts(chunks_fts, rowid, chunk_text) VALUES ('delete', old.id, old.chunk_text); END;
""")
db.commit()
V.VAULT_DB = c.VAULT_DB = dream_cycle.VAULT_DB = pdf_watcher.VAULT_DB = VDB

WORDS = ["lantern", "canoe", "orchard", "copper"]


def vec(text):
    t = (text or "").lower()
    v = [1.0 if w in t else 0.0 for w in WORDS] + [0.05]
    return v


V.get_embedding = pdf_watcher.get_embedding = lambda t: json.dumps(vec(t))


class _R:
    def __init__(self, t):
        self.t = t

    def json(self):
        return {"embedding": vec(self.t)}


c.requests.post = lambda url, json=None, timeout=None, **k: _R((json or {}).get("prompt", ""))


def flags(name):
    d = db.execute("SELECT id, domain, IFNULL(sensitive, 0) FROM documents WHERE filename=?", (name,)).fetchone()
    ch = [r[0] for r in db.execute("SELECT IFNULL(sensitive, 0) FROM chunks WHERE document_id=?", (d[0],))]
    return d[1], d[2], sorted(set(ch))


print("the rule")
check("personal and finance are always flagged", F.flag_for("personal", ["x"]) and F.flag_for("finance", ["x"]))
check("a synonym the tagger makes up counts as the real domain", F.flag_for("banking", ["x"]) and F.flag_for("Legal", ["x"]))
check("the business's domain isn't, by itself", F.flag_for("workshop", ["invoice for lumber"]) == 0)
check("...but its text can be", F.flag_for("workshop", ["bank statement for June"]) == 1)
check("an immune domain is not keyword-matched", F.flag_for("learning", ["salary negotiation"]) == 0)
check("documents code writes are not keyword-matched",
      not any([F.flag_for("briefs", ["a legal settlement"], "produced_doc"), F.flag_for("chile", ["settlement"]),
               F.flag_for("research", ["salary"], "research"), F.flag_for("media", ["prescription"], "media_review")]))
check("only the first chunks are matched, the same sample everywhere",
      F.flag_for("general", ["a", "b", "salary"]) == 1 and F.flag_for("general", ["a", "b", "c", "salary"]) == 0)
check("a known flag is never lowered", F.flag_for("learning", ["x"], known=1) == 1)

print("every path in")
for name, dom, src, text in [
        ("p.jpg", "personal", "media_auto", "[Image: p.jpg] a family lantern card"),
        ("b.jpg", "banking", "media_auto", "[Image: b.jpg] a card statement"),
        ("w.txt", "workshop", "signal", "orchard ladder invoice"),
        ("g.txt", "general", "signal", "the canoe lease agreement text"),
        ("d.md", "personal", "produced_doc", "a canoe letter " * 300),
        ("brief.md", "briefs", "produced_doc", "copper settlement news")]:
    V.ingest_text(text, name, domain=dom, source_type=src)
check("a personal upload is flagged, document and chunks", flags("p.jpg") == ("personal", 1, [1]), flags("p.jpg"))
check("a synonym is filed under the real domain, flagged", flags("b.jpg") == ("finance", 1, [1]), flags("b.jpg"))
check("a business paper stays open", flags("w.txt") == ("workshop", 0, [0]), flags("w.txt"))
check("general text that matches a pattern is flagged", flags("g.txt") == ("general", 1, [1]), flags("g.txt"))
check("every chunk of a long produced document", flags("d.md") == ("personal", 1, [1]), flags("d.md"))
check("a brief isn't", flags("brief.md") == ("briefs", 0, [0]), flags("brief.md"))
V.ingest_text("a plain canoe note", "again.txt", domain="general", source_type="rechunk", sensitive=1)
check("a re-read keeps the old copy's flag", flags("again.txt") == ("general", 1, [1]), flags("again.txt"))
src = open(os.path.join(ROOT, "coordinator.py")).read()
check("rechunk: passes the old flag on, both kinds of file", src.count('source_type="rechunk", sensitive=was_sensitive)') == 2)

W = os.path.join(TMP, "sync")
pdf_watcher.WATCH_DIR = W
pdf_watcher.FOLDER_MAP = {"general": ("general", 0), "closed": ("general", 1)}
for folder, body in (("general", "offer letter for the orchard job"), ("closed", "plain orchard text"),
                     ("general", "just orchard notes")):
    os.makedirs(os.path.join(W, folder), exist_ok=True)
    p = os.path.join(W, folder, f"20300101_{re.sub(r'[^a-z]+', '-', body)[:20].strip('-')}.pdf")
    open(p, "w").write(body)
    pdf_watcher.get_pdf_date = lambda _p: "20300101"
    pdf_watcher.extract_text = lambda _p, b=body: (b, "ok")
    pdf_watcher.process_pdf(p)
got = {r[0]: r[1] for r in db.execute("SELECT filename, sensitive FROM documents WHERE source_type='pdf'")}
check("the watcher flags by the text and by the folder, and leaves the rest",
      [got.get(k) for k in ("20300101_offer-letter-for-the.pdf", "20300101_plain-orchard-text.pdf",
                            "20300101_just-orchard-notes.pdf")] == [1, 1, 0], got)
check("...on the chunks too", all(flags(n)[2] == [s] for n, s in got.items()), got)

V.ingest_text("a lantern receipt for me", "u1.txt", domain="unclassified", source_type="signal")
dream_cycle.VALID_DOMAINS = {"personal", "general"}
dream_cycle.ask_gemini_flash = lambda p, timeout=30: "personal"
dream_cycle.classify_unclassified()
check("the nightly classifier flags what it files as personal", flags("u1.txt") == ("personal", 1, [1]), flags("u1.txt"))
tracked = [os.path.join(ROOT, f) for f in ("coordinator.py", "dream_cycle.py", "rechunk_vault.py", "scripts/vault_rescan.py",
                                           "skills/vault_ingest.py", "skills/pdf_watcher.py")]
ins = [m for f in tracked for m in re.findall(r"INSERT INTO chunks[^)]*\)", re.sub(r'"\s*\n\s*f?"', "", open(f).read()))]
check("no code path writes a chunk without its flag", len(ins) == 4 and all("sensitive" in m for m in ins), ins)

print("retrieval")
V.ingest_text("open canoe paddle guide", "open.txt", domain="general", source_type="signal")
ctx, _, names = c.retrieve_rag("canoe")
CANOE = {"g.txt", "d.md", "again.txt"}
check("flagged documents never come up on their own", names[0] == "open.txt" and not set(names) & CANOE, names)
ctx, _, names = c.retrieve_rag("canoe", sensitive="only")
check('"only" finds the flagged ones and not the open one', set(names) == CANOE, names)
db.execute("UPDATE documents SET sensitive=1 WHERE filename='open.txt'")
db.execute("UPDATE chunks SET sensitive=1 WHERE chunk_text LIKE 'open canoe%'")
db.commit()
check("a document flagged by another process is gone from the next query", "open.txt" not in c.retrieve_rag("canoe")[2],
      c.retrieve_rag("canoe")[2])
db.execute("UPDATE documents SET sensitive=0 WHERE filename='open.txt'")
db.execute("UPDATE chunks SET sensitive=0 WHERE chunk_text LIKE 'open canoe%'")
db.commit()
check("...and back when it's opened", c.retrieve_rag("canoe")[2][0] == "open.txt")
db.execute("INSERT INTO documents (id, filename, domain, sensitive) VALUES (900, 'priv.pdf', 'private', 1)")
db.execute("INSERT INTO chunks (document_id, domain, chunk_index, chunk_text, embedding, sensitive) "
           "VALUES (900, 'private', 0, 'private copper plan', ?, 1)", (json.dumps(vec("copper")),))
db.commit()
check("private documents count as sensitive files; briefs never", c.retrieve_rag("copper", sensitive="only")[2] == ["priv.pdf"],
      c.retrieve_rag("copper", sensitive="only")[2])
check("a far-off flagged document isn't offered", c.retrieve_rag("orchard lantern canoe copper zebra", sensitive="only",
                                                                 min_cos=0.99)[2] == [])

print("asking him")


def turn(text, sender=ADMIN, internal=False, origin="signal"):
    tok = send_gate.begin(sender, "1", internal=internal, text=text, origin=origin)
    return send_gate.current(), tok


def tool(query, **kw):
    return asyncio.run(tool_calling._execute_tool_inner(
        "search_vault", dict({"query": query}, **kw), sender=ADMIN, name="x", active_voices={},
        retrieve_rag_fn=c.retrieve_rag, tier="admin"))


SECRET = "family lantern"
t, _ = turn("where is my lantern card?")
r = tool("lantern")
q = F.question(2)
check("nothing useful in the open files: one question goes on the reply, no text leaks", t.notes == [q] and SECRET not in r, (t.notes, r))
tool("lantern")
check("asked once a turn", t.notes == [q], t.notes)
check("...and that turn itself still can't", not F.allowed() and SECRET not in tool("lantern"))
check("a mail reminder offer waits its turn", not school_mail.offer_allowed(ADMIN))
t, _ = turn("yeah go ahead")
check("a plain yes, no model needed", F.on_message(t, ask_model=lambda p: 1 / 0) is True)
stable, semi, vol = c.load_context_blocks(ADMIN, [], None, None, "default")
check("the model is told what he agreed to, in the per-message part only",
      'has just agreed to a search of them for "lantern"' in vol and "just agreed" not in stable + (semi or ""))
r = tool("lantern")
check("the flagged text comes back, named as such", SECRET in r and "he allowed this search" in r, r)
t, _ = turn("thanks. and the lantern battery?")
check("the permission ended with that turn", not F.allowed() and SECRET not in tool("lantern"))
t, _ = turn("no")
check("no closes it", F.on_message(t, ask_model=lambda p: 1 / 0) is False and not F.allowed() and not F.waiting(ADMIN))
turn("lantern?")
tool("lantern")
t, _ = turn("what kind of files are they")
asked = []
check("anything else goes to one yes/no", F.on_message(t, ask_model=lambda p: asked.append(p) or "no") is False and len(asked) == 1)
t, _ = turn("yes")
check("...and a later yes answers something else", F.on_message(t) is False and not F.allowed())
turn("lantern?")
tool("lantern")
t, _ = turn("I guess that's alright, only the lantern one")
check("his own words, read by the model", F.on_message(t, ask_model=lambda p: "Yes.") is True and SECRET in tool("lantern"))
turn("lantern?")
tool("lantern")
t, _ = turn("maybe")


def _boom(p):
    raise OSError("down")


check("a failed yes/no is a no", F.on_message(t, ask_model=_boom) is False and not F.allowed())
for s in ("Yes.", "ok", "sure, go ahead", "yep search them", "approved", "i approve", "that's fine", "ok check the sensitive ones"):
    check(f"yes: {s}", F.approves(s, ask_model=lambda p: 1 / 0))
for s in ("ok remind me to call the feed store", "search the web for lanterns instead", "yes but only after lunch"):
    seen = []
    F.approves(s, ask_model=lambda p: seen.append(1) or "no")
    check(f"not decided by code: {s}", seen == [1])

print("asking outright")
for s, ok in (("look in my personal files for the lantern card", True), ("search the sensitive documents for lantern", True),
              ("find my lantern card", False), ("don't look in my personal files, just the web", False),
              ("check everything except private documents", False)):
    turn(s)
    check(f"{'allowed' if ok else 'not allowed'}: {s}", F.allowed() is ok)

print("useful open results")
check("one threshold for useful, the calibrated one", F.USEFUL == c.RAG_THRESHOLD)
t, _ = turn("canoe tips")
r = tool("canoe")
check("open text comes back with a count, no question yet",
      "paddle guide" in r and "3 documents marked sensitive also match" in r and not t.notes, (r, t.notes))
r = tool("canoe", ask_sensitive=True)
check("the model asks for the question, code writes it", t.notes == [F.question(3)] and "lease" not in r, t.notes)

print("who can't")
F._OFFERS.clear()
for label, kw, taint in (("a scheduled turn", {"internal": True, "origin": None}, False),
                         ("someone else", {"sender": OTHER}, False), ("a turn that read outside content", {}, True)):
    t, _ = turn("search my personal files for lantern", **kw)
    t.tainted = taint
    r = tool("lantern")
    check(f"{label}: no text, no question, no hint", SECRET not in r and not t.notes and "sensitive" not in r and not F.waiting(ADMIN), r)
t, _ = turn("lantern?")
confirmations._PENDING[ADMIN] = {"tool": "x", "args": "", "expires": 9e12}
r = tool("lantern")
check("another question already waits for his yes: not asked on top of it", not t.notes and not F.waiting(ADMIN), (r, t.notes))
confirmations._PENDING.clear()
audit = provenance.audit_log(50)
check("every permission and search is in the audit log", "his yes to the question" in audit and "searched" in audit, audit[-300:])

print("numbers on their way into a prompt")
for s, want in (("Visa 4111 1111 1111 1111 exp", "Visa [card ending 1111] exp"), ("4111111111111111", "[card ending 1111]"),
                ("amex 3782-822463-10005", "amex [card ending 0005]"), ("account number: 0012-3456-78.",
                                                                       "account number: [number ending 5678].")):
    check(f"masked: {want}", mask_digits(s) == want, mask_digits(s))
for s in ("tag 840003123456789", "1700000000123", "20300229103232 file", "account 2030-12-29 opened", "account 1250000.00 due",
          "4111 1111 1111 1112", "acct ending 1234", "call 555-867-5309"):
    check(f"left alone: {s}", mask_digits(s) == s, mask_digits(s))
V.ingest_text("orchard card 4111 1111 1111 1111", "num.txt", domain="workshop", source_type="signal")
check("vault text goes out masked, the stored text keeps it",
      "[card ending 1111]" in c.retrieve_rag("orchard")[0] and "4111 1111 1111 1111" in
      db.execute("SELECT chunk_text FROM chunks WHERE chunk_text LIKE 'orchard card%'").fetchone()[0])
real = c._facts_rag
c._facts_rag = lambda *a, **k: "The orchard account 100205678 is at the example bank"
check("facts too, on every retrieval mode", "100205678" not in c.retrieve_facts_rag("orchard", sender=ADMIN)
      and "[number ending 5678]" in c.retrieve_facts_rag("orchard", sender=ADMIN))
c._facts_rag = real

print("the backfill")
import importlib.util  # noqa: E402
spec = importlib.util.spec_from_file_location("vf_script", os.path.join(ROOT, "scripts", "vault_flags.py"))
B = importlib.util.module_from_spec(spec)
spec.loader.exec_module(B)
db.execute("DELETE FROM chunks")
db.execute("DELETE FROM documents")
old = [(1, "a.jpg", "personal", "media_auto", "[Image: a.jpg] an old lantern permit"), (2, "f1.jpg", "finance", "media_auto", "[Image: f1.jpg] a bank card letter"),
       (3, "f2.jpg", "finance", "media_auto", "[Image: f2.jpg] a lumber invoice"), (4, "n.pdf", "general", "pdf", "an offer letter"),
       (5, "open.txt", "general", "signal", "canoe notes"), (6, "b.md", "briefs", "produced_doc", "a settlement"),
       (7, "z.md", "personal", "produced_doc", "a canoe letter")]
for i, n, d, s, x in old:
    db.execute("INSERT INTO documents (id, filename, domain, source_type, sensitive) VALUES (?,?,?,?,0)", (i, n, d, s))
    for k in range(2):
        db.execute("INSERT INTO chunks (document_id, domain, chunk_index, chunk_text, embedding, sensitive) VALUES (?,?,?,?,?,0)",
                   (i, d, k, x, json.dumps(vec(x))))
db.commit()
chip_config.VAULT_DOMAINS = {"learning": "coursework", "personal": "a person's own papers", "workshop": "", "general": ""}


def reader(p):
    text = p.split("TEXT:")[1]
    for word, dom, priv in (("lumber", "workshop", False), ("bank card", "banking", True), ("permit", "personal", True),
                            ("offer letter", "general", True), ("lecture", "learning", False), ("essay on", "general", False)):
        if word in text:
            return json.dumps({"line": f"read: {word}", "domain": dom, "private": priv})
    raise OSError("down")


for i, n, d, s_, x in ((8, "s.jpg", "personal", "media_auto", "[Image: s.jpg] a lecture slide on salary bands"),
                       (9, "e.pdf", "general", "pdf", "an essay on the settlement of the plains")):
    db.execute("INSERT INTO documents (id, filename, domain, source_type, sensitive) VALUES (?,?,?,?,0)", (i, n, d, s_))
    db.execute("INSERT INTO chunks (document_id, domain, chunk_index, chunk_text, embedding, sensitive) VALUES (?,?,0,?,?,0)",
               (i, d, x, json.dumps(vec(x))))
db.commit()
items = B.propose(db, ask=reader)
by = {i["id"]: (i["to"], i["flag"]) for i in items}
check("sorted by what each one is, not by its label: a slide filed as personal goes to coursework, open",
      by == {1: ("personal", 1), 2: ("finance", 1), 3: ("workshop", 0), 4: ("general", 1), 7: ("personal", 1),
             8: ("learning", 0), 9: ("general", 0)}, by)
check("one that couldn't be read keeps its label and is closed, and the list says so",
      not next(i for i in items if i["id"] == 7)["read"] and "couldn't be read" in B.listing(items))
msg = B.message(items)
check("the message is counts only; the attached list says what each is", "4 mark sensitive" in msg and "2 not personal after all" in msg
      and "read:" not in msg and all(f"read: {w}" in B.listing(items) for w in ("lecture", "lumber", "permit")), msg)
db.execute("UPDATE documents SET domain='general' WHERE id=7")
db.commit()
res = B.apply(db, items, leave={4})
check("applied as shown; one he left, one with no change and one that changed since are not touched",
      res == ([1, 2], [3, 8], [7]) and flags("n.pdf")[1] == 0 and flags("e.pdf") == ("general", 0, [0])
      and flags("f2.jpg") == ("workshop", 0, [0]) and flags("s.jpg") == ("learning", 0, [0]), res)
check("chunks follow, domain included", flags("a.jpg") == ("personal", 1, [1]) and
      {r[0] for r in db.execute("SELECT domain FROM chunks WHERE document_id=8")} == {"learning"})
one = [dict(items[0], id=9, domain="general", to="personal", flag=1)]
check("his corrections win: opened means open", B.apply(db, one, opened={9}) == ([], [9], []) and flags("e.pdf") == ("personal", 0, [0]))

if FAILS:
    print(f"\n{len(FAILS)} FAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
