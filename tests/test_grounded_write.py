"""Grounded documents — the write side (spec 5.5–5.6; tests G6, G7).

Standalone, no pytest, no network, no real models or signal-cli. The composer
is a stub returning citation blocks; Signal and the outbox are fakes or temp
dirs. All data invented. Exits non-zero on failure.
"""
import os
import subprocess
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="grounded_write_")
os.environ["CHIP_GROUNDED_DB"] = os.path.join(T, "g.db")
os.environ["CHIP_GROUNDED_DIR"] = os.path.join(T, "files")
os.environ["CHIP_GROUNDED_DATA_ROOT"] = os.path.join(T, "data")
os.environ["CHIP_OUTBOX_DIR"] = os.path.join(T, "outbox")
os.environ["CHIP_WEBLOG_DIR"] = os.path.join(T, "weblog")
os.environ["CHIP_WEB_DB"] = os.path.join(T, "web.db")

from skills import documents, outbox  # noqa: E402
from skills.grounded import compose, deliver, entities, render, runs, store, validate  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


c = store.connect()
run = runs.start_run("brief", "daily", "2030-02-01", conn=c)


def doc(agency, via=None, url="https://example.invalid/x"):
    cur = c.execute("INSERT INTO documents (product, canonical_url, source_id, agency, via, title, first_seen_at, "
                    "status) VALUES ('brief', ?, 's', ?, ?, 'Title', ?, 'extracted')",
                    (url, agency, via, store.now()))
    return cur.lastrowid


def claim(doc_id, text, cited, ents=()):
    cid = c.execute("INSERT INTO claims (doc_id, run_id, text, cited_text, char_start, char_end, status, created_at) "
                    "VALUES (?,?,?,?,0,1,'verified',?)", (doc_id, run.run_id, text, cited, store.now())).lastrowid
    for name, kind in ents:
        eid = entities.resolve(c, name, kind)
        c.execute("UPDATE entities SET status='active' WHERE entity_id=?", (eid,))
        c.execute("INSERT OR IGNORE INTO claim_entities VALUES (?,?)", (cid, eid))
    c.commit()
    return {"claim_id": cid, "text": text, "cited_text": cited}

d1 = doc("Wire One", url="https://example.invalid/1")
d2 = doc("Reuters", via="Aggregator", url="https://example.invalid/2")
C1 = claim(d1, "Shell said its refinery output rose 4% in January.", "refinery output rose 4% in January",
           [("Shell", "company")])
C2 = claim(d2, "The port handled 40 ships in March.", "handled 40 ships in March", [("Example Port", "place")])
C3 = claim(d1, "Total output at the field fell in February.", "Total output at the field fell",
           [("Total", "company")])
CLAIMS = [C1, C2, C3]


def blk(text, rng=None, di=0):
    cits = [] if rng is None else [types.SimpleNamespace(type="content_block_location", document_index=di,
                                                         start_block_index=rng[0], end_block_index=rng[1])]
    return types.SimpleNamespace(type="text", text=text, citations=cits)


print("compose maps citations to claim ids")
resp = types.SimpleNamespace(content=[blk("Refinery output rose 4% in January", (0, 1)), blk(" and"),
                                      blk(" the port handled 40 ships in March.", (1, 2))])
parsed = compose.parse(resp, CLAIMS)
check("a sentence split at a citation boundary is one block citing both claims",
      len(parsed) == 1 and parsed[0]["claim_ids"] == sorted([C1["claim_id"], C2["claim_id"]]), parsed)
p2 = compose.parse(types.SimpleNamespace(content=[blk("**World** Refinery output rose 4% in January.", (0, 1))]),
                   CLAIMS)
check("a markdown label the model puts in front of a sentence is stripped by code",
      p2[0]["text"] == "Refinery output rose 4% in January.", p2)
p3 = compose.parse(types.SimpleNamespace(content=[blk("Refinery output rose 4% in January", (0, 1)), blk(". "),
                                                 blk("The port handled 40 ships in March", (1, 2)), blk(".")]),
                   CLAIMS)
check("a bare '.' the API splits off between citations still ends the sentence before it",
      [b["text"] for b in p3] == ["Refinery output rose 4% in January.", "The port handled 40 ships in March."], p3)
p4 = compose.parse(types.SimpleNamespace(content=[blk("A survey by HSBC", (0, 1)),
                                                 blk(". Output rose 4% in January.", (0, 1))]), CLAIMS)
