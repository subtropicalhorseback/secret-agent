"""Course lesson pipeline (spec 7.4–7.9, 4.6; amendments A1, A2; tests C3–C7).

Standalone, no pytest, no network, no real models. Search, pages, the
citations model, the tagger, the judges, the composer, the embedder, Drive and
Signal are fakes; every store is a temp dir; the course is invented (five
lessons in January 2030). Exits non-zero on failure.
"""
import os
import re
import sys
import tempfile
import types
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="chile_pipeline_")
for k, v in {"CHIP_GROUNDED_DB": "g.db", "CHIP_GROUNDED_DIR": "files", "CHIP_GROUNDED_DATA_ROOT": "data",
             "CHIP_CHILE_PDF_DIR": "data/chile/pdf", "CHIP_CHILE_LESSONS_DIR": "data/chile/lessons",
             "CHIP_CHILE_REFERENCE_DIR": "data/chile/reference", "CHIP_OUTBOX_DIR": "outbox",
             "CHIP_WEBLOG_DIR": "weblog", "CHIP_WEB_DB": "web.db", "CHIP_GOOGLE_DB": "google.db",
             "CHIP_GOOGLE_TOKEN": "token.json", "CHIP_WORKLOG_DIR": "wl"}.items():
    os.environ[k] = os.path.join(T, v)
os.environ["SHARED_DRIVE_FOLDER_ID"] = "SHAREDFOLDER"
open(os.environ["CHIP_GOOGLE_TOKEN"], "w").write("{}")

import chip_config  # noqa: E402
from skills import confirmations, documents, google_tools, outbox, provenance  # noqa: E402
from skills.chile import build, deliver as chile_deliver, sources, syllabus  # noqa: E402
from skills.grounded import deliver as gdeliver, runs, store  # noqa: E402
import scripts.chile_build as build_script  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


SYL = {"course": {"title": "Example Course", "start": "2030-01-07", "end": "2030-01-11", "skip": [],
                  "footer": "Prepared for an example study trip.", "drive_from_lesson": 3,
                  "spanish_variety": "neutral Latin American Spanish", "section_words": [220, 300]},
       "phases": [{"n": 1, "title": "Land", "lessons": [1, 3], "strand": "present tense", "round": 2},
                  {"n": 2, "title": "Economy", "lessons": [4, 5], "strand": "numbers aloud", "round": 3}],
       "lessons": [{"n": 1, "topic": "Rivers of the north", "anchors": ["river", "valley", "water"]},
                   {"n": 2, "topic": "The copper mines", "anchors": ["copper", "mine", "ore"]},
                   {"n": 3, "topic": "The port cities", "anchors": ["port", "harbour", "ships"]},
                   {"n": 4, "topic": "Fruit exports", "anchors": ["fruit", "cherries", "exports"]},
                   {"n": 5, "topic": "Money today", "dated": True, "anchors": ["peso", "bank", "rate"]}]}
CFG = {"domains": {"lib.example.invalid": "Example Library", "news.example.invalid": "Example News",
                   "wiki.example.invalid": "Example Wiki"}, "lead_only": {"wiki.example.invalid"}}
syllabus.load = lambda data=None: SYL
sources.load = lambda: CFG
_real_yaml = chip_config.load_yaml_config
chip_config.load_yaml_config = lambda name: SYL if name == "chile/syllabus" else _real_yaml(name)


def page(topic_word, n, extra=""):
    sents = [f"The {topic_word} report number {i} said the {topic_word} figures for the year reached "
             f"{n}{i}.5 units across the northern region in 2029." for i in range(1, 7)]
    return "<html><body><article>" + "".join(f"<p>{s}</p>" for s in sents) + extra + "</article></body></html>"

PAGES, SEARCH_OFF = {}, set()


def fake_search(q, k):
    word = q.split()[0].lower()
    if any(w in q.lower() for w in SEARCH_OFF):
        return []
    urls = [f"https://lib.example.invalid/{word}", f"https://news.example.invalid/{word}",
            f"https://wiki.example.invalid/{word}", f"https://elsewhere.example.invalid/{word}"]
    for u in urls:
        PAGES.setdefault(u, page(word, len(word)))
    return [{"href": u, "title": f"{word} page", "body": "summary"} for u in urls]

FETCHED = []


