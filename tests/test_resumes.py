"""Tailored resumes (skills/resumes.py, 27 Dec 2026): base parse, the bullet bank (base, older resumes
checked verbatim, NDA flag, the approval form), the line checks, rendering that keeps the base's layout,
the page-count retry, the gates and the tool.

Standalone, no pytest, no network, no model: an invented resume built here, temp DBs and folders, stubbed
model calls. One real LibreOffice conversion (the end-to-end tailor). Exits non-zero on failure.
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="resumes_test_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_FORMS_DB": "forms.db", "CHIP_JOB_SEARCH_DB": "jobs.db", "CHIP_RESUMES_DB": "resumes.db",
             "CHIP_RESUMES_BASE_DIR": "base", "CHIP_RESUMES_OUT_DIR": "out", "CHIP_RESUMES_CONFIG": "resumes.yaml",
             "CHIP_MEDIA_DIR": "media", "CHIP_SKILLS_DISABLED": "skills_off.json"}.items():
    os.environ[k] = os.path.join(T, v)

import docx  # noqa: E402
from docx.shared import Inches, Pt  # noqa: E402

import chip_config  # noqa: E402
from skills import documents  # noqa: E402
from skills import resumes as R  # noqa: E402

R.WRITES_OK = lambda act="": True

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:500]}")


ADMIN = chip_config.ADMIN_PHONE
P = R.person_of(ADMIN)
with open(os.environ["CHIP_RESUMES_CONFIG"], "w") as f:
    json.dump({"people": {P: {"name_pattern": "Test-Person-Resume",
                              "nda": [{"employer": "ACME CORP", "no_metrics": True}]}}}, f)   # JSON is YAML

ACME_B = ["Built a routing program for 3 delivery teams, cutting order backlog by 40% in one quarter.",
          "Led renovations of cold rooms with partner teams and wrote the playbook used by packers."]
ACME_MIXED = ("Safety: ", "wrote guidance on allergen labels adopted across the org and taught it to new staff.")
GLOBEX_B = ["Briefed senior leaders weekly on delivery trends using SQL dashboards and plain written notes.",
            "Ran 12 checks of supplier scales and closed every finding on schedule with the owners."]
SUMMARY = ("Operations leader with a decade of logistics and program work across public and private teams, "
           "building ordering processes that scale.")


def _bullet(d, text_runs):
    try:
        p = d.add_paragraph(style="List Paragraph")
    except KeyError:
        p = d.add_paragraph(style="List Bullet")
    for t, bold in text_runs:
        r = p.add_run(t)
        r.bold = bold
    num = p._p.get_or_add_pPr().get_or_add_numPr()
    num.get_or_add_ilvl().val = 0
    num.get_or_add_numId().val = 1
    return p


def make_resume(path, acme=ACME_B, mixed=True):
    d = docx.Document()
    s = d.sections[0]
    s.left_margin = s.right_margin = s.top_margin = s.bottom_margin = Inches(0.5)
    d.styles["Normal"].font.size = Pt(10)
    p = d.add_paragraph()
    p.add_run("PAT EXAMPLE").bold = True
    d.add_paragraph("Springfield, ZZ | pat@example.invalid | 555-0100")
    d.add_paragraph(SUMMARY)
    d.add_paragraph().add_run("EDUCATION").bold = True
    p = d.add_paragraph()
    p.add_run("STATE UNIVERSITY, Springfield, ZZ").bold = True
    p.add_run("\t2010 – 2014")
    d.add_paragraph("B.A., Political Science")
    d.add_paragraph().add_run("EXPERIENCE").bold = True
    p = d.add_paragraph()
    p.add_run("ACME CORP, Springfield, ZZ").bold = True
    p.add_run("\t2020 – Present")
    d.add_paragraph().add_run("Program Manager").italic = True
    for b in acme:
        _bullet(d, [(b, None)])
    if mixed:
        _bullet(d, [(ACME_MIXED[0], True), (ACME_MIXED[1], None)])
    p = d.add_paragraph()
    p.add_run("GLOBEX LLC, Shelbyville, ZZ").bold = True
    p.add_run("\t2016 – 2020")
    d.add_paragraph().add_run("Analyst").italic = True
    for b in GLOBEX_B:
        _bullet(d, [(b, None)])
    d.add_paragraph().add_run("ADDITIONAL").bold = True
    d.add_paragraph("Skills: SQL, Python, risk assessment")
    d.save(path)
    return path


BASE = make_resume(os.path.join(T, "invented_base.docx"))
os.makedirs(R.base_dir(P), exist_ok=True)
shutil.copy(BASE, os.path.join(R.base_dir(P), "base.docx"))

print("parse")
st = R.parse(docx.Document(BASE))
check("summary found under a capitalised name heading", st["summary"] == 2, st)
check("two roles with employer, dates and title",
      [(r["employer"], r["dates"], r["title"]) for r in st["roles"]] ==
      [("ACME CORP, Springfield, ZZ", "2020 – Present", "Program Manager"),
       ("GLOBEX LLC, Shelbyville, ZZ", "2016 – 2020", "Analyst")], st["roles"])
check("bullets per role", [len(r["bullets"]) for r in st["roles"]] == [3, 2])
check("education's dated line is not a role", all("STATE" not in r["employer"] for r in st["roles"]))
check("employer key", R.employer_key("ACME CORP, Springfield, ZZ") == "ACME CORP")

print("bank from the base")
c = R.connect()
n = R.bank_from_base(c, P, BASE)
rows = {r["text"]: r for r in R.bank_rows(c, P)}
check("every bullet and the summary go in", n == 6, n)
check("an NDA employer's line with a figure is proposed and flagged",
      rows[ACME_B[0]]["status"] == "proposed" and "NDA" in rows[ACME_B[0]]["flag"], dict(rows[ACME_B[0]]))
check("an NDA employer's line with no figure is approved", rows[ACME_B[1]]["status"] == "approved")
check("another employer's figure is fine", rows[GLOBEX_B[1]]["status"] == "approved"
      and rows[GLOBEX_B[1]]["employer"] == "GLOBEX LLC")
check("the summary is a summary line", rows[SUMMARY]["section"] == "summary")
check("a second fill adds nothing", R.bank_from_base(c, P, BASE) == 0)

print("bank from an older resume (verbatim only)")
OLD = make_resume(os.path.join(T, "older.docx"), acme=["Managed a supplier order queue end to end for the region."],
                  mixed=False)
R.SPLIT = lambda text: {"roles": [
    {"employer": "Acme Corporation", "title": "Analyst", "bullets": [
        "Managed a supplier order queue end to end for the region.",
        "Saved the company $4M with a new routing model."]},          # not in the file: refused
    {"employer": "Globex LLC, Shelbyville", "title": "Analyst", "bullets": [GLOBEX_B[0]]}]}   # already banked
added, refused = R.bank_from_older(c, P, OLD)
check("a verbatim bullet is added, an invented one refused", (added, refused) == (1, 1), (added, refused))
new = c.execute("SELECT * FROM bank WHERE text LIKE 'Managed a supplier%'").fetchone()
check("an older resume's employer name maps to the base's ('Acme Corporation' -> ACME CORP)",
      new is not None and new["employer"] == "ACME CORP" and new["status"] == "proposed", new and dict(new))
check("employer mapping keeps a stranger apart", R.match_employer("Initech", ["ACME CORP"]) == "INITECH")

print("the approval form")
spec = R.bank_form_spec(c, P)
opts = [o for q in spec["questions"] for o in q["options"]]
pre = [o for q in spec["questions"] for o in q.get("prefill_many", [])]
flag_id = rows[ACME_B[0]]["id"]
check("every bank line is offered", len(opts) == 7, len(opts))
check("the NDA-flagged line is unticked, others ticked",
      not any(o.startswith(f"B{flag_id}:") for o in pre) and len(pre) == 6, pre)
from skills import forms  # noqa: E402
norm = forms.normalize(spec)
check("the spec is a valid form", len(norm["questions"]) == len(spec["questions"]))
acme_q = next(q for q in spec["questions"] if q["label"].startswith("ACME"))
ans = {q["key"]: [o for o in q.get("prefill_many", []) if not o.startswith(f"B{new['id']}:")]
       for q in spec["questions"]}
msg = R.on_bank_form(ADMIN, ans, spec)
st_rows = {r["id"]: r["status"] for r in c.execute("SELECT id, status FROM bank WHERE person=?", (P,))}
check("ticked lines approved, unticked set aside", st_rows[flag_id] == "retired" and st_rows[new["id"]] == "retired"
      and st_rows[rows[ACME_B[1]]["id"]] == "approved" and "5 lines approved, 2 set aside" in msg, (msg, st_rows))
# put the NDA line back to proposed: its figure must stay out of tailoring either way
c.execute("UPDATE bank SET status='proposed' WHERE id=?", (flag_id,))
c.commit()

print("line checks")
src = ACME_B[1]
check("a light reword passes",
      R.check_line("Led cold room renovations with partner teams and wrote the playbook packers use.", src)
      is None)
check("a planted number is refused", "figure" in (R.check_line(src.replace("cold rooms", "40 cold rooms"), src)
                                                  or ""))
check("a planted acronym is refused", "name or term" in (R.check_line(src.replace("partner teams", "NIST teams"), src) or ""))
check("a planted tool name is refused", "tableau" in (R.check_line(
    "Led renovations of cold rooms with Tableau and wrote the playbook used by packers.", src) or ""))
check("an over-long reword is refused", "longer" in (R.check_line(src + " " + src, src) or ""))
check("a reword too far from the source is refused", "too far" in (R.check_line(
    "Oversaw quarterly planning cycles, budgeting and hiring pipelines for regional offices.", src) or ""))
check("a sentence-start capital isn't a new name", R.check_line(
    "Led renovations of cold rooms with partner teams. Wrote the playbook used by packers.", src) is None)
check("'3 key programs' -> '3 programs' keeps the same figure",
      R.check_line("Ran 3 programs for partner teams.", "Ran 3 key programs for partner teams.") is None)
check("a trailing full stop doesn't change a figure", R.check_line("Grew it in 2024.", "Grew it in 2024, then") is None)
check("under the NDA rule any figure or rate word is refused", "NDA" in (R.check_line(
    "Briefed leaders weekly on trends.", "Briefed leaders weekly on trends.", nda=True) or ""))
check("an empty line is refused", R.check_line("  ", src) == "empty")

print("render keeps the base")
ids = {r["text"]: r["id"] for r in R.bank_rows(c, P, ("approved",))}
work = tempfile.mkdtemp(dir=T)
real_convert = documents.soffice_convert


def fake_convert(src, fmt, outdir):
    os.makedirs(outdir, exist_ok=True)
    p = os.path.join(outdir, os.path.splitext(os.path.basename(src))[0] + ".pdf")
    with open(p, "wb") as f:
        f.write(b"%PDF-1.4 stub")
    return p


documents.soffice_convert = fake_convert
plan_in = {"R1": ["Led cold room renovations with partner teams and wrote the playbook packers use.",
                  ACME_MIXED[0] + ACME_MIXED[1]],
           "R2": [GLOBEX_B[1], GLOBEX_B[0]]}
dpath, pdf, plan = R.render(BASE, st, "A new summary from the bank.", plan_in, work)
d2 = docx.Document(dpath)
s2 = R.parse(d2)
check("the same roles come back", [r["employer"] for r in s2["roles"]] == [r["employer"] for r in st["roles"]])
check("bullets as planned, in order", [d2.paragraphs[i].text for i in s2["roles"][1]["bullets"]] == plan_in["R2"])
check("every line outside the summary and bullets is unchanged", R.fixed_lines(dpath, st) == R.fixed_lines(BASE, st))
b0 = docx.Document(BASE).paragraphs[st["roles"][0]["bullets"][0]]
n0 = d2.paragraphs[s2["roles"][0]["bullets"][0]]
check("a bullet keeps its style and numbering", n0.style.name == b0.style.name
      and n0._p.pPr.numPr is not None and n0._p.pPr.numPr.numId.val == 1)
mixed_p = d2.paragraphs[s2["roles"][0]["bullets"][1]]
check("a bold lead-in run doesn't make a whole bullet bold", len(mixed_p.runs) == 1 and not mixed_p.runs[0].bold)
hdr = d2.paragraphs[s2["roles"][0]["header"]]
check("role headers keep their bold company run", [r.bold for r in hdr.runs][:1] == [True]
      and hdr.text == "ACME CORP, Springfield, ZZ\t2020 – Present")
check("the summary is set", d2.paragraphs[st["summary"]].text == "A new summary from the bank.")
_, _, plan2 = R.render(BASE, st, None, plan_in, work, drop=2)
check("drop takes the lowest-ranked bullets from the longest roles",
      plan2 == {"R1": plan_in["R1"][:1], "R2": plan_in["R2"][:1]}, plan2)

print("tailor (stubbed model)")
GOOD = "Led cold room renovations with partner teams and wrote the playbook packers use."
OUT = {"summary": SUMMARY.replace("across public and private teams, building",
                                  "building") + "",
       "summary_sources": [],
       "roles": [{"role": "R1", "bullets": [{"bank_id": ids[ACME_B[1]], "text": GOOD},
                                            {"bank_id": ids[GLOBEX_B[1]], "text": GLOBEX_B[1]},     # wrong employer
                                            {"bank_id": flag_id, "text": ACME_B[0]},                # not approved
                                            {"bank_id": ids[ACME_MIXED[0] + ACME_MIXED[1]],
                                             "text": ACME_MIXED[0] + ACME_MIXED[1]}]},
                 {"role": "R2", "bullets": [
                     {"bank_id": ids[GLOBEX_B[0]], "text": GLOBEX_B[0].replace("SQL", "SQL and Tableau")},
                     {"bank_id": ids[GLOBEX_B[1]], "text": GLOBEX_B[1].replace("12", "15")}]}],
       "notes": "led with renovations"}
SEEN = {}


def fake_tailor(system, user):
    SEEN["system"], SEEN["user"] = system, user
    return json.loads(json.dumps(OUT)), 0.05


R.TAILOR = fake_tailor
PAGES = []
REAL_PAGES = R.pages
R.pages = lambda pdf: PAGES.pop(0) if PAGES else 1
TARGET = "Company: Initech\nTitle: Program Lead\n\n" + "Lead renovation and logistics work. " * 10
before_tmp = {x for x in os.listdir(tempfile.gettempdir()) if x.startswith("resume_")}
PAGES[:] = [1, 2, 2, 1]
dest, reply = R.tailor(P, TARGET, "lead with renovations")
check("the prompt lists only approved lines, and not the NDA one", ACME_B[1] in SEEN["system"]
      and ACME_B[0] not in SEEN["system"] and "ACME CORP" in SEEN["system"], SEEN["system"][:600])
check("the posting goes in as wrapped outside content", "Initech" in SEEN["user"] and SEEN["user"] != TARGET)
check("a bullet from another employer is dropped",
      f"B{ids[GLOBEX_B[1]]} was dropped" in reply and f"B{flag_id} was dropped" in reply, reply)
check("a new term or figure falls back to the bank line",
      f"B{ids[GLOBEX_B[0]]} kept as written (a name or term" in reply
      and f"B{ids[GLOBEX_B[1]]} kept as written (a figure" in reply, reply)
check("the reworded line is listed before -> after", "Reworded:" in reply and GOOD in reply, reply)
check("the page-count retry dropped two", "Dropped 2 lowest-ranked bullets" in reply, reply)
check("the PDF is named <pattern>-<Company>-<date>",
      os.path.basename(dest).startswith("Test-Person-Resume-Initech-") and dest.endswith(".pdf")
      and os.path.dirname(dest) == os.environ["CHIP_RESUMES_OUT_DIR"], dest)
check("no working docx is left behind", not [f for f in os.listdir(os.environ["CHIP_RESUMES_OUT_DIR"])
                                             if f.endswith(".docx")]
      and {x for x in os.listdir(tempfile.gettempdir()) if x.startswith("resume_")} == before_tmp)
row = R.connect().execute("SELECT * FROM tailored ORDER BY id DESC").fetchone()
check("recorded as R<n> with lines, fallbacks and the PDF", row and row["pdf"] == dest
      and len(json.loads(row["fallbacks"])) == 4 and row["cost"] == 0.05, row and dict(row))
dest2, _ = R.tailor(P, TARGET)
check("a second one the same day gets its own name", dest2 != dest and dest2.endswith("-2.pdf"), dest2)

OUT_SKIP = dict(OUT, roles=[OUT["roles"][0]])
R.TAILOR = lambda s, u: (json.loads(json.dumps(OUT_SKIP)), 0.0)
_, reply = R.tailor(P, TARGET)
check("a role the model skipped keeps its approved base bullets", "Not done" not in reply)
PAGES[:] = [1] + [2] * 9
r = R.run("resume", {"action": "tailor", "text": TARGET}, ADMIN)
check("past the page even after the retries: nothing made", r.startswith("Not done: it ran past 1 page"), r)
R.TAILOR = fake_tailor
OUT["summary"] = "Chief of staff to the CEO of Hooli with 15 years of board work."
_, reply = R.tailor(P, TARGET)
check("an invented summary falls back to the base summary", "summary kept as written" in reply, reply)
OUT["summary"] = SUMMARY

print("NDA lines and lines he set aside never slip in")
c.execute("UPDATE bank SET status='approved' WHERE id=?", (flag_id,))       # he ticked the NDA-flagged line
c.commit()
OUT_NDA = json.loads(json.dumps(OUT))
OUT_NDA["roles"][0]["bullets"] = [{"bank_id": flag_id, "text": ACME_B[0]}]            # figures kept: refused
R.TAILOR = lambda s, u: (SEEN.update(system=s) or json.loads(json.dumps(OUT_NDA)), 0.0)
_, reply = R.tailor(P, TARGET)
check("the prompt says an NDA line is usable only without its figures",
      "usable only with every figure removed" in SEEN["system"], SEEN["system"][:800])
row = R.connect().execute("SELECT lines, fallbacks FROM tailored ORDER BY id DESC").fetchone()
check("an NDA line whose reword keeps a figure is left out, not put in as written",
      f"B{flag_id} left out (a figure under your NDA rule" in reply and ACME_B[0] not in row["lines"], reply)
plan_seen = {}
_real_render = R.render
R.render = lambda *a, **k: (lambda res: (plan_seen.update(res[2]), res)[1])(_real_render(*a, **k))
_, reply = R.tailor(P, TARGET)
check("...and the role's fallback skips it too (approved but NDA)", ACME_B[0] not in json.dumps(plan_seen)
      and plan_seen.get("R1"), plan_seen)
OUT_NDA["roles"][0]["bullets"] = [{"bank_id": flag_id,
                                   "text": "Built a routing program for delivery teams, cutting order backlog."}]
plan_seen.clear()
_, reply = R.tailor(P, TARGET)
check("an NDA line reworded without its figures is used", plan_seen.get("R1") ==
      ["Built a routing program for delivery teams, cutting order backlog."], (plan_seen, reply))
R.render = _real_render
c.execute("UPDATE bank SET status='proposed' WHERE id=?", (flag_id,))
glob_ids = [ids[GLOBEX_B[0]], ids[GLOBEX_B[1]], R.connect().execute(
    "SELECT id FROM bank WHERE text='Wrote the supplier intake checklist.'").fetchone()]
c.execute("UPDATE bank SET status='retired' WHERE employer='GLOBEX LLC' AND person=?", (P,))
c.commit()
R.TAILOR = lambda s, u: (json.loads(json.dumps(OUT_SKIP)), 0.0)
r = R.run("resume", {"action": "tailor", "text": TARGET}, ADMIN)
check("a role with no approved line refuses, naming it, instead of using lines he set aside",
      r.startswith("Not done: no approved line I can use for GLOBEX LLC"), r)
c.execute("UPDATE bank SET status='approved' WHERE employer='GLOBEX LLC' AND person=? AND source='base'", (P,))
c.commit()
R.TAILOR = fake_tailor

print("summary, file name, the real call's guards")
c.execute("UPDATE bank SET status='approved' WHERE id=?", (flag_id,))
c.commit()
OUT_SUM = json.loads(json.dumps(OUT))
OUT_SUM["summary"] = SUMMARY.replace("building ordering", "cutting order backlog by 40% and building ordering")
OUT_SUM["summary_sources"] = [flag_id]
R.TAILOR = lambda s, u: (json.loads(json.dumps(OUT_SUM)), 0.0)
_, reply = R.tailor(P, TARGET)
check("an NDA line can't carry its figure into the summary", "summary kept as written (a figure" in reply, reply)
c.execute("UPDATE bank SET status='proposed' WHERE id=?", (flag_id,))
c.commit()
NO_CO = "Lead renovation and logistics work for a growing team. " * 6
R.TAILOR = fake_tailor
d1, _ = R.tailor(P, NO_CO, company="Vandelay Industries")
check("the tool's company names the PDF", "-Vandelay-Industries-" in os.path.basename(d1), d1)
OUT["company"] = "Kramerica"
d2, _ = R.tailor(P, NO_CO)
check("else the model's reading of the posting names it", "-Kramerica-" in os.path.basename(d2), d2)
OUT["company"] = "../../etc"
d3, _ = R.tailor(P, NO_CO)
check("a company name can't steer the path", os.path.dirname(d3) == os.environ["CHIP_RESUMES_OUT_DIR"]
      and "-etc-" in os.path.basename(d3), d3)
OUT.pop("company")
from skills import llm  # noqa: E402
_raw = llm.claude_raw_sync
for stop, body, want in (("max_tokens", "{", "cut off"), ("end_turn", "{not json", "wasn't readable"),
                         ("refusal", "", "declined")):
    llm.claude_raw_sync = lambda *a, _s=stop, _b=body, **k: SimpleNamespace(
        stop_reason=_s, usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        content=[SimpleNamespace(type="text", text=_b)])
    try:
        R._tailor_call("s", "u")
        check(f"a {stop} reply is a clean refusal", False)
    except R.ResumeError as e:
        check(f"a {stop} reply is a clean refusal", want in str(e), str(e))
llm.claude_raw_sync = _raw

print("what tailoring will read")
from skills import gateway  # noqa: E402
FETCHED = []
gateway.fetch = lambda url, *a, **k: (FETCHED.append(url) or ("Apply now", {}))
from skills.job_search import robots as RB  # noqa: E402
ROBOTS = {"https://careers.example.invalid/robots.txt": (404, ""),
          "https://jobs.example.invalid/robots.txt": (200, "User-agent: *\nAllow: /\n\nUser-agent: ClaudeBot\n"
                                                           "Disallow: /\n")}
RB.FETCH = lambda url: ROBOTS.get(url, (0, ""))
r = R.run("resume", {"action": "tailor", "text": "https://www.linkedin.com/jobs/view/123"}, ADMIN)
check("a no_fetch site is refused without a fetch", "linkedin.com's terms don't allow automated reads" in r
      and not FETCHED, r)
r = R.run("resume", {"action": "tailor", "text": "https://jobs.example.invalid/role/7"}, ADMIN)
check("a page its robots.txt bars AI agents from is refused without a fetch", "robots.txt" in r and not FETCHED, r)
r = R.run("resume", {"action": "tailor", "text": "https://careers.example.invalid/job/9"}, ADMIN)
check("a page with almost no text is refused", "almost no text" in r and FETCHED, r)
from skills.job_search import store as JS  # noqa: E402
jc = JS.connect()
jc.execute("INSERT INTO postings (key, ats, board, ext_id, url, title, company, first_seen, last_seen) VALUES "
           "('greenhouse:x:1','greenhouse','x','1','https://x/1','Lead','Initech',?,?)", (JS.now_iso(), JS.now_iso()))
jc.commit()
pid = jc.execute("SELECT id FROM postings WHERE key='greenhouse:x:1'").fetchone()[0]
jc.close()
r = R.run("resume", {"action": "tailor", "posting_id": pid}, ADMIN)
check("a role with no description on file is refused", f"role #{pid} has no description" in r, r)

print("end to end (real LibreOffice)")
documents.soffice_convert = real_convert
R.pages = REAL_PAGES
if shutil.which("soffice"):
    try:
        dest3, reply3 = R.tailor(P, TARGET.replace("Initech", "Vandelay Industries"))
        check("a real PDF of one page", os.path.exists(dest3) and R.pages(dest3) == 1 and "Vandelay-Industries" in dest3,
              reply3)
        txt = __import__("subprocess").run(["pdftotext", dest3, "-"], capture_output=True, text=True).stdout
        check("its text has the reworded line and the fixed lines", "playbook packers use" in txt
              and "STATE UNIVERSITY" in txt and "Skills: SQL" in txt, txt[:400])
    except Exception as e:
        check("end-to-end tailor ran", False, repr(e))
else:
    print("  SKIP  LibreOffice not installed")

print("gates and the tool")
R.WRITES_OK = lambda act="": False
check("bank changes refuse outside their own turn", R.run("resume", {"action": "bank_add", "role": "ACME CORP",
                                                                     "text": "x"}, ADMIN) == R.REFUSED)
check("reading the bank still works", "B" in R.run("resume", {"action": "bank"}, ADMIN))
R.WRITES_OK = R._writes_ok
from skills import provenance, send_gate  # noqa: E402
_mea, _cur = provenance.memory_edit_allowed, send_gate.current
provenance.memory_edit_allowed = lambda allow_form=False: False        # a turn that read outside content
send_gate.current = lambda: SimpleNamespace(internal=False, origin="signal")
check("after outside content: tailoring is allowed (code holds it to the bank)", R._writes_ok("tailor"))
check("after outside content: bank changes are not", not R._writes_ok("bank_add") and not R._writes_ok("bank_fill")
      and not R._writes_ok("use_base"))
send_gate.current = lambda: SimpleNamespace(internal=True, origin="signal")
check("a scheduled or internal turn can't tailor", not R._writes_ok("tailor"))
provenance.memory_edit_allowed, send_gate.current = _mea, _cur
R.WRITES_OK = lambda act="": True
check("an unknown sender is refused", R.run("resume", {"action": "bank"}, "+10000000000").startswith("Resumes are"))
check("tailor wants a real posting", "give me the job" in R.run("resume", {"action": "tailor", "text": "a job"}, ADMIN))
r = R.run("resume", {"action": "bank_add", "role": "Globex LLC", "text": "Wrote the supplier intake checklist."}, ADMIN)
check("bank_add maps a name to a base role", "under GLOBEX LLC" in r, r)
check("bank_add refuses a role not on the base", R.run("resume", {"action": "bank_add", "role": "Initech",
                                                                  "text": "Ran the help desk."}, ADMIN)
      .startswith("Not added: 'Initech' isn't a role on your base resume"))
check("bank_add takes their words, approved", r.startswith("Added as B") and R.connect().execute(
    "SELECT status FROM bank WHERE text='Wrote the supplier intake checklist.'").fetchone()[0] == "approved", r)
LINKS = []
R.ADD_LINK = LINKS.append
r = R.run("resume", {"action": "bank_form"}, ADMIN)
check("bank_form makes a form and code adds the link", r.startswith("Bank form F") and LINKS
      and "/f/" in LINKS[0], (r, LINKS))

print("use_base")
media = os.environ["CHIP_MEDIA_DIR"]
os.makedirs(media, exist_ok=True)
make_resume(os.path.join(media, "20261227_New-Resume.docx"))
open(os.path.join(media, "20261227_New-Resume.pdf"), "wb").write(b"%PDF-1.4")
os.symlink("/etc/hostname", os.path.join(media, "linked.docx"))
documents.soffice_convert = fake_convert
R.pages = lambda pdf: 1
r = R.run("resume", {"action": "use_base", "file": "20261227_New-Resume.docx"}, ADMIN)
check("use_base copies the Word file and sends the unchanged PDF", isinstance(r, tuple) and r[0] == "FILE"
      and "2 roles, 5 bullets" in r[2], r)
check("the old base is kept beside it", any(f.startswith("base_before_") for f in os.listdir(R.base_dir(P))))
check("the upload stays where it was", os.path.exists(os.path.join(media, "20261227_New-Resume.docx")))
check("a PDF can't be a base", "no Word file" in R.run("resume", {"action": "use_base", "file": "New-Resume.pdf"},
                                                        ADMIN))
check("a symlink can't be a base", "isn't in the uploads" in R.run("resume", {"action": "use_base",
                                                                              "file": "linked.docx"}, ADMIN))
documents.soffice_convert = real_convert

print("chip_tool sends the PDF")
SENT = []


async def fake_send(session, path, caption, recipient):
    SENT.append((path, caption, recipient))
    return SEND_RESULT[0]


SEND_RESULT = [True]
R.SEND_FILE = fake_send
R.run = (lambda real: (lambda name, a, sender: ("FILE", dest, "Tailored resume: x.") if a.get("action") == "tailor"
                       else real(name, a, sender)))(R.run)
out = asyncio.run(R.chip_tool("resume", {"action": "tailor"}, sender=ADMIN, tier="admin", session=None))
check("the PDF goes as a file to the sender", SENT and SENT[0][0] == dest and SENT[0][2] == ADMIN
      and "went as a file" in out, (SENT, out))
SEND_RESULT[0] = None
out = asyncio.run(R.chip_tool("resume", {"action": "tailor"}, sender=ADMIN, tier="admin", session=None))
check("a send with no answer says so and where it's saved", "did not go through (no answer)" in out
      and "resumes/" in out, out)

print("loader and household values")
from skills import skill_loader, tool_calling  # noqa: E402
skill_loader.load(set(t["name"] for t in tool_calling.TOOL_DEFS))
check("the loader finds resume, admin tier only", "resume" in skill_loader.HANDLERS
      and "resume" not in skill_loader.ANY_USER, skill_loader.ERRORS)
import re as _re  # noqa: E402
names = [u.get("name", "") for u in chip_config.USERS_FULL.values() if u.get("name")]
src_all = open(os.path.join(ROOT, "skills", "resumes.py")).read()
hits = [n for n in names if _re.search(rf"\b{_re.escape(n)}\b", src_all)]
check("no household member's name in the resume code", not hits, hits)

shutil.rmtree(T, ignore_errors=True)
if FAILS:
    print(f"\n{len(FAILS)} FAILED:")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("\nall passed")
