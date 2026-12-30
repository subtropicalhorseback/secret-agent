"""
skills/job_search/tools.py — the job_search tool (found by skills/skill_loader.py), 27 Dec 2026
==============================================================================================
Admin tier only (the household's adults; a child account never sees it). No person field: the person is the sender, so each sees and changes
only their own profile, searches, matches and verdicts. Writes run only in the person's own untainted turn
(their Signal message or their own form: provenance.memory_edit_allowed(allow_form=True)). Replies are
plain text. Never applies to a job, never contacts anyone.
"""
import asyncio
import json
import re

from skills.job_search import store as S

_CHANGE = {"type": "object", "properties": {
    "field": {"type": "string", "enum": list(S.FIELDS)},
    "op": {"type": "string", "enum": ["set", "add", "remove"],
           "description": "set (default); add/remove for list fields"},
    "value": {"type": "string", "description": "the value as text; lists comma separated; money like 123000 "
                                               "or 123k; yes/no for the *_ok fields"}},
    "required": ["field", "value"]}

ACTIONS = ["profile", "profile_change", "profile_form", "searches", "search_add", "search_change",
           "search_pause", "search_resume", "search_remove", "find", "show", "why", "funnel", "boards",
           "verdict", "applied", "add", "run", "add_board"]
WRITES = {"profile_change", "profile_form", "search_add", "search_change", "search_pause", "search_resume",
          "search_remove", "verdict", "applied", "add", "run", "add_board"}

CHIP_TOOLS = [{
    "name": "job_search",
    "description": (
        "The person's own job search: their profile (what they want, pay floors, places, levels), their saved "
        "searches, and the roles Chip has gathered and scored for them. Each person sees and changes only "
        "their own. Actions: profile (show) · profile_change (changes: field/op/value, plus words = their "
        "message verbatim) · profile_form (sends a form of their whole profile. When they have no profile yet, "
        "first read their own facts and recent talk about the job search, then pass draft = every field you "
        "can fill: pay floors, places one per item, states to avoid, levels, role words, standing rules, "
        "what they want in their words) · searches · search_add (name, terms, cadence "
        "weekly|daily|off, overrides = profile fields that differ for this search) · search_change / "
        "search_pause / search_resume / search_remove (search = S<n> or name) · find (text, remote, min_pay, "
        "company, days) · show / why (id = the role's number) · funnel (the last run: counts and why roles "
        "were dropped) · boards · verdict (id, verdict apply|maybe|no, why) · applied (id) · add (url = a "
        "posting's link, or text = its pasted text: Chip reads it, checks it against their filters and scores "
        "it now; a site whose terms bar automated reads is refused, so ask them to paste the text) · run "
        "(gathers and scores new roles for them now, in the background; its result comes back to you in a "
        "later turn) · add_board (url = a company's job board or career page to gather from every run; "
        "company). Never apply to a job or contact anyone for them, and follow their profile's standing "
        "rules."),
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ACTIONS},
        "changes": {"type": "array", "items": _CHANGE, "description": "profile_change"},
        "draft": {"type": "array", "items": _CHANGE,
                  "description": "profile_form: prefills from what you know (only when no profile yet)"},
        "words": {"type": "string", "description": "their message, as they wrote it"},
        "search": {"type": "string", "description": "S<n> or the search's name"},
        "name": {"type": "string"},
        "terms": {"type": "string", "description": "comma separated role words"},
        "add_terms": {"type": "string"}, "remove_terms": {"type": "string"},
        "cadence": {"type": "string", "enum": list(S.CADENCES)},
        "overrides": {"type": "array", "items": _CHANGE},
        "clear_overrides": {"type": "array", "items": {"type": "string"}},
        "text": {"type": "string", "description": "find: words to look for; add: the posting's pasted text"},
        "url": {"type": "string", "description": "add: the posting's link"},
        "remote": {"type": "boolean"}, "min_pay": {"type": "string"}, "company": {"type": "string"},
        "days": {"type": "integer"},
        "id": {"type": "integer", "description": "a role's number"},
        "verdict": {"type": "string", "enum": ["apply", "maybe", "no"]},
        "why": {"type": "string"}},
        "required": ["action"]},
}]

REFUSED = ("Not changed: the job search only changes in a turn that starts with your own message (or your own "
           "form) and hasn't read outside content. It can be done in the next message.")