def fake_http(url, headers=None, auth=None, params=None):
    FETCHED.append(url)
    return (200, PAGES[url].encode()) if url in PAGES else (404, b"")


def x_call(msgs, system, model):
    text = msgs[0]["content"][0]["source"]["data"]
    out = []
    for s in re.split(r"(?<=\.)\s+", text):
        if len(s.split()) >= 6 and s in text:
            a = text.index(s)
            out.append(types.SimpleNamespace(type="text", text=s, citations=[types.SimpleNamespace(
                type="char_location", cited_text=s, start_char_index=a, end_char_index=a + len(s))]))
    return types.SimpleNamespace(content=out)

S1_MODE = {"error": False}
VOCAB_MODE = {"bad": False}


def j_call(prompt, schema):
    if "vocab" in schema["properties"]:
        sp = prompt.split("Spanish text:", 1)[1]
        words = []
        for w in re.findall(r"[a-záéíóúñ]{5,}", sp.lower()):
            if w not in words:
                words.append(w)
        vocab = [{"term": ("palabrainventada" if VOCAB_MODE["bad"] else w), "gloss": "gloss"} for w in words[:7]]
        return {"vocab": vocab, "items": ["¿Qué dice la fuente?", "¿Cuántas unidades se reportan?", "¿Dónde?"]}
    lines = re.findall(r"^(\d+)\. (.+)$", prompt, re.M)
    out = []
    for i, text in lines:
        tags = [a for l in SYL["lessons"] for a in l["anchors"] if a in text.lower()]
        out.append({"i": int(i), "entities": [{"name": "Northern Region", "kind": "place"}],
                    "tags": tags or ["none"], "event_date": "unknown", "numbers": []})
    return {"items": out}


def g_call(prompt):
    if "SPAN" in prompt:
        n = len(re.findall(r"CLAIM:", prompt))
        return {"verdicts": [{"i": i, "verdict": "supported"} for i in range(1, n + 1)]}
    n = len(re.findall(r"^\d+\. ", prompt, re.M))
    if S1_MODE.get("once"):
        S1_MODE["once"] -= 1
        first = re.search(r"^1\. (.+)$", prompt, re.M).group(1)
        return {"verdicts": [{"i": 1, "verdict": "error", "correction": first.replace("Según", "De acuerdo con")}]
                + [{"i": i, "verdict": "ok"} for i in range(2, n + 1)]}
    v = "error" if S1_MODE["error"] else "ok"
    return {"verdicts": [{"i": i, "verdict": v, "correction": "fix"} for i in range(1, n + 1)]}

BUDGETS = []


def c_call(msgs, model):
    blocks = msgs[0]["content"][0]["source"]["content"]
    prompt = msgs[0]["content"][1]["text"]
    es = "Spanish section" in prompt
    m = re.search(r"At most (\d+) words", prompt) if es else re.search(r"–(\d+) words", prompt)
    budget = int(m.group(1))
    if not es:
        BUDGETS.append(budget)
    out, words = [], 0
    for i, b in enumerate(blocks):
        s = (f"Según la fuente de la región, {b['text']}" if es else b["text"])
        if words + len(s.split()) > budget:
            break
        words += len(s.split())
        out.append(types.SimpleNamespace(type="text", text=s + " ", citations=[types.SimpleNamespace(
            type="content_block_location", document_index=0, start_block_index=i, end_block_index=i + 1)]))
    return types.SimpleNamespace(content=out)

CALLS = {"extract": x_call, "json": j_call, "gemini": g_call, "compose": c_call, "embed": lambda t: [0.1] * 768}
TWO_PAGES = {"on": False}
PROFILES = []


def maker(title, md, profile, out):
    PROFILES.append(profile)
    body = ("Line of text.\n\n" * 120) if TWO_PAGES["on"] else "Lesson body."
    return documents._make_pdf_basic(title, body, profile, out)

NOTES = []
notify = lambda kind, text, **k: NOTES.append(text) or "queued"  # noqa: E731
outbox.notify = notify
c = store.connect()


def run_for(day, kind="build"):
    return runs.start_run("chile", kind, day, force=True, conn=c)


def build_n(n, day="2030-01-03", shadow=False):
    return build.build_lesson(n, c, run_for(day), syl=SYL, shadow=shadow, calls=CALLS, search=fake_search,
                              http_get=fake_http, notify=notify, maker=maker)


