"""The job search (skills/job_search/, 27 Dec 2026): per-person profiles and searches, the profile form,
privacy between people, and (pipeline section) gather -> normalize -> filter -> score -> digest.

Standalone, no pytest, no network: temp DBs, invented people's data, stubbed HTTP and model. People come
from chip_config. Exits non-zero on failure.
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="jobsearch_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_FORMS_DB": "forms.db", "CHIP_JOB_SEARCH_DB": "jobs.db",
             "CHIP_JOB_SEARCH_CONFIG": "job_search.yaml", "CHIP_SKILLS_DISABLED": "skills_off.json"}.items():
    os.environ[k] = os.path.join(T, v)

import chip_config  # noqa: E402
from skills import forms  # noqa: E402
from skills.job_search import store as S  # noqa: E402
from skills.job_search import tools as JT  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


ADMIN = chip_config.ADMIN_PHONE
admins = [p for p, u in chip_config.USERS_FULL.items() if u.get("tier") == "admin" and p != ADMIN]
OTHER = admins[0] if admins else None
A = S.person_of(ADMIN)
B = S.person_of(OTHER) if OTHER else ""
LINKS = []
JT.ADD_LINK = LINKS.append
JT.WRITES_OK = lambda: True


def run(a, who=ADMIN):
    return JT.run("job_search", a, who)


print("values")
check("money parses 112k, $120,000, 1.2m", (S.parse_money("112k"), S.parse_money("$120,000"),
                                            S.parse_money("1.2m")) == (112000, 120000, 1200000))
for bad in ("lots", "12 apples"):
    try:
        S.parse_money(bad)
        check(f"money refuses {bad!r}", False)
    except S.JobError:
        check(f"money refuses {bad!r}", True)
check("states are two letters, upper", S.coerce("excluded_states", "zz, Qq") == ["ZZ", "QQ"])
check("a multi value must be an option", "not one of" in run({"action": "profile_change", "changes": [
    {"field": "levels", "value": "Wizard"}]}))

print("profile")
check("no profile yet shows defaults", run({"action": "profile"}).startswith("No job profile yet"))
r = run({"action": "profile_change", "words": "floor 112k remote, add Springfield",
         "changes": [{"field": "floor_remote", "value": "112k"},
                     {"field": "zone", "op": "add", "value": "Springfield, Shelbyville"}]})
check("a change in words saves a version", "version 1" in r and "$112,000" in r and "Springfield" in r, r)
r = run({"action": "profile_change", "changes": [{"field": "zone", "op": "remove", "value": "Shelbyville"}]})
check("remove from a list", "version 2" in r and "Shelbyville" not in r.split("zone = ")[1], r)
r = run({"action": "profile_change", "changes": [{"field": "zone", "op": "remove", "value": "Ogdenville"}]})
check("removing what isn't there is refused", r.startswith("Not changed") and "Ogdenville" in r, r)
r = run({"action": "profile_change", "changes": [{"field": "salary", "value": "1"}]})
check("an unknown field is refused", r.startswith("Not changed") and "salary" in r)
c = S.connect()
vers = c.execute("SELECT version, words, source FROM profiles WHERE person=? ORDER BY version", (A,)).fetchall()
check("every change is kept, with words and source", [v["version"] for v in vers] == [1, 2]
      and vers[0]["words"] == "floor 112k remote, add Springfield" and vers[0]["source"] == "words")
c.close()

print("the profile form")
LINKS.clear()
r = run({"action": "profile_form"})
check("profile_form makes a form and code adds the link", r.startswith("Profile form F") and len(LINKS) == 1
      and "/f/" in LINKS[0], (r, LINKS))
tok = LINKS[0].split("/f/")[1].split(" ")[0]
row = forms.by_token(tok)
spec = json.loads(row["spec"])
pre = {q["key"]: q for q in spec["questions"]}
check("the form is prefilled from the current profile", pre["floor_remote"]["prefill"] == "112000"
      and pre["zone"]["prefill"] == "Springfield" and pre["remote_ok"]["prefill"] == "Yes"
      and pre["employment"]["prefill_many"] == ["Full-time"], pre["zone"])
check("its purpose is job_profile", row["purpose"] == "job_profile")
QUEUED = []
forms.set_on_submit(QUEUED.append)
post = {"looking_for": "run a program", "remote_ok": "Yes", "hybrid_ok": "No", "onsite_ok": "No",
        "zone": "Springfield, Capital City", "excluded_states": "ZZ", "floor_remote": "104000",
        "floor_hybrid": "120000", "preferred_base": "120000", "levels": ["Senior", "Staff / Lead"],
        "title_terms": "program lead, chain", "max_age_days": "21", "employment": ["Full-time"]}
st, row2, errs = forms.submit(tok, post)
check("the form submits", st == "ok", errs)
c = S.connect()
data, ver = S.profile(c, A)
c.close()
check("its answers become a new profile version by code", ver == 3 and data["floor_remote"] == 104000
      and data["zone"] == ["Springfield", "Capital City"] and data["hybrid_ok"] is False
      and data["levels"] == ["Senior", "Staff / Lead"] and data["max_age_days"] == 21, data)
check("the turn says it was saved", QUEUED and "job profile saved as version 3" in QUEUED[-1]["text"],
      QUEUED[-1]["text"][:300] if QUEUED else "")

print("a first form takes Chip's draft")
if OTHER:
    LINKS.clear()
    r = run({"action": "profile_form", "draft": [{"field": "floor_remote", "value": "72k"},
                                                 {"field": "levels", "value": "Wizard"}]}, OTHER)
    tok2 = LINKS[0].split("/f/")[1].split(" ")[0]
    pre2 = {q["key"]: q for q in json.loads(forms.by_token(tok2)["spec"])["questions"]}
    check("the draft prefills (a bad draft value is skipped and said)", pre2["floor_remote"]["prefill"] == "72000"
          and "Draft values skipped" in r, r)

print("searches")
r = run({"action": "search_add", "name": "Program chain", "terms": "program, chain", "cadence": "weekly",
         "overrides": [{"field": "floor_remote", "value": "128k"}], "words": "save a search"})
check("a search saves with its overrides", r.startswith("Search saved") and "S1 Program chain" in r
      and "$128,000" in r, r)
check("a duplicate name is refused", run({"action": "search_add", "name": "program chain", "terms": "x"}
                                         ).startswith("Not changed"))
r = run({"action": "search_change", "search": "program", "add_terms": "planning", "cadence": "daily"})
check("change by part of its name", "planning" in r and "(daily)" in r, r)
r = run({"action": "search_pause", "search": "S1"})
check("pause", ", off)" in r, r)
c = S.connect()
check("searches() for runs skips paused ones", S.searches(c, A, include_off=False) == [])
srow = S.find_search(c, A, "S1")
eff = S.effective(c, A, srow)
check("a search's overrides beat the profile", eff["floor_remote"] == 128000 and eff["floor_hybrid"] == 120000)
check("every search change is kept", c.execute("SELECT count(*) FROM search_edits WHERE search_id=1"
                                                ).fetchone()[0] == 3)
c.close()
r = run({"action": "search_remove", "search": "S1"})
check("remove keeps it on record", r.startswith("Search removed"))
check("removed searches don't list", run({"action": "searches"}) == "No saved searches yet.")

print("privacy between people")
if OTHER:
    r = run({"action": "profile"}, OTHER)
    check("the other person doesn't see this profile", "Springfield" not in r and "No job profile yet" in r, r)
    run({"action": "search_add", "name": "Mine", "terms": "teaching"}, OTHER)
    r = run({"action": "search_change", "search": "Mine", "terms": "x"}, ADMIN)
    check("nobody changes another's search", r.startswith("Not changed") and "no search" in r, r)
    check("their searches list only their own", "Mine" not in run({"action": "searches"}, ADMIN))
else:
    print("  (skipped: only one admin in this config)")

print("gates")
JT.WRITES_OK = lambda: False
check("writes refuse outside their own turn", run({"action": "profile_change", "changes": [
    {"field": "floor_remote", "value": "1"}]}) == JT.REFUSED)
check("reads still work", run({"action": "profile"}).startswith("Job profile (version 3)"))
JT.WRITES_OK = lambda: True
nonmember = next((p for p, u in chip_config.USERS_FULL.items() if u.get("tier") != "admin"), None)
from skills import skill_loader, tool_calling  # noqa: E402
skill_loader.load(set(t["name"] for t in tool_calling.TOOL_DEFS))
check("the loader finds job_search, admin tier only", "job_search" in skill_loader.HANDLERS
      and "job_search" not in skill_loader.ANY_USER, skill_loader.ERRORS)
check("an unknown sender is refused", run({"action": "profile"}, "+10000000000").startswith("The job search is"))

print("read side on an empty pool")
check("find before any run says so", run({"action": "find", "text": "chain"}).startswith("No roles gathered"))
check("funnel before any run", run({"action": "funnel"}) == "No run yet.")

print("pipeline: gather -> filter -> score -> digest (stubbed boards and model)")
import html as _html  # noqa: E402
from datetime import date as _date, timedelta as _td  # noqa: E402
from skills.job_search import net as NET, run as RUN, score as SC, sources as SR, filters as FL  # noqa: E402

NET.MIN_GAP = 0
NET.SLEEP = lambda s: None
TODAY = _date.today()
recent = (TODAY - _td(days=3)).isoformat()
old = (TODAY - _td(days=60)).isoformat()


def aj(i, title, loc, wp, pay=None, published=recent, desc="We need someone to run the program."):
    comp = {"summaryComponents": [{"compensationType": "Salary", "interval": "1 YEAR", "currencyCode": "USD",
                                   "minValue": pay[0], "maxValue": pay[1]}]} if pay else {}
    return {"id": f"a{i}", "title": title, "location": loc, "workplaceType": wp, "employmentType": "FullTime",
            "isListed": True, "jobUrl": f"https://jobs.example/acme/a{i}", "publishedAt": published + "T10:00:00Z",
            "address": {"postalAddress": {}}, "secondaryLocations": [], "compensation": comp,
            "descriptionPlain": desc}


ASHBY = {"jobs": [
    aj(1, "Fleet Planning Program Lead", "Remote - United States", "Remote", (136000, 168000)),
    aj(2, "Software Engineer, Platform", "Remote - United States", "Remote", (160000, 200000)),
    aj(3, "Fleet Planning Lead", "Capital City, NJ", "Hybrid", (144000, 176000)),
    aj(4, "Lean Operations Manager", "Springfield, IL", "Hybrid", None,
       desc="Pay range: $128,000 - $152,000 per year. Hybrid three days."),
    aj(5, "Yard and Dock Program Manager", "Remote - United States", "Remote", (72000, 88000)),
    aj(6, "Fleet Planning Director", "Remote - United States", "Remote", (160000, 208000), published=old),
    aj(7, "Fleet Planning Specialist", "Remote - Washington", "Remote", (120000, 144000)),
    aj(8, "Operations Lead", "Remote - US", "Remote", None,
       desc="You will build our lean operations review process end to end."),
    aj(9, "Fleet Planning Intern", "Remote - US", "Remote", None),
    {**aj(10, "Fleet Planning Analyst (London)", "London, United Kingdom", "Hybrid", None)},
]}
GH_LIST = {"jobs": [
    {"id": 11, "title": "Yard & Dock Dispatch Lead", "location": {"name": "Remote, US"},
     "first_published": recent + "T09:00:00-05:00", "updated_at": recent, "absolute_url": "https://gh.example/11",
     "company_name": "Globex", "metadata": [{"name": "Location Type", "value": "Remote"}]},
    {"id": 12, "title": "Account Executive", "location": {"name": "Remote, US"}, "first_published": recent,
     "absolute_url": "https://gh.example/12", "company_name": "Globex", "metadata": []}]}
GH_DETAIL = {"content": _html.escape("<p>Lead yard and dock dispatch.</p><p>The base range is "
                                     "$120,000 - $152,000.</p>"), "pay_input_ranges": [], "offices": []}
WD_LIST = {"total": 1, "jobPostings": [{"title": "Cold Chain and Planning Advisor",
                                        "externalPath": "/job/Springfield/Cold-Chain_R1", "timeType": "Full time",
                                        "locationsText": "Springfield, IL", "postedOn": "Posted 2 Days Ago"}]}
WD_DETAIL = {"jobPostingInfo": {"jobDescription": "<p>Plan routes in use. Salary $112,000 to $140,000.</p>",
                                "location": "Springfield, IL", "additionalLocations": [], "timeType": "Full time"}}
NEWCO = {"jobs": [aj(20, "Head of Lean Operations", "Remote - United States", "Remote", (152000, 192000))]}
CALLS = []


def fake_http(method, url, params, body, headers):
    CALLS.append((method, url))
    if "api.ashbyhq.com/posting-api/job-board/acme" in url:
        return 200, json.dumps(ASHBY).encode()
    if "api.ashbyhq.com/posting-api/job-board/newco" in url:
        return 200, json.dumps(NEWCO).encode()
    if "boards-api.greenhouse.io/v1/boards/globex/jobs/11" in url:
        return 200, json.dumps(GH_DETAIL).encode()
    if url.endswith("boards-api.greenhouse.io/v1/boards/globex/jobs"):
        return 200, json.dumps(GH_LIST).encode()
    if "initech.wd1.myworkdayjobs.com" in url and url.endswith("/jobs"):
        return 200, json.dumps(WD_LIST).encode()
    if "initech.wd1.myworkdayjobs.com" in url:
        return 200, json.dumps(WD_DETAIL).encode()
    if "api.lever.co" in url:
        return 404, b"{}"
    return 404, b"not here"


NET.HTTP = fake_http
RUN.SEARCH = lambda q, n=10: ([{"href": "https://jobs.ashbyhq.com/newco/abc", "title": "x"}]
                              if "ashbyhq" in q else [])
SCORED = []


def fake_call(system, user):
    SCORED.append((system, user))
    t = user.split("Title: ", 1)[1].split("\n", 1)[0]
    s = {"Fleet Planning Program Lead": 88, "Lean Operations Manager": 76, "Head of Lean Operations": 91,
         "Yard & Dock Dispatch Lead": 62, "Cold Chain and Planning Advisor": 72}.get(t, 40)
    return ({"score": s, "fit": f"fit for {t}", "governs_or_writes": "governs systems in use", "owns_program": True,
             "reports_to": "risk", "uses_strengths": ["dispatch"], "red_flags": [], "level_guess": "staff",
             "unknowns": ["team size"], "gap": "no formal freight audit title"}, 0.03)


SC.CALL = fake_call
CFG = json.loads(json.dumps(RUN.DEFAULT_CFG))
CFG["boards"] = [{"ats": "ashby", "slug": "acme", "company": "Acme"},
                 {"ats": "greenhouse", "slug": "globex", "company": "Globex"},
                 {"ats": "lever", "slug": "gone", "company": "Gone Co"},
                 {"ats": "workday", "slug": "initech", "company": "Initech", "host": "initech.wd1.myworkdayjobs.com",
                  "site": "Careers"}]
CFG["caps"]["discovery_queries"] = 4
PATH = os.path.join(T, "pipeline.db")
pc = S.connect(PATH)
S.save_profile(pc, A, {**S.DEFAULTS, "title_terms": ["fleet planning", "lean operations", "yard and dock",
                                                     "cold chain"],
                       "zone": ["Springfield"], "excluded_states": ["WA", "NJ"], "floor_remote": 104000,
                       "floor_hybrid": 120000, "preferred_base": 120000, "current_tc": 200000, "tc_cut_ok_pct": 10,
                       "exclude_terms": ["analyst"], "looking_for": "run an fleet planning program"}, source="test")
if B:
    S.save_profile(pc, B, {**S.DEFAULTS, "title_terms": ["yard and dock"], "remote_ok": True,
                           "hybrid_ok": False, "floor_remote": 80000}, source="test")
pc.close()
LOG = []
counts = RUN.run(path=PATH, cfg=CFG, log=LOG.append)
check("discovery added the new board after its API answered", counts.get("boards_discovered") == 1, (counts, LOG))
check("a board that fails is recorded and the run goes on", counts["boards_failed"] == 1
      and any("gone failed" in l for l in LOG), LOG)
pc = S.connect(PATH)
drops = {r["title"]: r["reason"] for r in pc.execute(
    "SELECT p.title, d.reason FROM drops d JOIN postings p ON p.id=d.posting_id WHERE d.person=?", (A,))}
matches = {r["title"]: r["score"] for r in pc.execute(
    "SELECT p.title, m.score FROM matches m JOIN postings p ON p.id=m.posting_id WHERE m.person=?", (A,))}
check("not about the role words: dropped", drops.get("Software Engineer, Platform") == "not about your role words"
      and drops.get("Account Executive") == "not about your role words", drops)
check("hybrid in an excluded state: dropped", drops.get("Fleet Planning Lead") == "hybrid in NJ", drops)
check("pay top under the floor: dropped", "under your $104k floor" in drops.get("Yard and Dock Program Manager", ""))
check("older than the profile's days: dropped", drops.get("Fleet Planning Director", "").startswith("older than 30"))
check("remote only in an excluded state: dropped", drops.get("Fleet Planning Specialist") == "remote only in WA",
      drops.get("Fleet Planning Specialist"))
check("junior titles: dropped", drops.get("Fleet Planning Intern", "").startswith("too junior"))
check("outside the US: dropped", drops.get("Fleet Planning Analyst (London)") in ("outside the US",
                                                                               "title has 'analyst'"), drops)
check("a description phrase counts when the title misses", "Operations Lead" in matches, matches)
check("hybrid in the zone passes, pay read from the description",
      "Lean Operations Manager" in matches and pc.execute(
          "SELECT pay_min, pay_max FROM postings WHERE title='Lean Operations Manager'").fetchone()[:] == (128000, 152000))
check("Greenhouse: detail read only for a title hit, pay from double-escaped text",
      "Yard & Dock Dispatch Lead" in matches and pc.execute(
          "SELECT pay_max FROM postings WHERE title='Yard & Dock Dispatch Lead'").fetchone()[0] == 152000
      and not any("/jobs/12" in u for _, u in CALLS), [u for _, u in CALLS if "greenhouse" in u])
check("Workday: searched with role words, detail read, location kept", "Cold Chain and Planning Advisor" in matches
      and any(m == "POST" for m, _ in CALLS), matches)
check("the discovered board's role is in", "Head of Lean Operations" in matches)
check("unknown pay passes (marked)", pc.execute("SELECT comp FROM matches m JOIN postings p ON p.id=m.posting_id "
                                                "WHERE p.title='Operations Lead' AND m.person=?",
                                                (A,)).fetchone()[0] == "pay not posted")
note = pc.execute("SELECT comp FROM matches m JOIN postings p ON p.id=m.posting_id WHERE "
                  "p.title='Fleet Planning Program Lead' AND m.person=?", (A,)).fetchone()[0]
check("the comp note compares with preferred base and current total comp",
      "meets your preferred base" in note and "% under your current total comp" in note, note)
check("the posting reaches the model wrapped as untrusted", all("<external_content" in u for _, u in SCORED))
check("standing rules and profile go in the system prompt", "run an fleet planning program" in SCORED[0][0])
if B:
    bm = {r["title"] for r in pc.execute("SELECT p.title FROM matches m JOIN postings p ON p.id=m.posting_id "
                                         "WHERE m.person=?", (B,))}
    check("the other person's profile gives other matches from the same pool",
          "Yard & Dock Dispatch Lead" in bm and "Lean Operations Manager" not in bm, bm)
dg = pc.execute("SELECT * FROM digests WHERE person=?", (A,)).fetchone()
check("a digest waits for the beat, with top matches, near misses and a verdict form", dg is not None
      and "Head of Lean Operations" in dg["text"] and "Near misses:" in dg["text"] and "/f/" in dg["text"],
      dg["text"] if dg else None)
check("the digest fits a Signal message", dg is not None and len(dg["text"]) <= 2700)
pc.close()
due = RUN.deliver_due(PATH)
check("deliver_due hands each digest to its own person's phone", any(p == ADMIN for p, _, _ in due), due)
check("claimed before the send: a second look finds nothing", RUN.deliver_due(PATH) == [])
for phone, text, did in due:
    RUN.mark_sent(did, True, PATH)
pc = S.connect(PATH)
check("sent matches are marked sent", pc.execute("SELECT count(*) FROM matches WHERE person=? AND state='sent'",
                                                 (A,)).fetchone()[0] >= 3)
pc.close()
SCORED.clear()
LOG.clear()
counts2 = RUN.run(path=PATH, cfg=CFG, log=LOG.append)
check("a second run scores nothing already matched and sends no new digest", counts2["scored"] == 0
      and not RUN.deliver_due(PATH), (counts2, LOG[-3:]))
# verdicts via the form
link = [l for l in dg["text"].split("\n") if "/f/" in l][0]
vtok = link.split("/f/")[1].split()[0]
pc = S.connect(PATH)
hid = pc.execute("SELECT p.id FROM postings p WHERE title='Head of Lean Operations'").fetchone()[0]
pc.close()
os.environ["CHIP_JOB_SEARCH_DB"] = PATH
st, _, errs = forms.submit(vtok, {f"v_{hid}": "Apply", f"w_{hid}": "exactly my lane"})
pc = S.connect(PATH)
v = pc.execute("SELECT verdict, why, state FROM matches WHERE person=? AND posting_id=?", (A, hid)).fetchone()
check("the verdict form saves verdicts by code", st == "ok" and tuple(v) == ("apply", "exactly my lane", "decided"),
      (st, errs, tuple(v) if v else None))
vs = SC.recent_verdicts(pc, A)
check("the next scoring prompt carries their verdicts", "exactly my lane" in SC.system_prompt(S.DEFAULTS, vs))
if B:
    check("one person's verdicts never reach another's prompt", not SC.recent_verdicts(pc, B))
pc.close()

print("parsers")
check("pay ranges: k, hourly, junk", SR.pay_from_text("$120K - $152K") == (120000, 152000)
      and SR.pay_from_text("$60 - $80 per hour") == (124800, 166400)
      and SR.pay_from_text("a $5,000 bonus and $10 - $20 gift") is None)
check("place: city and state from text", SR.place("Little Rock, Arkansas, United States") == ("Little Rock", "AR")
      and SR.place("Remote - Oregon")[1] == "OR")
check("loc_kind: countries a career page lists are outside the US; a US state wins for a twin city name",
      SR.loc_kind("Cyberjaya, Selangor, Malaysia") == "onsite_other" and SR.loc_kind("Pune, India") == "onsite_other"
      and SR.loc_kind("Paris, France") == "onsite_other" and SR.loc_kind("Dublin, Ireland") == "onsite_other"
      and SR.loc_kind("Bengaluru, Karnataka, IN") == "onsite_other"
      and SR.loc_kind("Paris, TX") == "" and SR.loc_kind("Melbourne, FL") == "" and SR.loc_kind("Athens, GA") == ""
      and SR.loc_kind("Albuquerque, New Mexico") == "" and SR.loc_kind("Mexico City, Mexico") == "onsite_other")
check("place: a street address and ZIP are skipped (career pages give full addresses)",
      SR.place("12 Elm Way (B2), Ogdenville, OR, 97000, US") == ("Ogdenville", "OR")
      and SR.place("1 Main St, Springfield, IL 62701") == ("Springfield", "IL")
      and SR.place("Springfield, Illinois 62701, USA") == ("Springfield", "IL"))
check("location kinds", SR.loc_kind("Remote, US") == "remote_us" and SR.loc_kind("x", "Hybrid") == "hybrid"
      and SR.loc_kind("London, UK") == "onsite_other" and SR.loc_kind("Remote - Canada") == "remote_other")
check("board URLs -> slugs", SR.board_url_slug("https://job-boards.greenhouse.io/globex/jobs/1") ==
      ("greenhouse", "globex") and SR.board_url_slug("https://jobs.lever.co/hooli/abc") == ("lever", "hooli")
      and SR.board_url_slug("https://example.com/jobs") is None)
check("workday 'posted' text", SR.workday_posted("Posted 30+ Days Ago", TODAY) == (TODAY - _td(days=30)).isoformat())

print("pacing and partial reads")
_gaps = []
NET.SLEEP, _old_gap = _gaps.append, NET.MIN_GAP
NET.MIN_GAP = 1.0
NET._last.clear()
NET._wait("a.wd1.myworkdayjobs.com")
NET._wait("b.wd5.myworkdayjobs.com")
NET._wait("boards-api.greenhouse.io")
check("every Workday tenant is paced as one host (3 s), others alone",
      len(_gaps) == 1 and 2.5 < _gaps[0] <= 3.0, _gaps)
NET.MIN_GAP, NET.SLEEP = _old_gap, (lambda s: None)
NET._RETRY_AFTER.value = "12"
check("a 429 waits its Retry-After", NET._retry_wait(429) == 12)
NET._RETRY_AFTER.value = None
check("a 429 with no Retry-After waits 30 s; a 5xx 5 s", (NET._retry_wait(429), NET._retry_wait(503)) == (30, 5))
_wd_calls = []


def wd_http(method, url, params, body, headers):
    if "vandelay" in url:
        _wd_calls.append(body)
    if "vandelay" in url and len(_wd_calls) == 1:          # vandelay's first request answers, then 429s
        return 200, json.dumps({"total": 40, "jobPostings": [
            {"title": f"Role {i}", "externalPath": f"/job/x/R{i}", "locationsText": "Springfield, IL",
             "postedOn": "Posted Today"} for i in range(20)]}).encode()
    return 429, b"{}"


NET.HTTP = wd_http
got = SR.workday("vandelay", "Vandelay", "vandelay.wd1.myworkdayjobs.com", "Careers", ["first", "second"], pages=3)
check("a Workday board that starts refusing keeps what it read", len(got) == 20 and "_partial" in got[0], len(got))
try:
    SR.workday("vandelay", "Vandelay", "vandelay.wd1.myworkdayjobs.com", "Careers", ["second"], pages=3)   # 429s
    check("a board that reads nothing still fails", False)
except NET.NetError:
    check("a board that reads nothing still fails", True)
NET.HTTP = fake_http
_pc = S.connect(PATH)
_pc.execute("INSERT INTO boards (ats, slug, company, source, added, extra) VALUES ('workday','vandelay','Vandelay',"
            "'seed',?,?)", (S.now_iso(), json.dumps({"host": "vandelay.wd1.myworkdayjobs.com", "site": "Careers"})))
_pc.execute("INSERT INTO postings (key, ats, board, ext_id, url, title, company, first_seen, last_seen) VALUES "
            "('workday:vandelay:/old','workday','vandelay','/old','https://x/old','Old role','Vandelay',?,?)",
            ("2026-01-01T00:00:00", "2026-01-01T00:00:00"))
_pc.commit()
_pc.close()
NET.HTTP = wd_http
_wd_calls.clear()
_cfg2 = json.loads(json.dumps(CFG))
_cfg2["caps"]["discovery_queries"] = 0
_LOG2 = []
RUN.run(path=PATH, cfg=_cfg2, log=_LOG2.append, only_source="workday", dry=True)
NET.HTTP = fake_http
_pc = S.connect(PATH)
check("a partly read board is logged and closes nothing", any("vandelay partly read" in l for l in _LOG2)
      and _pc.execute("SELECT closed FROM postings WHERE key='workday:vandelay:/old'").fetchone()[0] is None, _LOG2)
_pc.close()

print("office roles, the cap's order, aggregators")
_eff = {**S.DEFAULTS, "zone": ["Springfield"], "excluded_states": ["ZZ"], "remote_ok": True, "hybrid_ok": True,
        "floor_remote": None, "floor_hybrid": None, "max_age_days": None}
_p = {"title": "Fleet Planning Lead", "location": "Capital City, VA", "city": "Capital City", "state": "VA",
      "loc_kind": "", "description": "Lead the program from our headquarters.", "employment": ""}
check("an office city outside the zone with no word of remote is an office job (full stage)",
      FL.check(_p, _eff, ["fleet planning"], stage="full") == "office in Capital City, VA (not marked remote), "
                                                             "outside your zone",
      FL.check(_p, _eff, ["fleet planning"], stage="full"))
check("...but it waits for the full text at the list stage", FL.check(_p, _eff, ["fleet planning"], stage="list")
      is None)
check("a description that says remote keeps it",
      FL.check({**_p, "description": "This role is remote in the US."}, _eff, ["fleet planning"]) is None)
check("an office city in the zone keeps it",
      FL.check({**_p, "city": "Springfield", "location": "Springfield, VA"}, _eff, ["fleet planning"]) is None)
_cap_cfg = json.loads(json.dumps(CFG))
_cap_cfg["caps"].update(score_per_person=1, discovery_queries=0)
_pc = S.connect(PATH)
_pc.execute("DELETE FROM matches WHERE person=?", (A,))
_pc.commit()
_pc.close()
SCORED.clear()
ASHBY["jobs"] += [aj(30, "Operations Manager", "Remote - United States", "Remote", None,
                     published=TODAY.isoformat(), desc="Build our lean operations review process."),
                  aj(31, "Lean Operations Program Manager", "Remote - United States", "Remote", None,
                     published=(TODAY - _td(days=9)).isoformat())]
RUN.run(path=PATH, cfg=_cap_cfg, log=lambda m: None, dry=True, only_source="ashby")
_titles = [u.split("Title: ", 1)[1].split("\n", 1)[0] for _, u in SCORED]
check("under the cap a title hit is scored before a newer description-only hit", _titles and
      "Operations Manager" not in _titles and all(t != "Operations Manager" for t in _titles), _titles)
RUN.SEARCH = lambda q, n=10: [{"href": "https://jobs.ashbyhq.com/aggregatorco/abc", "title": "x"}]
_c4 = S.connect(PATH)
_dcfg = json.loads(json.dumps(CFG))
_dcfg["discover_skip"] = ["aggregatorco"]
_n = RUN.discover(_c4, _dcfg, ["fleet planning"], lambda m: None)
check("an aggregator on the skip list is never added", _n == 0 and _c4.execute(
    "SELECT COUNT(*) FROM boards WHERE slug='aggregatorco'").fetchone()[0] == 0)
_c4.close()

if B:
    print("each person gets their own detail budget")
    PATH2 = os.path.join(T, "budget.db")
    _bc = S.connect(PATH2)
    S.save_profile(_bc, A, {**S.DEFAULTS, "title_terms": ["cold chain"], "zone": ["Springfield"],
                            "floor_remote": None, "floor_hybrid": None}, source="test")
    S.save_profile(_bc, B, {**S.DEFAULTS, "title_terms": ["yard and dock"], "floor_remote": None}, source="test")
    _bc.close()
    _bcfg = json.loads(json.dumps(CFG))
    _bcfg["caps"].update(detail_fetch=1, discovery_queries=0)
    _bcfg["boards"] = [b for b in _bcfg["boards"] if b["ats"] in ("greenhouse", "workday")]
    _cnt = RUN.run(path=PATH2, cfg=_bcfg, log=lambda m: None, dry=True)
    _bc = S.connect(PATH2)
    _starved = _bc.execute("SELECT COUNT(*) FROM drops WHERE reason LIKE 'not read:%'").fetchone()[0]
    _bc.close()
    check("a one-page budget each: both people's roles are read", _cnt["detail_read"] == 2 and _starved == 0,
          (_cnt, _starved))

print("the already-seen list")
PATH3 = os.path.join(T, "seen.db")
_sc = S.connect(PATH3)
S.save_profile(_sc, A, {**S.DEFAULTS, "title_terms": ["fleet planning"], "floor_remote": None,
                        "floor_hybrid": None}, source="test")
if B:
    S.save_profile(_sc, B, {**S.DEFAULTS, "title_terms": ["fleet planning"], "floor_remote": None}, source="test")
_sc.close()
_scfg = json.loads(json.dumps(CFG))
_scfg["caps"]["discovery_queries"] = 0
_scfg["boards"] = [{"ats": "ashby", "slug": "acme", "company": "Acme"}]
_saved_jobs = ASHBY["jobs"]
ASHBY["jobs"] = [aj(40, "Fleet Planning Program Lead", "Remote - United States", "Remote", (136000, 168000))]
SCORED.clear()
RUN.run(path=PATH3, cfg=_scfg, log=lambda m: None, dry=True)
_sc = S.connect(PATH3)
_row = _sc.execute("SELECT * FROM seen WHERE person=?", (A,)).fetchone()
check("a scored role goes on the person's list, keyed by req id, URL and company+title+kind",
      _row is not None and _row["req"] == "ashby:acme:a40" and _row["url"] == "jobs.example/acme/a40"
      and _row["dedupe"] and _row["why"].startswith("scored"), _row and dict(_row))
_sc.close()
# the role is canceled (gone from its board, closed), then reposted under a new req id and URL
_sc = S.connect(PATH3)
_sc.execute("UPDATE postings SET closed=? WHERE ext_id='a40'", (S.now_iso(),))
_sc.commit()
_sc.close()
ASHBY["jobs"] = [aj(41, "Fleet Planning Program Lead", "Remote - United States", "Remote", (136000, 168000))]
SCORED.clear()
_c5 = RUN.run(path=PATH3, cfg=_scfg, log=lambda m: None, dry=True)
check("a canceled role reposted under a new req id and URL is not scored again",
      not SCORED and _c5.get("new") == 1 and _c5.get("already_seen", 0) >= 1,
      (_c5, len(SCORED)))
# the same URL with a tracking query string
_sc = S.connect(PATH3)
_post = dict(_sc.execute("SELECT * FROM postings WHERE ext_id='a40'").fetchone())
check("the same URL with a query string matches", S.seen_hit(_sc, A, {**_post, "key": "x:y:z", "dedupe": "",
                                                                       "url": _post["url"] + "/?utm_source=x"})
      is not None)
check("another person's list is their own", S.seen_hit(_sc, "nobody", _post) is None)
_pid = _post["id"]
_sc.close()
r = JT.run("job_search", {"action": "verdict", "id": _pid, "verdict": "no", "why": "too much travel"}, ADMIN,
           path=PATH3)
_sc = S.connect(PATH3)
check("a 'no' updates the entry and says reposts stay out", "won't be scored again for 90 days" in r
      and _sc.execute("SELECT why FROM seen WHERE person=? AND posting_id=?", (A, _pid)).fetchone()[0] == "your no",
      r)
check("the funnel shows the list", "already-seen list: " in JT.run("job_search", {"action": "funnel"}, ADMIN,
                                                                   path=PATH3))
_sc.execute("UPDATE seen SET added='2026-01-01T00:00:00'")
_sc.execute("UPDATE postings SET closed=? WHERE ext_id='a41'", (S.now_iso(),))
_sc.commit()
_sc.close()
SCORED.clear()
_LOG5 = []
ASHBY["jobs"] = [aj(42, "Fleet Planning Program Lead", "Remote - United States", "Remote", (136000, 168000))]
RUN.run(path=PATH3, cfg=_scfg, log=_LOG5.append, dry=True)
check("entries older than seen_days are dumped, and a repost is scored again after that",
      any("entries older than 90 days dropped" in l for l in _LOG5) and SCORED, (_LOG5, len(SCORED)))
ASHBY["jobs"] = _saved_jobs

print("time budgets and the health line")
_t = [0.0]


def _clock():
    _t[0] += 1000.0
    return _t[0]


RUN.CLOCK = _clock
_cfg3 = json.loads(json.dumps(CFG))
_cfg3["caps"].update(discovery_queries=0, gather_seconds=1500)
_LOG3 = []
_c3 = RUN.run(path=PATH, cfg=_cfg3, log=_LOG3.append, dry=True)
RUN.CLOCK = __import__("time").monotonic
check("past the gather budget the other boards wait, and the run still evaluates",
      _c3.get("boards_skipped", 0) >= 1 and _c3["boards"] >= 1
      and any("gather budget reached" in l for l in _LOG3) and any("Job search health" in l for l in _LOG3), _LOG3)
_pc = S.connect(PATH)
_order = [r["ats"] for r in _pc.execute("SELECT ats FROM boards WHERE status='on' ORDER BY ats='workday', "
                                        "last_ok IS NOT NULL, last_ok, id")]
check("Workday boards are read last", _order and _order[-1] == "workday" and "workday" not in _order[:1], _order)
check("health line names what failed and what waited",
      RUN.health_line({"boards": 10, "boards_failed": 3, "boards_skipped": 2}, {"workday": 2, "lever": 1})
      == "Job search health: 3 of 10 boards failed (lever 1, workday 2); 2 left for the next run (time budget).")
check("no health line when every board answered", RUN.health_line({"boards": 5, "boards_failed": 0}, {}) == "")
_rid = _pc.execute("INSERT INTO runs (kind, started) VALUES ('weekly', ?)", (S.now_iso(),)).lastrowid
_pc.execute("INSERT INTO digests (person, run_id, text, posting_ids, created) VALUES (?,?,?,?,?)",
            (A, _rid, "Job search: 1 new match this week.", "[]", S.now_iso()))
_pc.commit()
RUN.admin_health(_pc, _rid, "Job search health: 1 of 4 boards failed (workday 1).")
check("the health line rides on the admin's own digest", _pc.execute(
    "SELECT text FROM digests WHERE run_id=?", (_rid,)).fetchone()[0].endswith("(workday 1)."))
_pc.close()

print("query ids and the write lock (27 Dec fixes)")
import sqlite3 as _sq  # noqa: E402
check("a role id in the query is kept; trackers are dropped and the rest sorted",
      S.norm_url("https://co.example/jobs/search?utm_source=x&gh_jid=2") == "co.example/jobs/search?gh_jid=2"
      and S.norm_url("https://x.example/p?b=2&a=1&gh_src=z") == "x.example/p?a=1&b=2"
      and S.norm_url("https://x.example/JobDetail_p.php?sID=AbC9") == "x.example/JobDetail_p.php?sID=AbC9")
_lc = S.connect(os.path.join(T, "qid.db"))
_lc.execute("INSERT INTO seen (person, req, url, dedupe, why, added) VALUES (?,?,?,?,?,?)",
            (A, "greenhouse:co:1", S.norm_url("https://co.example/jobs/search?gh_jid=1"), "", "scored 50",
             S.now_iso()))
_lc.commit()
check("a board whose roles differ only by ?gh_jid= isn't one role on the already-seen list",
      S.seen_hit(_lc, A, {"key": "greenhouse:co:2", "url": "https://co.example/jobs/search?gh_jid=2",
                          "dedupe": ""}) is None
      and S.seen_hit(_lc, A, {"key": "greenhouse:co:9", "url": "https://co.example/jobs/search?gh_jid=1&utm_x=1",
                              "dedupe": ""}) is not None)
_lc.close()
PATH_L = os.path.join(T, "lock.db")
_lc = S.connect(PATH_L)
S.save_profile(_lc, A, {**S.DEFAULTS, "title_terms": ["yard and dock", "cold chain"], "zone": ["Springfield"],
                        "floor_remote": None, "floor_hybrid": None}, source="test")
_lc.close()
_free = []


def _can_write():
    c2 = _sq.connect(PATH_L, timeout=1)    # probes in parallel threads wait out each other, never a held lock
    try:
        c2.execute("BEGIN IMMEDIATE")
        c2.rollback()
        return True
    except _sq.OperationalError:
        return False
    finally:
        c2.close()


_det = dict(SR.DETAIL)
SR.DETAIL = {k: (lambda f: (lambda p: (_free.append(_can_write()), f(p))[1]))(v) for k, v in _det.items()}
_call0 = SC.CALL
SC.CALL = lambda system, user: (_free.append(_can_write()), _call0(system, user))[1]
_lcfg = json.loads(json.dumps(CFG))
_lcfg["caps"]["discovery_queries"] = 0
RUN.run(path=PATH_L, cfg=_lcfg, log=lambda m: None, dry=True)
SR.DETAIL, SC.CALL = _det, _call0
check("the database is free for other writers during page reads and model calls", len(_free) >= 3 and all(_free),
      _free)

print("robots.txt")
from skills.job_search import robots as RB  # noqa: E402
_g = RB.parse("User-agent: *\nDisallow: /*?page=\nDisallow: /*.pdf$\nDisallow: /jobs\nAllow: /jobs/open\n"
              "Allow: /p\nDisallow: /p\n")
check("* and $ in paths are honoured (robotparser ignores them)",
      not RB.allowed_for(_g, "*", "/careers?page=2") and RB.allowed_for(_g, "*", "/careers")
      and not RB.allowed_for(_g, "*", "/a.pdf") and RB.allowed_for(_g, "*", "/a.pdf?x=1"))
check("the longest rule wins; allow wins a tie", RB.allowed_for(_g, "*", "/jobs/open/7")
      and not RB.allowed_for(_g, "*", "/jobs/7") and RB.allowed_for(_g, "*", "/p"))
check("an empty Disallow allows everything; robots.txt itself is always allowed",
      RB.allowed_for(RB.parse("User-agent: *\nDisallow:\n"), "*", "/x")
      and RB.allowed_for(RB.parse("User-agent: *\nDisallow: /\n"), "*", "/robots.txt"))
_ai = RB.parse("User-agent: *\nAllow: /\n\nUser-agent: SomeBot\nUser-agent: GPTBot/1.1\nDisallow: /private\n\n"
               "User-agent: ClaudeBot\nDisallow: /\n")
check("a group for AI agents applies to them only; agents sharing a group share its rules",
      RB.allowed_for(_ai, "*", "/x") and not RB.allowed_for(_ai, "ClaudeBot", "/x")
      and not RB.allowed_for(_ai, "GPTBot", "/private/1") and RB.allowed_for(_ai, "GPTBot", "/x"))
_RF = []
_RFILES = {"https://ai-blocked.example/robots.txt": (200, "User-agent: *\nAllow: /\nUser-agent: ClaudeBot\n"
                                                          "Disallow: /\n"),
           "https://nofile.example/robots.txt": (404, ""), "https://locked.example/robots.txt": (401, ""),
           "https://down.example/robots.txt": (503, ""),
           "https://careers.vandelay.example/robots.txt": (200, "User-agent: *\nDisallow: /search\n")}
RB.FETCH = lambda url: (_RF.append(url), _RFILES.get(url, (404, "")))[1]
RB.forget()
ok1, why1 = RB.check("https://ai-blocked.example/jobs/1")
check("a page is refused when an AI-agent group bars it, even if * allows it", not ok1 and "ClaudeBot" in why1, why1)
check("no robots.txt (404, 401) allows; a 5xx refuses for now",
      RB.check("https://nofile.example/x")[0] and RB.check("https://locked.example/x")[0]
      and not RB.check("https://down.example/x")[0])
_n = len(_RF)
RB.check("https://ai-blocked.example/jobs/2")
RB.forget()
RB.check("https://ai-blocked.example/jobs/3")
check("the file is kept (in memory, then in the DB): no second fetch", len(_RF) == _n, _RF[_n:])

print("add: a link or pasted text, read and scored at once")
from skills.job_search import links as LK  # noqa: E402
PATH_A = os.path.join(T, "add.db")
os.environ["CHIP_JOB_SEARCH_DB"] = PATH_A
_ac = S.connect(PATH_A)
RUN.seed_boards(_ac, CFG)
S.save_profile(_ac, A, {**S.DEFAULTS, "title_terms": ["fleet planning", "yard and dock", "cold chain"],
                        "zone": ["Springfield"], "excluded_states": ["WA", "NJ"], "floor_remote": 104000,
                        "floor_hybrid": 120000}, source="test")
_ac.close()
UUID1, UUID2 = "0f8e8d2c-1111-2222-3333-444455556666", "9a8b7c6d-1111-2222-3333-444455556666"
GH_FULL = {**GH_DETAIL, "id": 11, "title": "Yard & Dock Dispatch Lead", "location": {"name": "Remote, US"},
           "absolute_url": "https://gh.example/11", "company_name": "Globex", "first_published": recent,
           "metadata": [{"name": "Location Type", "value": "Remote"}]}
LEVER_ONE = {"id": UUID1, "text": "Head of Fleet Planning", "hostedUrl": f"https://jobs.lever.co/hooli/{UUID1}",
             "categories": {"location": "Remote - US", "commitment": "Full-time"}, "workplaceType": "remote",
             "createdAt": 1766000000000, "descriptionPlain": "Run the fleet planning program.",
             "salaryRange": {"min": 144000, "max": 176000, "currency": "USD", "interval": "per-year-salary"}}
ZETA = {"jobs": [{**aj(30, "Cold Chain Program Manager", "Remote - United States", "Remote", (128000, 152000)),
                  "id": UUID2}]}
WD_FULL = {"jobPostingInfo": {**WD_DETAIL["jobPostingInfo"], "title": "Cold Chain and Planning Advisor",
                              "startDate": recent}, "hiringOrganization": {"name": "Initech Holdings"}}
ADD_CALLS = []


def add_http(method, url, params, body, headers):
    ADD_CALLS.append(url)
    if url.endswith("boards-api.greenhouse.io/v1/boards/globex/jobs/11"):
        return 200, json.dumps(GH_FULL).encode()
    if url.endswith(f"api.lever.co/v0/postings/hooli/{UUID1}"):
        return 200, json.dumps(LEVER_ONE).encode()
    if url.endswith("api.ashbyhq.com/posting-api/job-board/zeta"):
        return 200, json.dumps(ZETA).encode()
    if url.endswith("/wday/cxs/initech/Careers/job/Springfield/Cold-Chain_R1"):
        return 200, json.dumps(WD_FULL).encode()
    return fake_http(method, url, params, body, headers)


NET.HTTP = add_http
PAGE = ("Vandelay Industries is hiring a Head of Fleet Planning in Springfield, IL (hybrid, three days a week). "
        "You will build and run the fleet planning program across the company, chair the route review board "
        "and brief the executive team. The base pay range is $136,000 - $160,000 a year. Full-time.")
PAGES = {"https://careers.vandelay.example/jobs/42": PAGE}
FETCHED_PAGES, BROWSED = [], []
LK.FETCH_TEXT = lambda url: (FETCHED_PAGES.append(url), PAGES.get(url, ""))[1]
_X = {}


def fake_extract(text, source):
    _X["source"] = source
    _t = next((t for t in ("Director of Fleet Planning", "Latex Sales Lead", "Fleet Planning Lead")
               if t in text), "Head of Fleet Planning")
    return {"is_posting": True, "title": _X.get("title", _t),
            "company": _X.get("company", "Vandelay Industries"),
            "location": "Springfield, IL", "workplace": "hybrid", "employment": "full-time", "posted": ""}


LK.EXTRACT = fake_extract
SCORED.clear()
r = run({"action": "add", "url": "https://job-boards.greenhouse.io/GLOBEX/jobs/11"})
_ac = S.connect(PATH_A)
_gh = _ac.execute("SELECT * FROM postings WHERE key='greenhouse:globex:11'").fetchone()
_gm = _ac.execute("SELECT * FROM matches WHERE person=? AND posting_id=?", (A, _gh["id"] if _gh else -1)).fetchone()
check("a Greenhouse link is read through the board's API, keyed like a gathered posting (slug from the boards table)",
      "read through the board's API" in r and _gh is not None and _gh["pay_max"] == 152000, r)
check("it is scored at once, marked shown (no repeat in the weekly digest) and put on the already-seen list",
      _gm is not None and _gm["state"] == "sent" and _gm["score"] == 62 and _ac.execute(
          "SELECT why FROM seen WHERE person=? AND posting_id=?", (A, _gh["id"])).fetchone()[0].startswith(
          "added by you, scored 62"), r)
_ac.close()
check("the same link again isn't scored twice", "already scored for you" in run(
    {"action": "add", "url": "https://job-boards.greenhouse.io/globex/jobs/11"}) and len(SCORED) == 1)
ADD_CALLS.clear()
r = run({"action": "add", "url": f"https://jobs.lever.co/hooli/{UUID1}?lever-source=x"})
check("a Lever link goes through api.lever.co, never the jobs.lever.co page (its robots.txt bars AI agents)",
      "Head of Fleet Planning" in r and not any("jobs.lever.co" in u for u in ADD_CALLS)
      and not any("lever" in u for u in _RF), (r, ADD_CALLS))
r = run({"action": "add", "url": f"https://jobs.ashbyhq.com/zeta/{UUID2}"})
check("an Ashby link: found on its board by id", "Cold Chain Program Manager" in r and "$128k–$152k" in r, r)
r = run({"action": "add", "url": "https://initech.wd1.myworkdayjobs.com/en-US/Careers/job/Springfield/Cold-Chain_R1"})
_ac = S.connect(PATH_A)
check("a Workday link: read from the site's own JSON, board from the boards table",
      "Cold Chain and Planning Advisor" in r and _ac.execute(
          "SELECT company FROM postings WHERE key='workday:initech:/job/Springfield/Cold-Chain_R1'").fetchone()[0]
      == "Initech", r)
_ac.close()
_RF.clear()
FETCHED_PAGES.clear()
r = run({"action": "add", "url": "https://www.linkedin.com/jobs/view/123"})
check("a no_fetch site is refused with nothing fetched, and asks for the text",
      r.startswith("Not added") and "paste" in r.lower() and not FETCHED_PAGES and not _RF, r)
r = run({"action": "add", "url": "https://ai-blocked.example/jobs/9"})
check("a page robots.txt bars is refused before any read", r.startswith("Not added") and "robots.txt" in r
      and not FETCHED_PAGES, r)
r = run({"action": "add", "url": "https://careers.vandelay.example/jobs/42"})
_ac = S.connect(PATH_A)
_vp = _ac.execute("SELECT * FROM postings WHERE url='https://careers.vandelay.example/jobs/42'").fetchone()
check("any other page: robots checked, read, fields from the model, pay by code from the text",
      "read from the page" in r and _vp is not None and (_vp["pay_min"], _vp["pay_max"]) == (136000, 160000)
      and _vp["company"] == "Vandelay Industries" and _vp["loc_kind"] == "hybrid" and _vp["state"] == "IL"
      and "<external_content" not in _X.get("source", "<external_content"), r)
_ac.close()
check("in the zone and above the floor: the reply says it passes", "passes your filters" in r, r)
PAGES["https://careers.vandelay.example/jobs/43"] = ""
r = run({"action": "add", "url": "https://careers.vandelay.example/jobs/43"})
check("a page with no text and no browser is refused", r.startswith("Not added") and "almost no text" in r, r)
_X["title"] = "Director of Fleet Planning"
r = JT.run("job_search", {"action": "add", "url": "https://careers.vandelay.example/jobs/43"}, ADMIN,
           browser=lambda u: (BROWSED.append(u), PAGE.replace("Head of", "Director of"))[1])
_X.pop("title")
check("a JS page goes to the browser when one is given", BROWSED and "read in the browser" in r, r)
_X["company"] = "Kramerica"
_pasted = PAGE.replace("Vandelay Industries is", "We are").replace("Springfield, IL", "Ogdenville, OR")
r = run({"action": "add", "text": _pasted})
_ac = S.connect(PATH_A)
_pp = _ac.execute("SELECT * FROM postings WHERE ats='pasted'").fetchone()
check("pasted text: a company not in the text is never kept; no URL line; never folded into another role",
      "from your text" in r and _pp is not None and _pp["company"] == "company not stated"
      and _pp["dedupe"].startswith("pasted|") and "http" not in r.split("\n")[1], r)
check("outside the zone: filters noted, scored anyway because they sent it", "would have left it out" in r
      and "scored anyway" in r, r)
_ac.close()
_X.pop("company")
LK.EXTRACT = lambda text, source: {"is_posting": False, "title": "", "company": "", "location": "",
                                   "workplace": "unknown", "employment": "unknown", "posted": ""}
check("a page that isn't one posting is refused", "doesn't read as a single job posting" in run(
    {"action": "add", "text": "x" * 300}))
LK.EXTRACT = lambda text, source: {**fake_extract(text, source), "title": "Chief Wizard"}
check("a title that isn't in the text is refused", "title I read isn't in the text" in run(
    {"action": "add", "text": PAGE}))
LK.EXTRACT = fake_extract
JT.WRITES_OK = lambda: False
check("add is a write: refused in a turn that isn't theirs or has read outside content",
      run({"action": "add", "text": PAGE}) == JT.REFUSED)
JT.WRITES_OK = lambda: True
if B:
    r = run({"action": "add", "text": PAGE.replace("Head of Fleet Planning", "Head of Fleet Planning (II)")}, OTHER)
    check("someone with no profile: added, not scored", "no job profile yet" in r, r)
    check("a role one person sent stays theirs: another person's find and show don't list it",
          "careers.vandelay.example/jobs/42" not in run({"action": "find", "text": "Vandelay"}, OTHER)
          and run({"action": "show", "id": _vp["id"]}, OTHER) == f"No role #{_vp['id']}.")

print("a run on their ask, one run at a time, roles:")
from skills import workers as WK  # noqa: E402
_ac = S.connect(PATH_A)
_ac.execute("UPDATE postings SET last_seen='2026-01-01T00:00:00' WHERE ats='ashby' AND board='acme'")
_ac.execute("INSERT INTO postings (key, ats, board, ext_id, url, title, company, first_seen, last_seen) VALUES "
            "('ashby:acme:old1','ashby','acme','old1','https://jobs.example/acme/old1','Old role','Acme',"
            "'2026-01-01T00:00:00','2026-01-01T00:00:00')")
if B:
    S.save_profile(_ac, B, {**S.DEFAULTS, "title_terms": ["yard and dock"], "floor_remote": None}, source="test")
_ac.commit()
_ac.close()
_ocfg = json.loads(json.dumps(CFG))
_ocfg["caps"]["discovery_queries"] = 0
SCORED.clear()
text_od, cost_od = RUN.ondemand(ADMIN, path=PATH_A, cfg=_ocfg)
_ac = S.connect(PATH_A)
_orun = _ac.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
check("an on-demand run: that person's searches only, a summary for Chip's result turn",
      text_od.startswith(f"JOB SEARCH RUN for {A}") and "Never apply" in text_od and _orun["note"] == f"for {A}"
      and (not B or not _ac.execute("SELECT count(*) FROM matches WHERE person=? AND run_id=?",
                                    (B, _orun["id"])).fetchone()[0]), text_od)
check("no digest row and nothing closed (boards were searched with one person's words)",
      not _ac.execute("SELECT count(*) FROM digests WHERE run_id=?", (_orun["id"],)).fetchone()[0]
      and _ac.execute("SELECT closed FROM postings WHERE key='ashby:acme:old1'").fetchone()[0] is None)
_shown = _ac.execute("SELECT count(*) FROM matches WHERE person=? AND run_id=? AND state='sent'",
                     (A, _orun["id"])).fetchone()[0]
check("roles shown in the summary are marked shown, so the weekly digest won't repeat them",
      _shown >= 1 and "Scored 70+" in text_od, (_shown, text_od))
_ac.close()
_held = RUN._take_lock(PATH_A)
_busy_run = RUN.run(path=PATH_A, cfg=_ocfg, log=lambda m: None)
check("one run at a time: a second run while one holds the lock doesn't start",
      _busy_run.get("note") == "another run is going" and RUN.busy(PATH_A))
check("an on-demand run then says so", "not started, another run" in RUN.ondemand(ADMIN, path=PATH_A,
                                                                                     cfg=_ocfg)[0])
_launched = []
_wl, _ws = WK.launch, WK.similar_running
WK.launch = lambda session, kind, task, **k: (_launched.append((kind, task)), "W77")[1]
WK.similar_running = lambda owner, kind, task: None
os.environ["CHIP_JOB_SEARCH_DB"] = PATH_A
wid, why = JT.start_run(None, ADMIN)
check("start_run won't launch while a run holds the lock", wid is None and why.startswith("Not started")
      and not _launched, why)
_held.close()
check("the lock frees when the run ends", RUN.busy(PATH_A) == "")
import asyncio as _aio  # noqa: E402
r = _aio.run(JT.chip_tool("job_search", {"action": "run"}, sender=ADMIN, tier="admin", session=None))
check("the tool's run launches a job_search worker and tells Chip its reply waits for the result",
      _launched == [("job_search", f"job search run for {A}")] and "worker W77 started" in r
      and "Nothing you write in this turn is sent" in r, r)
WK.similar_running = lambda owner, kind, task: ("W77", {})
check("a second ask while it runs doesn't relaunch", "still going" in _aio.run(JT.chip_tool(
    "job_search", {"action": "run"}, sender=ADMIN, tier="admin", session=None)) and len(_launched) == 1)
WK.launch, WK.similar_running = _wl, _ws
JT.WRITES_OK = lambda: False
check("run spends model calls, so it's gated like a write", _aio.run(JT.chip_tool(
    "job_search", {"action": "run"}, sender=ADMIN, tier="admin", session=None)) == JT.REFUSED)
JT.WRITES_OK = lambda: True
check("the worker kind has a deadline", WK.DEADLINES.get("job_search", 0) >= 1200)
from skills import ledger as _ledger  # noqa: E402
_orig_od = RUN.ondemand
RUN.ondemand = lambda owner, fetch=None, **k: ("JOB SEARCH RUN for x: stub", 0.42)
_wid = _ledger.start("Rtest", "job_search", ADMIN, "job search run", deadline_s=60)
_aio.run(WK._run(None, _wid, "job_search", "job search run", ADMIN, {}, None))
RUN.ondemand = _orig_od
_lr = _ledger.get(_wid)
check("the worker runs ondemand and records its result and cost", _lr["status"] == "done"
      and "stub" in _lr["result"] and abs((_lr.get("cost_usd") or 0) - 0.42) < 1e-9, dict(_lr))
check("roles: show / list / usage / add on a no_fetch site",
      JT.command(f"show #{_vp['id']}", ADMIN, path=PATH_A).startswith(f"#{_vp['id']} Vandelay")
      and "open roles" in JT.command("list", ADMIN, path=PATH_A)
      and JT.command("dance", ADMIN).startswith("Usage: roles:")
      and JT.command("add https://www.linkedin.com/jobs/view/9", ADMIN, path=PATH_A).startswith("Not added"))
_csrc = open(os.path.join(ROOT, "coordinator.py")).read()
check("coordinator: roles: is a command, admin tier only, run launches like browse:",
      '"roles":    ("builtin", "roles")' in _csrc and '"roles:"' in _csrc and 'bn == "roles"' in _csrc
      and "roles: add <link" in _csrc and '.get("tier") != "admin"' in _csrc.split('bn == "roles"')[1][:800]
      and "start_run(session, sender)" in _csrc)

print("alert mail: the email's own fields, never the site")
import base64 as _b64  # noqa: E402
from skills.job_search import mail as ML  # noqa: E402


def _trk(rid, typ="jobpremium", dom="www.example.org", extra=""):
    from urllib.parse import quote
    dest = f"https://{dom}/candidates/JobDetail_p.php?sID={rid}" if typ == "jobpremium" else \
        f"https://{dom}/candidates/company-profile_p.php?cpyID=1&cppID={rid}&devprogram"
    return (f"https://www.example.org/twClick.php?uId=READER9&tId=1&typ={typ}&oid=5{extra}&red2="
            f"{quote(dest, safe='')}")


PLAIN = "\n".join([
    "JOBS", "", "", "Initech Labs", "", f"<{_trk('AA111')}>",
    f"Director, Yard and Dock Programs<{_trk('AA111')}>", "USA Remote",
    f"[img]<{_trk('BB222')}>", f"Fleet Planning Lead<{_trk('BB222')}>", "USA (Illinois)",
    f"[img]<{_trk('CC333')}>", f"Project Manager<{_trk('CC333')}>", "USA Remote", "",
    f"[img]<{_trk('DD444')}>", f"Project Manager<{_trk('DD444')}>", "USA Remote",
    f"Wire Fraud Lead<{_trk('EE555', dom='evil.example.com')}>", "USA Remote", "",
    "DEVELOPMENT PROGRAMS", "", f"[img]<{_trk('7', typ='dp')}>",
    f"Leadership Development Program<{_trk('7', typ='dp')}>", "USA", "Remote", ""])
HTML = (f'<a href="{_trk("AA111").replace("&", "&amp;")}"><span style="font-weight: bold;"><br> Initech Labs<br>'
        f'</span></a><a href="{_trk("AA111").replace("&", "&amp;")}">Director, Yard and Dock Programs</a>'
        f'<a href="{_trk("BB222").replace("&", "&amp;")}"><img src="https://www.example.org/assets/companyLogo/'
        f'123_initrode-partners-&amp;-co_s_normalized.png?9" alt="img"></a>'
        f'<a href="{_trk("CC333").replace("&", "&amp;")}"><img src="https://www.example.org/img/blank.png"></a>')


def _msg(plain, html, subject="This week at Example Exchange"):
    enc = lambda t: _b64.urlsafe_b64encode(t.encode()).decode()
    return {"payload": {"mimeType": "multipart/alternative", "headers": [{"name": "Subject", "value": subject}],
                        "parts": [{"mimeType": "text/plain", "body": {"data": enc(plain)}},
                                  {"mimeType": "text/html", "body": {"data": enc(html)}}]}}


MAILBOX = {"m1": _msg(PLAIN, HTML)}
QUERIES = {"from:digest@example.org": ["m1"]}
ML.LIST = lambda q, n: list(QUERIES.get(q, []))
ML.GET = lambda mid: MAILBOX[mid]
PATH_M = os.path.join(T, "mail.db")
_mc = S.connect(PATH_M)
S.save_profile(_mc, A, {**S.DEFAULTS, "title_terms": ["fleet planning"], "zone": ["Springfield"],
                        "floor_remote": None, "floor_hybrid": None}, source="test")
if B:
    S.save_profile(_mc, B, {**S.DEFAULTS, "title_terms": ["yard and dock"], "floor_remote": None},
                   source="test")
_mc.close()
_mcfg = json.loads(json.dumps(CFG))
_mcfg.update(boards=[], mail_sources=[{"name": "Example Exchange", "query": "from:digest@example.org",
                                       "parser": "mba_exchange", "domain": "example.org"}])
_mcfg["caps"]["discovery_queries"] = 0
_mcfg["sources"]["discovery"] = False
SCORED.clear()
_mlog = []
_mc_counts = RUN.ondemand(ADMIN, path=PATH_M, cfg=_mcfg)
_mc = S.connect(PATH_M)
_mrows = {r["ext_id"]: r for r in _mc.execute("SELECT * FROM postings WHERE ats='mail'")}
check("each role in the digest is one posting, the off-domain destination and development programs left out",
      sorted(_mrows) == ["AA111", "BB222", "CC333", "DD444"], sorted(_mrows))
check("company from the bold text or the logo's file name; never fetched",
      _mrows["AA111"]["company"] == "Initech Labs" and _mrows["BB222"]["company"] == "Initrode Partners & Co")
check("places read the way the filters read them",
      _mrows["AA111"]["loc_kind"] == "remote_us" and _mrows["BB222"]["state"] == "IL"
      and _mrows["BB222"]["location"] == "Illinois, United States")
check("two same-title roles with no company stay two roles", _mrows["CC333"]["dedupe"] != _mrows["DD444"]["dedupe"])
check("stored links are the decoded destination, never the tracking link with the reader's id",
      all("READER9" not in r["url"] and "twClick" not in r["url"] and r["url"].startswith(
          "https://www.example.org/candidates/JobDetail_p.php?sID=") for r in _mrows.values()))
check("each message is read once", _mc.execute("SELECT roles FROM mail_seen WHERE source='Example Exchange' AND "
                                               "msg_id='m1'").fetchone()[0] == 4)
_mc.close()
if B:
    RUN.run(path=PATH_M, cfg=_mcfg, log=_mlog.append, dry=True)
    _mc = S.connect(PATH_M)
    _bm = {r["ext_id"] for r in _mc.execute("SELECT p.ext_id FROM matches m JOIN postings p ON p.id=m.posting_id "
                                            "WHERE m.person=? AND p.ats='mail'", (B,))}
    check("one person's on-demand run read the email; the other still gets its roles in the next run",
          "AA111" in _bm and not any("new emails, 4 roles" in l for l in _mlog), (_bm, _mlog))
    _mc.close()
MAILBOX["m2"] = _msg("nothing here", "<p>none</p>", subject="A changed layout")
QUERIES["from:digest@example.org"] = ["m2", "m1"]
_c6 = RUN.run(path=PATH_M, cfg=_mcfg, log=lambda m: None, dry=True)
check("an email that gives no roles shows in the health line", "alert email(s) gave no roles" in (
    _c6.get("health") or ""), _c6)
_gl = ML.LIST
ML.LIST = lambda q, n: (_ for _ in ()).throw(RuntimeError("token revoked"))
_c7 = RUN.run(path=PATH_M, cfg=_mcfg, log=lambda m: None, dry=True)
ML.LIST = _gl
check("a Gmail failure is reported and the run goes on", "Gmail failed" in (_c7.get("health") or "")
      and "scored" in _c7, _c7)
from urllib.parse import quote as _q  # noqa: E402
MAILBOX["m3"] = _msg("See https://click.example.net/r?url=" + _q("https://job-boards.greenhouse.io/globex/jobs/11",
                                                                   safe="") + " and https://news.example.com/a",
                     "")
QUERIES["alerts"] = ["m3"]
_mcfg2 = json.loads(json.dumps(_mcfg))
_mcfg2["mail_sources"] = [{"name": "Some alerts", "query": "alerts", "parser": "links"}]
_c8 = RUN.run(path=PATH_M, cfg=_mcfg2, log=lambda m: None, dry=True)
_mc = S.connect(PATH_M)
check("any alert: a board link inside a redirect is read through the board's API; other links are only counted",
      _mc.execute("SELECT count(*) FROM postings WHERE key='greenhouse:globex:11'").fetchone()[0] == 1
      and _c8.get("mail_links_skipped", 0) >= 1, _c8)
_mc.execute("UPDATE postings SET last_seen='2026-01-01T00:00:00' WHERE ats='mail'")
_mc.commit()
_mc.close()
RUN.run(path=PATH_M, cfg=_mcfg2, log=lambda m: None, dry=True)
_mc = S.connect(PATH_M)
check("roles from mail age out after mail_keep_days", not _mc.execute(
    "SELECT count(*) FROM postings WHERE ats='mail' AND closed IS NULL").fetchone()[0])
_mc.close()
os.environ["CHIP_JOB_SEARCH_DB"] = os.path.join(T, "jobs.db")
NET.HTTP = fake_http

print("career pages with no API (page boards)")
from skills.job_search import pages as PG  # noqa: E402
_base = "https://careers.vandelay.example/openings?q=planning"
_links = [("https://careers.vandelay.example/jobs/123-head-of-fleet-planning", "Head of Fleet Planning"),
          ("https://careers.vandelay.example/jobs/124-latex-sales-lead", "Latex Sales Lead"),
          ("https://careers.vandelay.example/jobs/search", "Search jobs"),
          ("https://careers.vandelay.example/about-us", "About us"),
          ("https://other.example/jobs/999-fleet-planning", "Fleet Planning"),
          ("https://job-boards.greenhouse.io/globex/jobs/11", "Yard & Dock Dispatch Lead"),
          ("https://careers.vandelay.example/jobs/123-head-of-fleet-planning?src=nav", "Head of Fleet Planning"),
          ("https://careers.vandelay.example/careers/pages/how-we-hire", "How we Hire"),
          ("https://careers.vandelay.example/careers/my-profile/sign-in", "My Application")]
_refs, _posts = PG.posting_links(_links, _base)
check("posting links: the site's own job pages (with an id), board links as refs; nav pages, other sites "
      "and repeats left out",
      [u for u, _ in _posts] == ["https://careers.vandelay.example/jobs/123-head-of-fleet-planning",
                                 "https://careers.vandelay.example/jobs/124-latex-sales-lead"]
      and len(_refs) == 1 and _refs[0]["ats"] == "greenhouse", (_posts, _refs))
_r2, _p2 = PG.posting_links([("https://careers.vandelay.example/job/300928/?keyword=fleet+planning", "Head of Fleet Ops"),
                             ("https://careers.vandelay.example/job/300928/?keyword=planning", "Head of Fleet Ops")],
                            "https://careers.vandelay.example/jobs?keyword=planning")
check("posting links: the search words on a link are dropped, so one role from two searches is one link",
      [u for u, _ in _p2] == ["https://careers.vandelay.example/job/300928/"], _p2)
CAREERS = ('<html><a href="/jobs/123-head-of-fleet-planning">Head of Fleet Planning</a>'
           '<a href="/jobs/124-latex-sales-lead">Latex Sales Lead</a><a href="/jobs/search">Search jobs</a>'
           '<a href="https://job-boards.greenhouse.io/globex/jobs/11">T&amp;S Lead</a></html>')
SERVED = {"https://careers.vandelay.example/openings?q=planning": CAREERS,
          "https://shell.example/careers": "<html><div id=app></div></html>"}


def page_http(method, url, params, body, headers):
    if url in SERVED:
        return 200, SERVED[url].encode()
    return add_http(method, url, params, body, headers)


NET.HTTP = page_http
PAGES.update({"https://careers.vandelay.example/jobs/123-head-of-fleet-planning": PAGE,
              "https://careers.vandelay.example/jobs/124-latex-sales-lead": PAGE.replace(
                  "Head of Fleet Planning", "Latex Sales Lead")})
_RFILES["https://shell.example/robots.txt"] = (404, "")
_RFILES["https://blocked-careers.example/robots.txt"] = (200, "User-agent: *\nDisallow: /careers\n")
PATH_P = os.path.join(T, "pages.db")
_pc2 = S.connect(PATH_P)
S.save_profile(_pc2, A, {**S.DEFAULTS, "title_terms": ["fleet planning"], "zone": ["Springfield"],
                         "floor_remote": None, "floor_hybrid": None}, source="test")
_pc2.close()
_pcfg = json.loads(json.dumps(CFG))
_pcfg["caps"].update(discovery_queries=0, page_posts=1)
_pcfg["boards"] = [{"ats": "page", "url": "https://careers.vandelay.example/openings?q=planning",
                    "company": "Vandelay Industries"},
                   {"ats": "page", "url": "https://shell.example/careers", "company": "Shell Co"},
                   {"ats": "page", "url": "https://blocked-careers.example/careers", "company": "Blocked Co"}]
FETCHED_PAGES.clear()
_plog = []
_pcount = RUN.run(path=PATH_P, cfg=_pcfg, log=_plog.append, dry=True)
_pc2 = S.connect(PATH_P)
_prow = _pc2.execute("SELECT * FROM postings WHERE ats='page'").fetchall()
check("a page board: links as served, at most page_posts new pages opened, title hits on the role words first",
      len(_prow) == 1 and _prow[0]["title"] == "Head of Fleet Planning" and _prow[0]["company"] == "Vandelay Industries"
      and any("wait for the next run" in l for l in _plog), ([dict(r)["title"] for r in _prow], _plog))
check("a board link on the page is read through the board's API", _pc2.execute(
    "SELECT count(*) FROM postings WHERE key='greenhouse:globex:11'").fetchone()[0] == 1)
check("a page whose links need the browser waits (outside Chip), not counted as failed",
      _pcount.get("boards_browser") == 1 and "need the browser" in (_pcount.get("health") or ""), _pcount)
_bl = _pc2.execute("SELECT status, last_error FROM boards WHERE company='Blocked Co'").fetchone()
check("a career page its robots.txt bars is switched off, never read", _bl["status"] == "off"
      and _bl["last_error"].startswith("robots:") and not any("blocked-careers" in u for u in FETCHED_PAGES))
_pc2.close()
_n_open = len(FETCHED_PAGES)
_pcfg["caps"]["page_posts"] = 10
PAGES["https://shell.example/careers/roles/770-fleet-planning-lead"] = PAGE.replace(
    "Head of Fleet Planning", "Fleet Planning Lead").replace("Vandelay Industries", "Shell Co")
RUN.run(path=PATH_P, cfg=_pcfg, log=lambda m: None, dry=True,
        browser_links=lambda u: {"url": u, "links": [["https://shell.example/careers/roles/770-fleet-planning-lead",
                                                      "Fleet Planning Lead"]]})
_pc2 = S.connect(PATH_P)
_titles = sorted(r["title"] for r in _pc2.execute("SELECT title FROM postings WHERE ats='page'"))
check("next run: known postings aren't opened again; the rest of the page's new ones are",
      "Latex Sales Lead" in _titles and FETCHED_PAGES.count(
          "https://careers.vandelay.example/jobs/123-head-of-fleet-planning") == 1, (_titles, FETCHED_PAGES[_n_open:]))
check("inside Chip, a JS-built page's links come from the browser",
      _pc2.execute("SELECT company FROM postings WHERE board LIKE 'shell.example%'").fetchone()[0] == "Shell Co",
      FETCHED_PAGES[_n_open:])
_pc2.close()
_OPS = "https://careers.vandelay.example/openings?q=ops"
SERVED[_OPS] = ('<html><a href="/jobs/125-ops-notice">Ops notice board</a>'
                '<a href="/jobs/126-head-of-fleet-planning">Head of Fleet Planning</a></html>')
PAGES["https://careers.vandelay.example/jobs/125-ops-notice"] = "too short to be a posting"
PAGES["https://careers.vandelay.example/jobs/126-head-of-fleet-planning"] = PAGE      # the same role as /jobs/123
_pc2 = S.connect(PATH_P)
_ob = {"slug": S.norm_url(_OPS)[:200], "company": "Vandelay Industries", "ats": "page"}


def _ops_read():
    for _p in PG.read(_ob, {"url": _OPS}, ["fleet planning"], _pcfg, _pc2, log=lambda m: None):
        RUN.upsert(_pc2, _p, S.now_iso())
    _pc2.commit()


_ops_read()
_ops_read()
check("a posting page opened before and not kept (unreadable, or folded into the same role) isn't opened every run",
      FETCHED_PAGES.count("https://careers.vandelay.example/jobs/125-ops-notice") == 1
      and FETCHED_PAGES.count("https://careers.vandelay.example/jobs/126-head-of-fleet-planning") == 1
      and _pc2.execute("SELECT count(*) FROM postings WHERE title='Head of Fleet Planning' AND ats='page'"
                       ).fetchone()[0] == 1, FETCHED_PAGES[-6:])
_pc2.execute("UPDATE page_opened SET at='2000-01-01T00:00:00' WHERE outcome != 'read'")
_pc2.commit()
_ops_read()
check("an unreadable one is tried again after RETRY_DAYS; a folded one isn't",
      FETCHED_PAGES.count("https://careers.vandelay.example/jobs/125-ops-notice") == 2
      and FETCHED_PAGES.count("https://careers.vandelay.example/jobs/126-head-of-fleet-planning") == 1)
_pc2.execute("UPDATE postings SET last_seen='2000-01-01T00:00:00' WHERE ats='page'")
_pc2.commit()
_pc2.close()
RUN.run(path=PATH_P, cfg=_pcfg, log=lambda m: None, dry=True)       # no browser: Shell Co's page isn't listed
_pc2 = S.connect(PATH_P)
_cl = {r["company"]: r["closed"] for r in _pc2.execute(
    "SELECT company, closed FROM postings WHERE ats='page' AND title IN ('Head of Fleet Planning', 'Fleet Planning Lead')")}
check("page roles age out page_keep_days after last listed; one listed again stays open",
      _cl.get("Shell Co") is not None and _cl.get("Vandelay Industries") is None, _cl)
_pc2.close()
_SHELL = "Skip to main content. " + "Accessibility help and equal employment notices for applicants. " * 6
_RISK = "https://careers.vandelay.example/openings?q=chain"
SERVED[_RISK] = '<html><a href="/jobs/127-cold-chain-lead">Cold Chain Lead</a></html>'
PAGES["https://careers.vandelay.example/jobs/127-cold-chain-lead"] = _SHELL       # a JS page's footer: long, no title
_BR = []
_X["title"] = "Cold Chain Lead"
_pc2 = S.connect(PATH_P)
_rp = PG.read({"slug": S.norm_url(_RISK)[:200], "company": "Vandelay Industries", "ats": "page"}, {"url": _RISK},
              ["cold chain"], _pcfg, _pc2, browser=lambda u: (_BR.append(u), PAGE.replace(
                  "Head of Fleet Planning", "Cold Chain Lead"))[1], log=lambda m: None)
_pc2.close()
check("a posting page served as a shell (long footer, no title from the listing) is read in the browser",
      [p["title"] for p in _rp] == ["Cold Chain Lead"] and _BR == ["https://careers.vandelay.example/jobs/127-cold-chain-lead"],
      (_rp, _BR))
_X.pop("title", None)
PAGES["https://careers.vandelay.example/jobs/128-shared"] = _SHELL
_ex = LK.EXTRACT
LK.EXTRACT = lambda text, src: ({"is_posting": False, "title": "", "company": "", "location": "", "workplace": "",
                                 "employment": "", "posted": ""} if "Accessibility help" in text else _ex(text, src))
_BR.clear()
_lp, _lhow = LK.read(url="https://careers.vandelay.example/jobs/128-shared", cfg=_pcfg,
                     browser=lambda u: (_BR.append(u), PAGE)[1])
LK.EXTRACT = _ex
check("a shared link whose plain text the model says isn't a posting is read once more in the browser",
      _lhow == "browser" and _lp["title"] == "Head of Fleet Planning" and len(_BR) == 1, (_lhow, _BR))
os.environ["CHIP_JOB_SEARCH_DB"] = PATH_P
r = run({"action": "add_board", "url": "https://careers.initrode.example/openings", "company": "Initrode"})
check("add_board: a career page with no API, after its robots check", r.startswith("Board added: Initrode (page"), r)
check("add_board: the same page again", run({"action": "add_board", "url": "https://careers.initrode.example/openings"
                                              }).startswith("Already gathering"))
check("add_board: a page its robots.txt bars is refused", run(
    {"action": "add_board", "url": "https://blocked-careers.example/careers"}).startswith("Not added"))
check("add_board: a no_fetch site is refused", "terms don't allow" in run(
    {"action": "add_board", "url": "https://www.linkedin.com/company/x/jobs"}))
r = run({"action": "add_board", "url": "https://job-boards.greenhouse.io/globex"})
check("add_board: a board link is added once its API answers", r.startswith("Board added: Globex (greenhouse"), r)
os.environ["CHIP_JOB_SEARCH_DB"] = os.path.join(T, "jobs.db")
NET.HTTP = fake_http

print("no household values in the code")
import re as _re  # noqa: E402
names = [u.get("name", "") for u in chip_config.USERS_FULL.values() if u.get("name")]
src_all = "".join(open(os.path.join(ROOT, "skills", "job_search", f)).read()
                  for f in os.listdir(os.path.join(ROOT, "skills", "job_search")) if f.endswith(".py"))
src_all += open(os.path.join(ROOT, "skills", "forms.py")).read()
src_all += open(os.path.join(ROOT, "tests", "test_job_search.py")).read().split("no household values")[0]
hits = [n for n in names if _re.search(rf"\b{_re.escape(n)}\b", src_all)]
check("no household member's name in the job search or forms code", not hits, hits)


if FAILS:
    print(f"\n{len(FAILS)} FAILED:")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("\nall passed")