def _writes_ok():
    try:
        from skills import provenance
        return provenance.memory_edit_allowed(allow_form=True)
    except Exception:
        return False


WRITES_OK = _writes_ok          # tests replace it


def _add_link(line):
    from skills import send_gate
    return send_gate.add_note(line)


ADD_LINK = _add_link            # tests replace it


# ─── the profile form ─────────────────────────────────────────────────────────

def profile_form_spec(data, version):
    qs = []
    for f, (kind, label) in S.FIELDS.items():
        v = data.get(f)
        q = {"key": f, "label": label}
        if kind == "bool":
            q.update(type="single", options=["Yes", "No"], prefill="Yes" if v else "No")
        elif kind == "text":
            q.update(type="long", prefill=v or "")
        elif kind == "list":
            q.update(type="long" if f in ("zone", "title_terms", "exclude_terms") else "text",
                     prefill=", ".join(v or []))
        elif kind in ("money", "number", "int"):
            q.update(type="number", prefill="" if v is None else (f"{v:g}" if isinstance(v, float) else str(v)))
        elif kind.startswith("multi:"):
            q.update(type="multi", options=S.OPTIONS[kind.split(":", 1)[1]], prefill_many=list(v or []))
        qs.append(q)
    intro = ("Your job profile. Chip filters and scores roles against it; only you see it. Change anything, "
             "clear what doesn't apply, and press Send." if version else
             "Chip's first draft of your job profile, from what you've said. Correct anything, clear what "
             "doesn't apply, and press Send. Only you see it.")
    return {"title": "Job profile", "intro": intro, "questions": qs}


def on_profile_form(owner, answers, spec):
    """forms purpose 'job_profile': the structured answers become a new profile version (code, no model)."""
    person = S.person_of(owner)
    if not person:
        return "not saved (unknown person)"
    c = S.connect()
    try:
        data, _ = S.profile(c, person)
        skipped = []
        for f, kind_label in S.FIELDS.items():
            if f not in answers:
                continue
            v = answers[f]
            try:
                if kind_label[0] == "bool":
                    data[f] = (v == "Yes") if v in ("Yes", "No") else data[f]
                else:
                    data[f] = S.coerce(f, v)
            except S.JobError as e:
                skipped.append(f"{f} ({e})")
        ver = S.save_profile(c, person, data, words="(their form answers)", source="form")
    finally:
        c.close()
    return f"job profile saved as version {ver}" + (f"; not saved: {'; '.join(skipped)}" if skipped else "")


def on_verdict_form(owner, answers, spec):
    """forms purpose 'job_verdicts' (the weekly digest's form): each answered role gets its verdict."""
    person = S.person_of(owner)
    if not person:
        return "not saved (unknown person)"
    c = S.connect()
    n = 0
    try:
        for k, v in answers.items():
            if not k.startswith("v_") or not v:
                continue
            try:
                pid = int(k[2:])
            except ValueError:
                continue
            why = answers.get(f"w_{pid}") or ""
            cur = c.execute("UPDATE matches SET verdict=?, why=?, verdict_at=?, state=CASE WHEN state='applied' "
                            "THEN state ELSE 'decided' END WHERE person=? AND posting_id=?",
                            (str(v).lower(), str(why)[:500], S.now_iso(), person, pid))
            n += cur.rowcount
            prow = c.execute("SELECT * FROM postings WHERE id=?", (pid,)).fetchone() if cur.rowcount else None
            if prow is not None:
                S.mark_seen(c, person, prow, f"your {str(v).lower()}")
        c.commit()
    finally:
        c.close()
    return f"{n} verdict{'s' if n != 1 else ''} saved to the job search"


try:
    from skills import forms as _forms
    _forms.register_handler("job_profile", on_profile_form)
    _forms.register_handler("job_verdicts", on_verdict_form)
except Exception as _e:          # the tool still works; the form's answers then reach Chip as text
    print(f"⚠️ job_search: profile form handler not registered: {_e}")


# ─── roles (read side; the pool fills from run.py) ────────────────────────────

def _money(v):
    return f"${int(v / 1000)}k" if v else ""


def pay_text(r):
    lo, hi = r["pay_min"], r["pay_max"]
    if lo and hi and lo != hi:
        return f"{_money(lo)}–{_money(hi)}"
    if hi or lo:
        return _money(hi or lo)
    return "pay not posted"