print("nightly build — one lesson, sources curated")
check("the build night before lesson 1 targets lesson 1 only",
      build_script.targets(c, date(2030, 1, 4), SYL) == [1], build_script.targets(c, date(2030, 1, 4), SYL))
_syl2 = dict(SYL, course=dict(SYL["course"], pipeline_from_lesson=2))
check("before the pipeline's first lesson, the nightly build builds nothing (job002 sends those)",
      build_script.due(c, date(2030, 1, 4), _syl2) == [], build_script.due(c, date(2030, 1, 4), _syl2))
check("…unless a lesson is asked for by number", build_script.due(c, date(2030, 1, 4), _syl2, explicit=1) == [1])
row = build_n(1)
check("lesson 1 builds", row["status"] == "built", row)
check("exactly one lesson row was made", c.execute("SELECT COUNT(*) FROM chile_lessons").fetchone()[0] == 1)
check("no message to the admin on success", NOTES == [], NOTES)
check("a URL outside the allowlist is never fetched", not any("elsewhere" in u for u in FETCHED), FETCHED)
check("the PDF's sha256 is recorded", row["pdf_sha256"] == store.sha256_file(row["pdf_path"]))
import json as _json
d = _json.loads(c.execute("SELECT draft_json FROM drafts WHERE draft_id=?",
                          (row["draft_id"],)).fetchone()[0])["extra"]["header"]
check("the header line comes from the syllabus and calendar",
      "Lesson 1 · Monday, 7 January 2030 · Phase I: Land" in d, d[:300])
uncited = c.execute("SELECT COUNT(*) FROM draft_sentences WHERE draft_id=? AND claim_ids_json='[]'",
                    (row["draft_id"],)).fetchone()[0]
check("every sentence in the lesson cites a verified claim", uncited == 0)
check("the lesson profile was used", set(PROFILES) == {"lesson"})

print("held_sources")
SEARCH_OFF.update({"copper", "mine", "ore"})
row2 = build_n(2)
check("too few sources → held_sources with one line to the admin",
      row2["status"] == "held_sources" and len(NOTES) == 1 and "Chile lesson 2 held" in NOTES[0], (row2, NOTES))

print("shadow builds (WP-C3) are never delivered")
rs = build_n(1, day="2030-01-04", shadow=True)
check("a shadow build is recorded as built but marked shadow", rs["status"] == "built" and rs["reason"] == build.SHADOW)
check("…does not supersede the real build", c.execute(
    "SELECT COUNT(*) FROM chile_lessons WHERE n=1 AND status='built'").fetchone()[0] == 2)
check("…and is not final, so the real nightly build still runs", not build.is_final(build.latest(c, 1)))
c.execute("DELETE FROM chile_lessons WHERE n=1 AND reason=?", (build.SHADOW,)); c.commit()

print("WP-C3 holiday shadow walks forward one lesson a night")
cs = store.connect(os.path.join(T, "shadow.db"))
walked = []
for night in range(3):
    t = build_script.targets(cs, date(2030, 1, 2), SYL, shadow=True)
    walked += t
    for n in t:
        build.build_lesson(n, cs, runs.start_run("chile", "build", f"2030-01-0{night + 1}", force=True, conn=cs),
                           syl=SYL, shadow=True, calls=CALLS, search=fake_search, http_get=fake_http,
                           notify=notify, maker=maker)
check("three shadow nights build lessons 1, 2, 3 (not lesson 1 three times)", walked == [1, 2, 3], walked)

print("C3 one-page rule")
TWO_PAGES["on"] = True
BUDGETS.clear(); PROFILES.clear()
row4 = build_n(4)
TWO_PAGES["on"] = False
check("over one page → re-composed at 15% smaller budgets, twice", BUDGETS[:3] == [300, 255, 216], BUDGETS)
check("…then held_length", row4["status"] == "held_length", row4)
check("type size never changes: every render used the lesson profile", set(PROFILES) == {"lesson"}, PROFILES)

print("C7 Spanish checks")
S1_MODE["error"] = True
r = build_n(4, day="2030-01-08")
S1_MODE["error"] = False
check("an S1 grammar error twice → held_spanish", r["status"] == "held_spanish", r)
VOCAB_MODE["bad"] = True
r = build_n(4, day="2030-01-08")
VOCAB_MODE["bad"] = False
check("S2: vocabulary missing from the Spanish text → held_spanish", r["status"] == "held_spanish", r)
S1_MODE["once"] = 1
r = build_n(4, day="2030-01-08")
check("S1 objects once with a fix: the judge's correction is taken, no rewrite, the lesson builds",
      r["status"] != "held_spanish" and S1_MODE["once"] == 0, r)