check("a fragment that starts with its stop joins without a space", p4[0]["text"] ==
      "A survey by HSBC. Output rose 4% in January.", p4)
p5 = compose.parse(types.SimpleNamespace(content=[blk("Refinery output rose 4% in January.", (0, 1)),
                                                 blk("\n\n--- *Note: the outline grouped two stories; I kept them apart."),
                                                 blk("\n\nNote: nothing else to add.")]), CLAIMS)
check("a model's remark about the task ('Note: …') never becomes part of the document",
      [b["text"] for b in p5] == ["Refinery output rose 4% in January."], p5)
p6 = compose.parse(types.SimpleNamespace(content=[blk("**Example Port,** the region's busiest, handled 40 ships in March.",
                                                     (1, 2)),
                                                 blk("\n\n**Shell** said refinery output rose 4% in January.", (0, 1)),
                                                 blk("\n\n**Total**, the operator, said output fell.", (2, 3))]),
                   CLAIMS)
check("a bolded subject stays in its sentence; only the asterisks go (a lead-in after a bold subject was once lost)",
      [b["text"] for b in p6] == ["Example Port, the region's busiest, handled 40 ships in March.",
                                  "Shell said refinery output rose 4% in January.",
                                  "Total, the operator, said output fell."], [b["text"] for b in p6])
p7 = compose.parse(types.SimpleNamespace(content=[blk("**Markets**\n\nRefinery output rose 4% in January.", (0, 1)),
                                                 blk("**Ports:** The port handled 40 ships in March.", (1, 2))]),
                   CLAIMS)
check("…while a heading line or a 'Label:' still goes",
      [b["text"] for b in p7] == ["Refinery output rose 4% in January.", "The port handled 40 ships in March."],
      [b["text"] for b in p7])
p8 = compose.parse(types.SimpleNamespace(content=[blk("Refinery output rose 4% in January", (0, 1)),
                                                 blk(".\n\nThe port handled 40 ships in March.", (1, 2))]), CLAIMS)
check("a paragraph break inside one API block starts a new paragraph there (two sources were once fused)",
      [(b["text"], b["para_start"]) for b in p8] == [("Refinery output rose 4% in January.", True),
                                                      ("The port handled 40 ships in March.", True)]
      and p8[1]["claim_ids"] == [C2["claim_id"]], [(b["text"], b["para_start"]) for b in p8])
p9 = compose.parse(types.SimpleNamespace(content=[blk("Refinery output rose 4% in January", (0, 1)),
                                                 blk("\n\nThe port handled 40 ships in March.", (1, 2))]), CLAIMS)
check("fragments are never joined across a paragraph break", len(p9) == 2 and p9[1]["para_start"],
      [(b["text"], b["para_start"]) for b in p9])
q1 = compose.parse(types.SimpleNamespace(content=[
    blk('The minister called him "my friend"', (0, 1)), blk('. "'),
    blk('Output rose 4% in January," the minister wrote, adding that "', (0, 1)),
    blk('the port handled 40 ships in March', (1, 2)), blk('."'),
    blk("\n\nA union official warned that", (2, 3)), blk('"output fell" at the field.', (2, 3))]), CLAIMS)
check("straight quotes land on the right side of a split (quotes once landed on the wrong side)",
      [b["text"] for b in q1] == ['The minister called him "my friend".',
                                  '"Output rose 4% in January," the minister wrote, adding that "the port handled '
                                  '40 ships in March."',
                                  'A union official warned that "output fell" at the field.'],
      [b["text"] for b in q1])
check("C6: a paragraph opening mid-sentence is recognised; 'iPhone', 'eBay', '¿Qué' are not",
      all(validate.opens_mid_sentence(t) for t in ("is believed by US intelligence to be…", "in his second stint…"))
      and not any(validate.opens_mid_sentence(t) for t in ("iPhone sales rose.", "eBay said.", "¿Qué pasó?",
                                                             "2025 was dry.", "Shell said.")))
check("dangling sentences are recognised; standalone ones are not",
      all(validate.dangling(t) for t in ("That law provides for retaliation.", "He said it would.",
                                         '"We cannot allow it," he said.', "The company's shares fell 7%."))
      and not any(validate.dangling(t) for t in ("Shell said output rose.", "The port handled 40 ships.",
                                                 "Thailand's exports rose.", "Theresa May spoke.")))