def where_text(r):
    kind = {"remote_us": "remote (US)", "remote_other": "remote (outside US)", "hybrid": "hybrid",
            "onsite": "onsite"}.get(r["loc_kind"], "")
    place = ", ".join(x for x in (r["city"], r["state"]) if x) or r["location"]
    return " · ".join(x for x in (kind, place) if x) or "location not stated"


def card(r, m=None):
    line = f"#{r['id']} {r['company']} — {r['title']} ({where_text(r)}; {pay_text(r)})"
    if m is not None and m["score"] is not None:
        fit = json.loads(m["fit"] or "{}")
        line += f"\n   score {m['score']}: {fit.get('fit', '')}"
        if fit.get("unknowns"):
            line += f"\n   unknowns: {'; '.join(fit['unknowns'][:3])}"
        if m["comp"]:
            line += f"\n   pay: {m['comp']}"
        if m["verdict"]:
            line += f"\n   your verdict: {m['verdict']}" + (f" ({m['why']})" if m["why"] else "")
    return line + (f"\n   {r['url']}" if r["url"] else "")


def find(c, person, a):
    # a role someone sent (a link or pasted text) is theirs: another person sees it only once it's scored for them
    q = ["SELECT p.*, m.score AS m_score FROM postings p LEFT JOIN matches m ON m.posting_id=p.id AND m.person=? "
         "WHERE p.closed IS NULL AND (p.ats NOT IN ('link','pasted') OR m.person IS NOT NULL)"]
    args = [person]
    if a.get("text"):
        for w in S.parse_list(str(a["text"]).replace(" ", ",")):
            q.append("AND (p.title LIKE ? OR p.company LIKE ? OR p.description LIKE ?)")
            args += [f"%{w}%"] * 3
    if a.get("company"):
        q.append("AND p.company LIKE ?")
        args.append(f"%{a['company']}%")
    if a.get("remote"):
        q.append("AND p.loc_kind='remote_us'")
    if a.get("min_pay"):
        try:
            q.append("AND coalesce(p.pay_max, p.pay_min, 0) >= ?")
            args.append(S.parse_money(a["min_pay"]))
        except S.JobError as e:
            return f"Not searched: {e}."
    if a.get("days"):
        q.append("AND coalesce(p.posted, p.first_seen) >= date('now', ?)")
        args.append(f"-{int(a['days'])} days")
    q.append("ORDER BY (m.score IS NULL), m.score DESC, p.first_seen DESC LIMIT 12")
    rows = c.execute(" ".join(q), args).fetchall()
    total = c.execute("SELECT count(*) FROM postings WHERE closed IS NULL").fetchone()[0]
    if not total:
        return "No roles gathered yet: the first run hasn't happened."
    if not rows:
        return f"Nothing matches that among {total} open roles in the pool."
    out = []
    for r in rows:
        m = c.execute("SELECT * FROM matches WHERE person=? AND posting_id=?", (person, r["id"])).fetchone()
        out.append(card(r, m))
    return f"{len(rows)} of {total} open roles:\n" + "\n".join(out)


def show(c, person, rid, detail=False):
    r = c.execute("SELECT * FROM postings WHERE id=?", (int(rid),)).fetchone()
    m = c.execute("SELECT * FROM matches WHERE person=? AND posting_id=?", (person, r["id"])).fetchone() \
        if r is not None else None
    if r is None or (r["ats"] in ("link", "pasted") and m is None):
        return f"No role #{rid}."

    out = card(r, m)
    if detail:
        d = c.execute("SELECT reason FROM drops WHERE person=? AND posting_id=? ORDER BY run_id DESC LIMIT 1",
                      (person, r["id"])).fetchone()
        if m is not None:
            fit = json.loads(m["fit"] or "{}")
            bits = [f"{k}: {v}" for k, v in fit.items() if k not in ("fit", "unknowns") and v not in (None, "", [])]
            out += "\n   " + "; ".join(bits) if bits else ""
        elif d is not None:
            out += f"\n   left out by your filters: {d['reason']}"
        else:
            out += "\n   not checked against your searches yet"
    else:
        desc = re.sub(r"\s+", " ", r["description"])[:1500]
        out += f"\n{desc}"
    return out


def _seen_days():
    try:
        from skills.job_search import run as JR
        return int(JR.config().get("seen_days", 90))
    except Exception:
        return 90