from skills.chile import spanish as _es  # noqa: E402
check("S2 accepts a term whose words appear with other endings, and still catches a missing one",
      _es.s2_missing([("cazador-recolector", "hunter-gatherer"), ("momia", "mummy"), ("ballena", "whale")],
                     "Una cultura de pescadores y cazadores-recolectores hizo momias.", []) == ["ballena"])
check("S1 ignores a 'correction' that only changes punctuation", _es.s1_check(
    ["Desde el 8.000 a.C. floreció una cultura."],
    lambda p: {"verdicts": [{"i": 1, "verdict": "error", "correction": "Desde el 8000 a. C. floreció una cultura"}]}) == [])
check("…but flags a real change", _es.s1_check(
    ["La cultura es en el norte."],
    lambda p: {"verdicts": [{"i": 1, "verdict": "error", "correction": "La cultura está en el norte."}]}) != [])

print("C6 a held lesson retries and goes out the next morning, in order")
SEARCH_OFF.clear()
check("the next night retries held lesson 2 before building lesson 3",
      build_script.targets(c, date(2030, 1, 8), SYL) == [2, 3], build_script.targets(c, date(2030, 1, 8), SYL))
build_n(2, day="2030-01-08")
row3 = build_n(3, day="2030-01-08")
SENT, INGEST = [], []


def fake_signal(conn, draft_id, path, caption, key=None, shadow=False, what=None, **k):
    SENT.append(caption); gdeliver._record(conn, draft_id, "signal", "sent", key); return "sent"


class FakeDrive:
    def __init__(self):
        self.up = []

    def drive_upload(self, name, parent, data, mime):
        self.up.append((name, parent, data)); return {"id": f"F{len(self.up)}"}

google_tools.API = FakeDrive()
status, results = chile_deliver.run_delivery(c, run_for("2030-01-07", "deliver"), date(2030, 1, 7), syl=SYL,
                                             notify=notify, signal=fake_signal, vpn_down=False,
                                             ingest_fn=lambda p, t, x, domain: INGEST.append(domain) or True)
check("lesson 1 day: lesson 1 goes to Signal only (before drive_from_lesson, A1)",
      SENT == ["Chile lesson 1: Rivers of the north"] and google_tools.API.up == [], (SENT, google_tools.API.up))
check("…is marked delivered and ingested into the chile domain",
      build.latest(c, 1)["status"] == "delivered" and INGEST == ["chile"])
SENT.clear()
status, results = chile_deliver.run_delivery(c, run_for("2030-01-09", "deliver"), date(2030, 1, 9), syl=SYL,
                                             notify=notify, signal=fake_signal, vpn_down=False,
                                             ingest_fn=lambda *a, **k: True)
check("lesson 3 day: late lesson 2 goes out first, then lesson 3",
      SENT == ["Chile lesson 2: The copper mines", "Chile lesson 3: The port cities"], SENT)
check("lesson 3 (from drive_from_lesson) goes to the shared folder too",
      [u[1] for u in google_tools.API.up] == ["SHAREDFOLDER"], google_tools.API.up)
check("…audited as chile_pipeline", "chile_pipeline" in provenance.audit_log(5))

print("C4 Drive gates")
r3 = build.latest(c, 3)
check("a delivered lesson can't be uploaded again (not built)", chile_deliver.drive_sink.upload(
    r3, "x", conn=c)[0] == "failed")
row4b = build_n(4, day="2030-01-09")
open(row4b["pdf_path"], "ab").write(b"tampered")
st, ref = chile_deliver.drive_sink.upload(row4b, "Fruit exports", conn=c)
check("a file that doesn't match its recorded sha256 is refused", st == "failed" and "sha256" in ref, ref)
row4c = build_n(4, day="2030-01-10")
real_hits = provenance.privacy_hits
provenance.privacy_hits = lambda text, **k: ["a phone number"]
n_up = len(google_tools.API.up)
st, ref = chile_deliver.drive_sink.upload(row4c, "Fruit exports", conn=c)
provenance.privacy_hits = real_hits
check("a privacy_hits hit → no upload, an urgent note", st == "held" and len(google_tools.API.up) == n_up
      and "NOT put in the shared folder" in NOTES[-1], (st, NOTES[-1:]))