msgs = compose.build_messages(CLAIMS, "Write it.", "Sec")
mo = compose.build_messages(CLAIMS, "Write it.", "Sec", outline="Story 1: news 0; background 1-2")
check("the code-built story outline reaches the composer with the instructions",
      "Story 1: news 0; background 1-2" in mo[0]["content"][1]["text"])
src = msgs[0]["content"][0]
check("the composer gets one custom-content block per claim with citations on",
      src["source"]["type"] == "content" and len(src["source"]["content"]) == 3 and src["citations"]["enabled"])

print("G6 validators")
rn = validate.RunNames(c, [x["claim_id"] for x in CLAIMS], [x["text"] for x in CLAIMS])


def B(text, ids, rng=(0, 1)):
    return {"text": text, "claim_ids": ids, "citations": [(0, rng[0], rng[1])] if rng else []}

probs, flags = validate.check_section(c, run.run_id, [B("A new fact with no source at all.", [], None)],
                                      CLAIMS, 100, rn)
check("C1: an uncited block is a violation", "C1" in flags[0], probs)
probs, flags = validate.check_section(c, run.run_id, [B("Output rose 4%.", [C1["claim_id"]], (0, 9))],
                                      CLAIMS, 100, rn)
check("C2: an out-of-range block citation is a violation", "C2" in flags[0], probs)
probs, flags = validate.check_section(c, run.run_id, [B("Output rose 7% in January.", [C1["claim_id"]])],
                                      CLAIMS, 100, rn)
check("C3: a number not in the cited span is a violation", "C3" in flags[0], probs)
probs, flags = validate.check_section(c, run.run_id, [B("Refinery output rose 4% in January.",
                                                        [C1["claim_id"]])], CLAIMS, 3, rn)
check("C5: over the word budget is a violation", any("limit is 3" in p for p in probs), probs)
before = c.execute("SELECT COUNT(*) FROM validator_log WHERE rule='C4' AND outcome='hit'").fetchone()[0]
probs, flags = validate.check_section(c, run.run_id, [B("Refinery output at Shell rose 4% in January.",
                                                        [C2["claim_id"]], (1, 2))], CLAIMS, 100, rn)
after = c.execute("SELECT COUNT(*) FROM validator_log WHERE rule='C4' AND outcome='hit'").fetchone()[0]
check("C4 log_only: a name whose claim isn't cited is logged, not enforced", after == before + 1 and not flags[0]
      - {"C3"}, (flags, probs))
probs, flags = validate.check_section(c, run.run_id, [B("Refinery output at Shell rose 4% in January.",
                                                        [C2["claim_id"]], (1, 2))], CLAIMS, 100, rn,
                                      c4_mode="enforce")
check("C4 enforce: the same block is a violation", "C4" in flags[0], flags)
hits = validate.c4_hits({"text": "The pump used a shell casing at the port."}, [C2["claim_id"]], rn)
check("C4 is case-sensitive: 'shell' is not the entity Shell", hits == [], hits)
hits = validate.c4_hits({"text": "Total output at the port reached 40 ships."}, [C2["claim_id"]], rn)
check("A4: a sentence-initial 'Total' is skipped when never capitalised mid-sentence in the run", hits == [], hits)
rn2 = validate.RunNames(c, [x["claim_id"] for x in CLAIMS],
                        [x["text"] for x in CLAIMS] + ["Shares in Total fell."])
hits = validate.c4_hits({"text": "Total output at the port reached 40 ships."}, [C2["claim_id"]], rn2)
check("A4: …but counts once 'Total' appears capitalised mid-sentence in the run", hits and hits[0][0] == "Total",
      hits)

print("G6 retry, drop, gap — and a planted fact never reaches the PDF")
PLANTED = "The moon is made of green cheese"
calls = []


def stub_compose(retry_note):
    calls.append(retry_note)
    return compose.parse(types.SimpleNamespace(content=[
        blk("Refinery output rose 4% in January.", (0, 1)),
        blk(f"{PLANTED}, officials said on Tuesday."),                    # uncited → dropped
        blk("The port handled 55 ships in March.", (1, 2))]), CLAIMS)     # 55 not in span → dropped

kept = validate.compose_validated(c, run.run_id, "world", CLAIMS, "p", "World", 200, stub_compose)
check("an enforced violation retries once, with the violation list", len(calls) == 2 and calls[0] is None
      and "no citation" in (calls[1] or ""), calls)