def _mark(c, person, pid, why):
    prow = c.execute("SELECT * FROM postings WHERE id=?", (pid,)).fetchone()
    if prow is not None:
        S.mark_seen(c, person, prow, why)


def funnel(c, person):
    run = c.execute("SELECT * FROM runs WHERE finished IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    if run is None:
        return "No run yet."
    counts = json.loads(run["counts"] or "{}")
    lines = [f"Last run {run['finished'][:16].replace('T', ' ')} ({run['kind']}): "
             + ", ".join(f"{k} {v}" for k, v in counts.items() if not isinstance(v, dict))]
    for r in c.execute("SELECT reason, count(*) n FROM drops WHERE run_id=? AND person=? GROUP BY reason "
                       "ORDER BY n DESC", (run["id"], person)):
        lines.append(f"- dropped {r['n']}: {r['reason']}")
    n = c.execute("SELECT count(*) FROM matches WHERE person=? AND run_id=?", (person, run["id"])).fetchone()[0]
    lines.append(f"- scored for you: {n}")
    k = c.execute("SELECT count(*) FROM seen WHERE person=?", (person,)).fetchone()[0]
    lines.append(f"- your already-seen list: {k} roles (reposts of these aren't scored again; kept {_seen_days()} "
                 f"days)")
    return "\n".join(lines)


def boards(c):
    rows = c.execute("SELECT ats, count(*) n, sum(status='on') live, sum(coalesce(last_count,0)) roles "
                     "FROM boards GROUP BY ats ORDER BY ats").fetchall()
    if not rows:
        return "No boards yet."
    bad = c.execute("SELECT ats, slug, last_error FROM boards WHERE status='on' AND fails>0 ORDER BY fails DESC "
                    "LIMIT 5").fetchall()
    out = [f"{r['ats']}: {r['live']} of {r['n']} boards on, {r['roles']} roles at last read" for r in rows]
    out += [f"failing: {r['ats']} {r['slug']} ({(r['last_error'] or '')[:80]})" for r in bad]
    return "\n".join(out)


# ─── run ──────────────────────────────────────────────────────────────────────

def run(name, a, sender, path=None, browser=None):
    if name != "job_search":
        return f"unknown tool {name}"
    a = dict(a or {})
    person = S.person_of(sender)
    if not person:
        return "The job search is for household members only."
    act = str(a.get("action") or "profile").lower()
    if act not in ACTIONS:
        return f"unknown action {act}"
    if act in WRITES and not WRITES_OK():
        return REFUSED
    words = str(a.get("words") or "")
    c = S.connect(path)
    try:
        if act == "profile":
            data, ver = S.profile(c, person)
            return S.profile_text(data, ver)
        if act == "profile_change":
            data, ver = S.profile(c, person)
            new, fields = S.apply_changes(data, a.get("changes"))
            v = S.save_profile(c, person, new, words=words, source="words")
            return (f"Profile saved as version {v}: " +
                    "; ".join(f"{f} = {S.show_value(f, new[f])}" for f in fields))
        if act == "profile_form":
            from skills import forms
            data, ver = S.profile(c, person)
            notes = []
            if not ver and a.get("draft"):
                for ch in a["draft"]:
                    try:
                        data, _ = S.apply_changes(data, [ch])
                    except S.JobError as e:
                        notes.append(str(e))
            fid, token, exp = forms.create(sender, profile_form_spec(data, ver), purpose="job_profile",
                                           hours=72)
            ADD_LINK(f"Form: {forms.url(token)} (tailnet only, one send, good until {forms.when(exp)})")
            return (f"Profile form F{fid} made; code adds its link to the end of your reply. Say in one line "
                    f"what it's for; don't write the link." + (f" Draft values skipped: {'; '.join(notes)}"
                                                              if notes else ""))
        if act == "searches":
            rows = S.searches(c, person)
            return "\n".join(S.search_text(r) for r in rows) if rows else "No saved searches yet."
        if act == "search_add":
            sid = S.add_search(c, person, a.get("name"), a.get("terms"), a.get("cadence") or "weekly",
                               a.get("overrides"), words)
            return "Search saved:\n" + S.search_text(c.execute("SELECT * FROM searches WHERE id=?",
                                                               (sid,)).fetchone())
        if act in ("search_change", "search_pause", "search_resume", "search_remove"):
            kw = {"words": words}
            if act == "search_change":
                kw.update(name=a.get("name"), terms=a.get("terms"), add_terms=a.get("add_terms"),
                          remove_terms=a.get("remove_terms"), cadence=a.get("cadence"),
                          overrides=a.get("overrides"), clear_overrides=a.get("clear_overrides"))
            else:
                kw["status"] = {"search_pause": "off", "search_resume": "on", "search_remove": "removed"}[act]
            r = S.change_search(c, person, a.get("search") or a.get("name"), **kw)
            return ("Search removed (kept on record): " + r["name"]) if r["status"] == "removed" else \
                "Search saved:\n" + S.search_text(r)
        if act == "find":
            return find(c, person, a)
        if act in ("show", "why"):
            if not a.get("id"):
                return "Say which role (its number)."
            return show(c, person, a["id"], detail=(act == "why"))
        if act == "add":
            from skills.job_search import links as LK, run as JR
            cfg = JR.config()
            url, text = str(a.get("url") or "").strip(), str(a.get("text") or "").strip()
            if not url and re.fullmatch(r"https?://\S+", text):
                url, text = text, ""
            try:
                p, how = LK.read(url=url, text=text, cfg=cfg, browser=browser, c=c)
            except LK.LinkError as e:
                return f"Not added: {e}."
            except Exception as e:
                return f"Not added: {type(e).__name__}: {str(e)[:150]}"
            reply, _cost = JR.add_for(c, person, p, cfg, how)
            return reply
        if act == "run":
            return "A run starts from a message to Chip (roles: run); it can't start here."
        if act == "add_board":
            return add_board(c, person, a.get("url"), a.get("company"))
        if act == "funnel":
            return funnel(c, person)
        if act == "boards":
            return boards(c)
        if act in ("verdict", "applied"):
            rid = a.get("id")
            m = c.execute("SELECT * FROM matches WHERE person=? AND posting_id=?", (person, rid)).fetchone()
            if m is None:
                return f"Role #{rid} isn't one of your matches."
            if act == "applied":
                c.execute("UPDATE matches SET state='applied', verdict_at=? WHERE person=? AND posting_id=?",
                          (S.now_iso(), person, rid))
                _mark(c, person, rid, "applied")
                c.commit()
                return f"Marked #{rid} applied."
            v = str(a.get("verdict") or "").lower()
            if v not in ("apply", "maybe", "no"):
                return "The verdict is apply, maybe or no."
            c.execute("UPDATE matches SET verdict=?, why=?, verdict_at=?, state=CASE WHEN state='applied' "
                      "THEN state ELSE 'decided' END WHERE person=? AND posting_id=?",
                      (v, (a.get("why") or words)[:500], S.now_iso(), person, rid))
            _mark(c, person, rid, f"your {v}")
            c.commit()
            return (f"Noted: #{rid} {v}." + (" Future scoring learns from it." if a.get("why") or words else "")
                    + (f" A repost of it won't be scored again for {_seen_days()} days." if v == "no" else ""))
        return f"unknown action {act}"
    except S.JobError as e:
        c.rollback()
        return f"Not changed: {e}."
    finally:
        c.close()


# ─── a run on their ask, the browser, the roles: backstop ─────────────────────

def start_run(session, sender):
    """(work id, None) when the job_search worker for this person was launched, else (None, why not: one
    plain sentence). Inside a turn, on the event loop (workers.launch needs both); the result goes to Chip's
    result turn, which sends the one reply."""
    person = S.person_of(sender)
    if not person:
        return None, "The job search is for household members only."
    from skills import workers
    from skills.job_search import run as JR
    since = JR.busy()
    if since:
        return None, f"Not started: a job-search run has been going since {since}; ask again when it's done."
    task = f"job search run for {person}"
    dup = workers.similar_running(sender, "job_search", task)
    if dup:
        return None, f"Not started: your run {dup[0]} is still going; its result comes when it ends."
    return workers.launch(session, "job_search", task), None


def run_started(wid):
    from skills import workers
    return (f"job_search worker {wid} started (up to {workers.DEADLINES['job_search'] // 60} min). Its result "
            f"comes back to YOU in a later turn and you write the one reply then. Nothing you write in this turn "
            f"is sent, so do not announce it.")


def browser_for(loop, sender):
    """fn(url) -> page text through Chip's browser, callable from a worker thread (the browser's route lock
    lives on Chip's own event loop, so the page is opened there)."""
    def fetch(url):
        from skills import browse
        from skills.job_search import links as LK
        return asyncio.run_coroutine_threadsafe(browse.fetch_page(url, user=sender, settle=True,
                                                                  max_chars=LK.MAX_TEXT), loop).result(timeout=150)
    return fetch


def links_for(loop, sender):
    """fn(url) -> {url, title, links} through Chip's browser (read only), callable from a worker thread."""
    def fetch(url):
        from skills import browse
        return asyncio.run_coroutine_threadsafe(browse.fetch_links(url, user=sender), loop).result(timeout=150)
    return fetch


def add_board(c, person, url, company):
    """A board to gather from: a board link (its API answers first), a Workday career site, or a career page
    with no API (its robots.txt is checked; read as served, or in the browser on an on-demand run)."""
    from skills.job_search import robots as RB, run as JR, sources as SR
    url = str(url or "").strip()
    if not re.match(r"https?://", url):
        return "Not added: send the board's or career page's link."
    cfg = JR.config()
    dom = JR.no_fetch_hit(url, cfg)
    if dom:
        return f"Not added: {dom}'s terms don't allow automated reads."
    hit = SR.board_url_slug(url)
    m = re.match(r"^https://([\w-]+\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([^/?#]+)", url)
    company = str(company or "").strip()[:120]
    if hit:
        ats, slug = hit
        try:
            roles = SR.READERS[ats](slug)
        except Exception as e:
            return f"Not added: that {ats} board didn't answer ({e})."
        company = company or next((r["company"] for r in roles if r.get("company") and r["company"] != slug), slug)
        extra, note = {}, f"{len(roles)} roles there now"
    elif m:
        ats, slug, extra = "workday", m.group(1).split(".")[0], {"host": m.group(1), "site": m.group(2)}
        try:
            SR.workday(slug, company or slug, m.group(1), m.group(2), ["manager"], pages=1)
        except Exception as e:
            return f"Not added: that Workday site didn't answer a search ({e})."
        company, note = company or slug, "searched with your role words each run"
    else:
        ok, why = RB.check(url, cfg.get("robots_agents") or None)
        if not ok:
            return f"Not added: {why}."
        ats, slug, extra = "page", S.norm_url(url)[:200], {"url": url}
        company = company or re.sub(r"^www\.", "", url.split("/")[2])
        note = ("a career page with no API: read as served each run; if its links only show in a browser, "
                "on runs you ask for")
    cur = c.execute("INSERT OR IGNORE INTO boards (ats, slug, company, source, query, added, extra) VALUES "
                    "(?,?,?,?,?,?,?)", (ats, slug, company, "added", f"by {person}", S.now_iso(), json.dumps(extra)))
    c.commit()
    if not cur.rowcount:
        return f"Already gathering from {company} ({ats})."
    return f"Board added: {company} ({ats}; {note})."


HELP = "roles: list [words] | show N | why N | funnel | boards | profile | searches | add <link> | run"


def command(payload, sender, path=None, browser=None):
    """The roles: backstop (code only; run is started by the coordinator, which owns the turn)."""
    words = str(payload or "").strip().split(None, 1)
    verb = words[0].lower() if words else "list"
    rest = words[1].strip() if len(words) > 1 else ""
    num = rest.lstrip("#")
    if verb in ("list", "find"):
        a = {"action": "find", "text": rest}
    elif verb in ("show", "why") and num.isdigit():
        a = {"action": verb, "id": int(num)}
    elif verb in ("funnel", "boards", "profile", "searches") and not rest:
        a = {"action": verb}
    elif verb == "add" and rest:
        a = {"action": "add", **({"url": rest} if re.fullmatch(r"https?://\S+", rest) else {"text": rest}),
             "words": rest}
    else:
        return "Usage: " + HELP
    return run("job_search", a, sender, path=path, browser=browser)


async def chip_tool(name, tool_input, *, sender, tier, session):
    a = dict(tool_input or {})
    if name == "job_search" and str(a.get("action") or "").lower() == "run":
        if not S.person_of(sender):
            return "The job search is for household members only."
        if not WRITES_OK():
            return REFUSED
        wid, why = start_run(session, sender)
        return run_started(wid) if wid else f"{why} Tell them so; don't start it again."
    return await asyncio.to_thread(run, name, a, sender, None, browser_for(asyncio.get_running_loop(), sender))