try:
    google_tools.pipeline_upload(build.latest(c, 1)["pdf_path"], "x", 1, 1, conn=c)
    a1 = "uploaded"
except google_tools.PipelineUploadRefused as e:
    a1 = str(e)
check("A1: a lesson before drive_from_lesson can never be uploaded", "Signal only" in a1, a1)
st, ref = chile_deliver.drive_sink.upload(row4c, "Fruit exports", conn=c)
check("built, sha256 matching and clean → uploaded", st == "sent" and len(google_tools.API.up) == n_up + 1, ref)
check("no confirmation request is ever created by the pipeline", confirmations._PENDING == {})

print("C5 [dated] refresh")
row5 = build_n(5, day="2030-01-10")
check("the dated lesson builds, its number sentences marked for the refresh check", row5["status"] == "built" and c.execute(
    "SELECT COUNT(*) FROM draft_sentences WHERE draft_id=? AND tag='dated'", (row5["draft_id"],)).fetchone()[0] > 0)
_txt5 = " ".join(r[0] for r in c.execute("SELECT text FROM draft_sentences WHERE draft_id=?", (row5["draft_id"],)))
check("…with a real date in the text and no [dated] tag (3 Dec 2026)",
      "[dated" not in _txt5 and re.search(r"\(as of [A-Z][a-z]+ \d{4}\)", _txt5), _txt5[:300])
from skills.chile import build as _b
_d = _b._dated(["The peso fell 3%.", "Copper rose.", "It cost 950 pesos.", "Rates held at 5%."], "2027-01-04")
check("_dated: one date per paragraph, before the full stop",
      _d == ["The peso fell 3% (as of January 2027).", "Copper rose.", "It cost 950 pesos (as of January 2027).",
             "Rates held at 5%."], _d)
SENT.clear()
status, res = chile_deliver.run_delivery(c, run_for("2030-01-11", "deliver"), date(2030, 1, 11), syl=SYL,
                                         notify=notify, signal=fake_signal, vpn_down=False,
                                         ingest_fn=lambda *a, **k: True, http_get=fake_http, calls=CALLS,
                                         search=fake_search, maker=maker)
check("spans unchanged → the built version goes out unchanged (after late lesson 4, in order)",
      build.latest(c, 5)["version"] == row5["version"] and SENT[-1] == "Chile lesson 5: Money today", (SENT, res))
c.execute("UPDATE chile_lessons SET status='built' WHERE n=5 AND version=?", (row5["version"],)); c.commit()
for u in list(PAGES):
    if u.endswith("/peso") or u.endswith("/bank") or u.endswith("/rate") or u.endswith("/money"):
        PAGES[u] = page("changed", 9)
SENT.clear()
status, res = chile_deliver.run_delivery(c, run_for("2030-01-11", "deliver"), date(2030, 1, 11), syl=SYL,
                                         notify=notify, signal=fake_signal, vpn_down=False,
                                         ingest_fn=lambda *a, **k: True, http_get=fake_http, calls=CALLS,
                                         search=fake_search, maker=maker)
check("a changed span → a new version is rebuilt and delivered",
      build.latest(c, 5)["version"] > row5["version"] and SENT == ["Chile lesson 5: Money today"], (SENT, res))
latest5 = build.latest(c, 5)
c.execute("UPDATE chile_lessons SET status='built' WHERE n=5 AND version=?", (latest5["version"],)); c.commit()
for u in list(PAGES):
    if "changed" in PAGES[u]:
        PAGES[u] = page("gone", 3)
SEARCH_OFF.update({"money", "peso", "bank", "rate"})
SENT.clear(); n_notes = len(NOTES)
status, res = chile_deliver.run_delivery(c, run_for("2030-01-11", "deliver"), date(2030, 1, 11), syl=SYL,
                                         notify=notify, signal=fake_signal, vpn_down=False,
                                         ingest_fn=lambda *a, **k: True, http_get=fake_http, calls=CALLS,
                                         search=fake_search, maker=maker)
check("a rebuild that fails → nothing delivered, one hold line", SENT == [] and len(NOTES) == n_notes + 1
      and "Chile lesson 5 held" in NOTES[-1], (SENT, NOTES[n_notes:]))

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