check("…and the offending blocks are dropped after the second try",
      [k["text"] for k in kept] == ["Refinery output rose 4% in January."], kept)
def stub_lean(note):
    return [{"text": "Refinery output rose 4% in January.", "claim_ids": [C1["claim_id"]],
             "citations": [(0, 0, 1)], "para_start": True},
            {"text": "Officials announced a new port law.", "claim_ids": [], "citations": [], "para_start": True},
            {"text": "That law handled 40 ships in March.", "claim_ids": [C2["claim_id"]],
             "citations": [(0, 1, 2)], "para_start": False},
            {"text": "The port handled 40 ships in March.", "claim_ids": [C2["claim_id"]],
             "citations": [(0, 1, 2)], "para_start": False}]


lean = validate.compose_validated(c, run.run_id, "lean", CLAIMS, "p", "Lean", 200, stub_lean)
check("a sentence leaning on a dropped one goes with it; the paragraph's next standalone sentence opens it",
      [k["text"] for k in lean] == ["Refinery output rose 4% in January.", "The port handled 40 ships in March."]
      and lean[1]["para_start"] is True, lean)
emptied = validate.compose_validated(c, run.run_id, "ai", CLAIMS, "p", "AI", 200,
                                     lambda note: compose.parse(types.SimpleNamespace(content=[blk(PLANTED + ".")]),
                                                                CLAIMS))
check("a section that loses every block records a validation_emptied gap", emptied == [] and c.execute(
    "SELECT kind FROM gaps WHERE run_id=? AND section_id='ai'", (run.run_id,)).fetchone()[0] == "validation_emptied")
tag = render.agency_tag(c, [C1["claim_id"], C2["claim_id"]])
check("tags are built by code from agency, with † when secondhand", tag == "[Wire One, Reuters†]", tag)
draft = render.save_draft(c, run, "brief", [{"id": "world", "title": "World",
                                             "sentences": [{"text": k["text"], "claim_ids": k["claim_ids"],
                                                            "tag": tag} for k in kept]}], signal_note="note")
check("the draft and its sentences are stored before rendering",
      c.execute("SELECT COUNT(*) FROM draft_sentences WHERE draft_id=?", (draft,)).fetchone()[0] == 1)
md = "\n\n".join(f"{k['text']} {tag}" for k in kept)
pdf, sha = render.render_pdf(c, draft, "Brief", md, "mobile", os.path.join(T, "data", "brief", "pdf", "b.pdf"),
                             maker=documents._make_pdf_basic)
txt = subprocess.run(["pdftotext", pdf, "-"], capture_output=True).stdout.decode()
check("the PDF holds the kept sentence and not the planted fact", "Refinery output" in txt
      and "green cheese" not in txt, txt[:300])
check("its sha256 is recorded on the draft", c.execute("SELECT pdf_sha256 FROM drafts WHERE draft_id=?",
                                                       (draft,)).fetchone()[0] == sha)

import sqlite3 as _sq  # noqa: E402
from skills.grounded import persist  # noqa: E402
VDB = os.path.join(T, "vault.db")
_v = _sq.connect(VDB)
_v.executescript("CREATE TABLE documents (id INTEGER PRIMARY KEY, filename TEXT UNIQUE, source_type TEXT);"
                 "CREATE TABLE chunks (id INTEGER PRIMARY KEY, document_id INTEGER, chunk_text TEXT);"
                 "INSERT INTO documents VALUES (1, '2030-02-01.md', 'produced_doc'), (2, 'notes.pdf', 'pdf');"
                 "INSERT INTO chunks VALUES (1, 1, 'old brief'), (2, 2, 'other');")
_v.commit(); _v.close()
n = persist._drop_vault_copy("2030-02-01.md", db=VDB)
_v = _sq.connect(VDB)
check("a same-day redo replaces the earlier vault copy of that product file, and nothing else",
      n == 1 and _v.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1
      and _v.execute("SELECT document_id FROM chunks").fetchall() == [(2,)])
_v.close()

def para(texts):
    return [{"text": t, "claim_ids": [C1["claim_id"]], "citations": [(0, 0, 1)], "para_start": i == 0}
            for i, t in enumerate(texts)]


long_section = para(["Refinery output rose 4% in January.", "Output was steady."]) + \
    para(["The port was busy in March.", "Traffic was normal for the season."])
calls2 = []
trimmed = validate.compose_validated(c, run.run_id, "len", CLAIMS, "p", "Len", 10,
                                     lambda note: calls2.append(note) or [dict(b) for b in long_section])
check("too long only: no rewrite; the last whole story goes, not a sentence tail",
      len(calls2) == 1 and [b["text"] for b in trimmed] == ["Refinery output rose 4% in January.",
                                                            "Output was steady."], (calls2, trimmed))
check("a section within 15% of its budget passes C5", validate.trim_to_budget(long_section[:2], 9) ==
      long_section[:2] and not validate.check_section(c, run.run_id, long_section[:2], CLAIMS, 9, rn)[0])

def stub_colon(note):
    return [{"text": "On Saturday:", "claim_ids": [], "citations": [], "para_start": True},
            {"text": "the port handled 40 ships in March.", "claim_ids": [C2["claim_id"]],
             "citations": [(0, 1, 2)], "para_start": False},
            {"text": "Refinery output rose 4% in January.", "claim_ids": [C1["claim_id"]],
             "citations": [(0, 0, 1)], "para_start": False}]


colon = validate.compose_validated(c, run.run_id, "colon", CLAIMS, "p", "Colon", 200, stub_colon)
check("a dropped lead-in ending in a colon: the continuation is kept, capitalised, and opens (29 Nov)",
      [(k["text"], k["para_start"]) for k in colon] == [("The port handled 40 ships in March.", True),
                                                        ("Refinery output rose 4% in January.", False)],
      [(k["text"], k["para_start"]) for k in colon])


def stub_frag(note):
    return [{"text": "Donald Trump,", "claim_ids": [], "citations": [], "para_start": True},
            {"text": "in his second stint, handled 40 ships in March.", "claim_ids": [C2["claim_id"]],
             "citations": [(0, 1, 2)], "para_start": False},
            {"text": "Refinery output rose 4% in January.", "claim_ids": [C1["claim_id"]],
             "citations": [(0, 0, 1)], "para_start": False}]


frag = validate.compose_validated(c, run.run_id, "frag", CLAIMS, "p", "Frag", 200, stub_frag)
check("…any other dropped lead-in takes the lower-case continuation with it; the next whole sentence opens",
      [(k["text"], k["para_start"]) for k in frag] == [("Refinery output rose 4% in January.", True)],
      [(k["text"], k["para_start"]) for k in frag])

print("G7 delivery")
outbox.beat()
status = deliver.deliver_signal(c, draft, pdf, "Brief", "+10000000000", key="r_ok", poll=0, timeout=0,
                                sleep=lambda s: outbox.write_receipt("r_ok", "sent"))
check("a sent receipt → sent", status == "sent", status)
NOTES = []
real_notify = outbox.notify
outbox.notify = lambda kind, text, **k: NOTES.append(text) or "queued"
status = deliver.deliver_signal(c, draft, pdf, "Brief", "+10000000000", key="r_none", poll=1, timeout=2,
                                sleep=lambda s: None)
check("no receipt in time → unknown, never sent", status == "unknown", status)
check("…and an urgent note says it was NOT delivered", NOTES and "NOT delivered" in NOTES[-1], NOTES)
os.remove(os.path.join(os.environ["CHIP_OUTBOX_DIR"], ".heartbeat"))
DIRECT = []
outbox.direct_send = lambda text, recipient=None, attachments=None: DIRECT.append(attachments) or True
status = deliver.deliver_signal(c, draft, pdf, "Brief", "+10000000000", key="r_direct")
check("a stale heartbeat → direct_send with the PDF attached", status == "sent_direct" and DIRECT == [[pdf]],
      (status, DIRECT))
outbox.direct_send = lambda text, recipient=None, attachments=None: False
status = deliver.deliver_signal(c, draft, pdf, "Brief", "+10000000000", key="r_fail")
check("a failed direct send → failed, with a note", status == "failed" and "NOT delivered" in NOTES[-1])
check("shadow sends nothing and records shadow",
      deliver.deliver_signal(c, draft, pdf, "Brief", shadow=True) == "shadow")
rows = [r[0] for r in c.execute("SELECT status FROM deliveries WHERE draft_id=? ORDER BY delivery_id", (draft,))]
check("every outcome is recorded", rows == ["sent", "unknown", "sent_direct", "failed", "shadow"], rows)
outbox.notify = real_notify

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
