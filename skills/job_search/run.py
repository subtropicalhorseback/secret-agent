"""
skills/job_search/run.py — the funnel: gather -> filters -> detail -> filters -> score -> digest (27 Dec 2026)
============================================================================================================
One shared pool: every board is read once a run; each person's searches are then checked against it by
code (filters.py), the survivors read by the model (score.py), and each person gets their own digest row.
The coordinator's 60-s beat sends digest rows (deliver_due), so a digest reaches the person it belongs to
and lands in their own history (a dispatcher job's outbox only reaches the admin).

Per-board checkpoint: a board that fails is recorded (fails, last_error) and the run goes on; a run that
dies part-way leaves every finished board's postings stored. Config: config/job_search.yaml
(CHIP_JOB_SEARCH_CONFIG): boards (seeds), sources, caps, threshold, near_miss_min, no_fetch.
"""
import json
import os
import re
import time
from datetime import date, datetime, timedelta

from skills.job_search import filters as FL
from skills.job_search import net, score as SC, sources as SR, store as S

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DEFAULT_CFG = {"boards": [], "sources": {"ashby": True, "greenhouse": True, "lever": True, "workday": True,
                                         "discovery": True, "mail": True},
               "mail_sources": [], "mail_keep_days": 30, "page_keep_days": 30,
               "caps": {"score_per_person": 80, "detail_fetch": 300, "new_boards": 30, "workday_pages": 5,
                        "discovery_queries": 12, "gather_seconds": 1200, "detail_seconds": 600,
                        "page_posts": 10, "page_refs": 40},
               "threshold": 70, "near_miss_min": 55, "top": 5, "near_misses": 3,
               "no_fetch": ["linkedin.com", "glassdoor.com"], "close_after_days": 13,
               "discover_skip": ["jobgether"], "seen_days": 90}


def config(path=None):
    p = path or os.getenv("CHIP_JOB_SEARCH_CONFIG") or os.path.join(_ROOT, "config", "job_search.yaml")
    cfg = json.loads(json.dumps(DEFAULT_CFG))
    try:
        import yaml
        with open(p) as f:
            got = yaml.safe_load(f) or {}
    except FileNotFoundError:
        got = {}
    for k, v in got.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    return cfg


def no_fetch_hit(url, cfg=None):
    """The no_fetch domain a URL is on (its site's terms bar automated reads), else ''."""
    from urllib.parse import urlsplit
    host = urlsplit(str(url or "")).netloc.lower().split("@")[-1].split(":")[0]
    for dom in (cfg or config()).get("no_fetch") or []:
        d = str(dom).lower().strip(".")
        if host == d or host.endswith("." + d):
            return d
    return ""


# ─── people and their searches ────────────────────────────────────────────────

def plans(c, cadence=None):
    """[(person, search-like dict)]: each active search, plus the profile itself as search 0 when it names
    role words. cadence: only searches with that cadence ('weekly' runs both weekly and daily ones)."""
    people = {r[0] for r in c.execute("SELECT DISTINCT person FROM profiles")}
    people |= {r[0] for r in c.execute("SELECT DISTINCT person FROM searches WHERE status='on'")}
    out = []
    for person in sorted(people):
        data, ver = S.profile(c, person)
        rows = [dict(r) for r in S.searches(c, person, include_off=False)]
        if ver and data.get("title_terms") and (cadence in (None, "weekly")):
            rows.insert(0, {"id": 0, "name": "your profile", "terms": json.dumps(data["title_terms"]),
                            "overrides": "{}", "cadence": "weekly", "status": "on"})
        for r in rows:
            if cadence == "daily" and r["cadence"] != "daily":
                continue
            out.append((person, r))
    return out


def all_terms(pl):
    seen, out = set(), []
    for _, r in pl:
        for t in json.loads(r["terms"]):
            if t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
    return out


# ─── boards ───────────────────────────────────────────────────────────────────

def seed_boards(c, cfg):
    n = 0
    for b in cfg.get("boards") or []:
        ats, slug = str(b.get("ats") or "").lower(), str(b.get("slug") or "").strip()
        if ats == "page" and b.get("url"):
            slug = S.norm_url(b["url"])[:200]
        if ats not in ("ashby", "greenhouse", "lever", "workday", "page") or not slug:
            continue
        extra = {k: b[k] for k in ("host", "site", "url") if b.get(k)}
        cur = c.execute("INSERT OR IGNORE INTO boards (ats, slug, company, source, added, extra) VALUES "
                        "(?,?,?,?,?,?)", (ats, slug, b.get("company") or slug, "seed", S.now_iso(),
                                          json.dumps(extra)))
        n += cur.rowcount
    c.commit()
    return n


def _search(q, n=10):
    from skills import gateway
    return gateway.search(q, n)


SEARCH = _search          # tests replace


DISCOVERY_SITES = ("jobs.ashbyhq.com", "job-boards.greenhouse.io", "boards.greenhouse.io", "jobs.lever.co")


def discover(c, cfg, terms, log):
    """Find new boards by site searches on the role words; a slug is added only after its API answers."""
    caps = cfg["caps"]
    added, tried = 0, 0
    known = {(r["ats"], r["slug"].lower()) for r in c.execute("SELECT ats, slug FROM boards")}
    for term in terms:
        for site in DISCOVERY_SITES:
            if tried >= int(caps.get("discovery_queries", 12)) or added >= int(caps.get("new_boards", 30)):
                return added
            tried += 1
            q = f'site:{site} "{term}"'
            try:
                res = SEARCH(q, 10)
            except Exception as e:
                log(f"search failed: {q}: {e}")
                continue
            if isinstance(res, str):
                log(f"search refused: {q}: {res[:80]}")
                continue
            for item in res or []:
                hit = SR.board_url_slug(item.get("href") or item.get("url") or "")
                if not hit or (hit[0], hit[1].lower()) in known:
                    continue
                if hit[1].lower() in {str(x).lower() for x in cfg.get("discover_skip") or []}:
                    continue              # aggregators that repost others' roles and hide the employer
                known.add((hit[0], hit[1].lower()))
                try:
                    roles = SR.READERS[hit[0]](hit[1])
                except Exception as e:
                    log(f"discovered {hit[0]} {hit[1]} doesn't answer: {e}")
                    continue
                company = next((r["company"] for r in roles if r.get("company") and r["company"] != hit[1]),
                               hit[1])
                c.execute("INSERT OR IGNORE INTO boards (ats, slug, company, source, query, added, last_ok, "
                          "last_count) VALUES (?,?,?,?,?,?,?,?)", (hit[0], hit[1], company, "discovered", q,
                                                                   S.now_iso(), S.now_iso(), len(roles)))
                c.commit()
                added += 1
    return added


def read_board(b, terms, cfg, c=None, browser=None, browser_links=None, log=print):
    extra = json.loads(b["extra"] or "{}")
    if b["ats"] == "page":
        from skills.job_search import pages as PG
        return PG.read(b, extra, terms, cfg, c, browser=browser, browser_links=browser_links, log=log)
    if b["ats"] == "workday":
        if not (extra.get("host") and extra.get("site")):
            raise net.NetError("workday board needs host and site")
        return SR.workday(b["slug"], b["company"], extra["host"], extra["site"], terms,
                          pages=int(cfg["caps"].get("workday_pages", 5)))
    return SR.READERS[b["ats"]](b["slug"], b["company"])


# ─── the pool ─────────────────────────────────────────────────────────────────

COLS = ("ats", "board", "ext_id", "url", "title", "company", "location", "loc_kind", "city", "state", "country",
        "employment", "pay_min", "pay_max", "pay_src", "posted", "description")


def upsert(c, p, now):
    """Store one posting; (id, is_new). A copy of an open posting already in the pool (same company,
    title and kind, another board/URL) is folded into it."""
    key = f"{p['ats']}:{p['board']}:{p['ext_id']}"
    dk = p.get("dedupe") or SR.dedupe_key(p["company"], p["title"], p["loc_kind"])
    row = c.execute("SELECT id, description FROM postings WHERE key=?", (key,)).fetchone()
    if row is None:
        dup = c.execute("SELECT id, also FROM postings WHERE dedupe=? AND closed IS NULL AND key!=?",
                        (dk, key)).fetchone()
        if dup is not None:
            also = json.loads(dup["also"] or "[]")
            if p["url"] not in also:
                also.append(p["url"])
            c.execute("UPDATE postings SET last_seen=?, also=? WHERE id=?", (now, json.dumps(also[-10:]),
                                                                            dup["id"]))
            return dup["id"], False
        vals = [p.get(k) if k != "description" else (p.get("description") or "") for k in COLS]
        cur = c.execute(f"INSERT INTO postings ({', '.join(COLS)}, key, first_seen, last_seen, dedupe) "
                        f"VALUES ({', '.join('?' * len(COLS))}, ?, ?, ?, ?)", vals + [key, now, now, dk])
        return cur.lastrowid, True
    sets = {"last_seen": now, "closed": None, "title": p["title"], "location": p["location"],
            "loc_kind": p["loc_kind"], "city": p["city"], "state": p["state"], "country": p["country"]}
    if p.get("description"):
        sets["description"] = p["description"]
    if p.get("pay_min") or p.get("pay_max"):
        sets.update(pay_min=p["pay_min"], pay_max=p["pay_max"], pay_src=p["pay_src"])
    if p.get("posted"):
        sets["posted"] = p["posted"]
    c.execute(f"UPDATE postings SET {', '.join(k + '=?' for k in sets)} WHERE id=?",
              list(sets.values()) + [row["id"]])
    return row["id"], False


def row_dict(r, extra=None):
    d = dict(r)
    d.update(extra or {})
    return d


def apply_detail(c, pid, p, det):
    p["description"] = det.get("description") or p.get("description") or ""
    if det.get("pay"):
        p["pay_min"], p["pay_max"] = det["pay"]
        p["pay_src"] = det.get("pay_src") or "description"
    if det.get("also_locations"):
        p["also_locations"] = det["also_locations"]
    if det.get("location") and p["ats"] == "workday":
        fresh = SR.make("workday", p["board"], p["ext_id"], p["url"], p["title"], p["company"], det["location"],
                        hint=det.get("hint") or "", also_locations=det.get("also_locations") or ())
        for k in ("location", "loc_kind", "city", "state", "country"):
            p[k] = fresh[k]
        if det.get("employment"):
            p["employment"] = det["employment"]
    c.execute("UPDATE postings SET description=?, pay_min=?, pay_max=?, pay_src=?, location=?, loc_kind=?, "
              "city=?, state=?, country=?, employment=? WHERE id=?",
              (p["description"], p.get("pay_min"), p.get("pay_max"), p.get("pay_src") or "", p["location"],
               p["loc_kind"], p["city"], p["state"], p["country"], p.get("employment") or "", pid))


# ─── one run ──────────────────────────────────────────────────────────────────

CLOCK = time.monotonic    # tests replace


def _lock_path(path=None):
    return os.path.join(os.path.dirname(path or S.db_path()), "job_search_run.lock")


def _take_lock(path=None):
    """An open, flock'ed file (one run at a time, across the weekly script and Chip's own process: Workday's
    pacing is per process), or None when another run holds it."""
    import fcntl
    f = open(_lock_path(path), "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    f.seek(0)
    f.truncate()
    f.write(S.now_iso())
    f.flush()
    return f


def busy(path=None):
    """When another run started ('' when none is going)."""
    f = _take_lock(path)
    if f is not None:
        f.close()
        return ""
    try:
        with open(_lock_path(path)) as g:
            return (g.read().strip() or "earlier")[:16].replace("T", " ")
    except OSError:
        return "earlier"


def run(kind="weekly", path=None, cfg=None, log=print, dry=False, only_source=None, today=None, only_person=None,
        browser=None, browser_links=None):
    """Returns the run's counts. dry: the same work, but no digest rows (nothing is sent). only_person: one
    person's searches only (an on-demand run: no digest row, no health message, nothing closed, since boards
    were searched with that person's words only). browser / browser_links: fn(url) -> page text / {url, links},
    only inside Chip's process (career pages built by JavaScript; a run without them leaves those for later)."""
    cfg = cfg or config()
    lock = _take_lock(path)
    if lock is None:
        log(f"another job-search run is going (started {busy(path) or 'earlier'}); not started")
        return {"note": "another run is going", "busy_since": busy(path), "cost": 0.0}
    c = S.connect(path)
    started = S.now_iso()
    rid = c.execute("INSERT INTO runs (kind, started, note) VALUES (?,?,?)",
                    (kind, started, "dry run" if dry else (f"for {only_person}" if only_person else ""))).lastrowid
    c.commit()
    counts = {"boards": 0, "boards_failed": 0, "gathered": 0, "new": 0, "detail_read": 0, "scored": 0,
              "run_id": rid}
    cost = 0.0
    try:
        pl = plans(c, "daily" if kind == "daily" else None)
        if only_person:
            pl = [x for x in pl if x[0] == only_person]
        if not pl:
            log("no one has a job profile with role words or a saved search yet")
            counts["note"] = "no searches"
            return counts
        terms = all_terms(pl)
        dumped = S.prune_seen(c, cfg.get("seen_days", 90))
        if dumped:
            log(f"already-seen list: {dumped} entries older than {cfg.get('seen_days', 90)} days dropped")
        seed_boards(c, cfg)
        if cfg["sources"].get("discovery") and not only_source:
            n = discover(c, cfg, terms, log)
            counts["boards_discovered"] = n
            log(f"discovery: {n} new boards")
        now = S.now_iso()
        seen_ids = {}
        failed_ats = {}
        q = "SELECT * FROM boards WHERE status='on'"
        args = []
        if only_source:
            q += " AND ats=?"
            args.append(only_source)
        # Workday last (slowest, paced as one host); past the gather budget the rest wait for the next run,
        # so the run always gets to filtering, scoring and the digest inside the job's timeout.
        deadline = CLOCK() + float(cfg["caps"].get("gather_seconds", 1200))
        for b in c.execute(q + " ORDER BY ats='workday', last_ok IS NOT NULL, last_ok, id", args).fetchall():
            if not cfg["sources"].get(b["ats"], True):
                continue
            if CLOCK() > deadline:
                counts["boards_skipped"] = counts.get("boards_skipped", 0) + 1
                continue
            counts["boards"] += 1
            try:
                roles = read_board(b, terms, cfg, c, browser, browser_links, log)
            except Exception as e:
                if type(e).__name__ == "NeedsBrowser":      # a JS-built career page, outside Chip's process
                    counts["boards_browser"] = counts.get("boards_browser", 0) + 1
                    log(f"board {b['ats']} {b['slug'][:60]} waits for the browser: {e}")
                    continue
                counts["boards_failed"] += 1
                failed_ats[b["ats"]] = failed_ats.get(b["ats"], 0) + 1
                fails = b["fails"] + 1
                off = (fails >= 3 and "404" in str(e)) or str(e).startswith("robots:")
                c.execute("UPDATE boards SET fails=?, last_error=?, status=? WHERE id=?",
                          (fails, str(e)[:200], "off" if off else "on", b["id"]))
                c.commit()
                log(f"board {b['ats']} {b['slug']} failed: {e}")
                continue
            partial = roles[0].pop("_partial", None) if roles else None
            if partial:
                counts["boards_partial"] = counts.get("boards_partial", 0) + 1
                log(f"board {b['ats']} {b['slug']} partly read ({partial})")
            for p in roles:
                pid, new = upsert(c, p, now)
                seen_ids[pid] = p
                counts["new"] += int(new)
            counts["gathered"] += len(roles)
            c.execute("UPDATE boards SET last_ok=?, last_count=?, fails=0, last_error=NULL WHERE id=?",
                      (now, len(roles), b["id"]))
            # roles gone from a board that answered in full: closed after close_after_days
            if not partial and not only_person and b["ats"] != "page":    # a page lists only its first results
                cutoff = (datetime.now() - timedelta(days=int(cfg.get("close_after_days", 13)))).isoformat(
                    timespec="seconds")
                c.execute("UPDATE postings SET closed=? WHERE ats=? AND board=? AND closed IS NULL AND last_seen<?",
                          (now, b["ats"], b["slug"], cutoff))
            c.commit()
        log(f"gathered {counts['gathered']} roles from {counts['boards']} boards ({counts['new']} new, "
            f"{counts['boards_failed']} boards failed)")
        if counts.get("boards_skipped"):
            log(f"gather budget reached: {counts['boards_skipped']} boards wait for the next run")
        if cfg["sources"].get("mail", True) and cfg.get("mail_sources") and not only_source:
            from skills.job_search import mail as ML
            got = ML.gather(c, cfg, counts, log)
            for p in got:
                pid, new = upsert(c, p, now)
                seen_ids[pid] = p
                counts["new"] += int(new)
            c.commit()
            counts["mail_roles"] = len(got)
            log(f"alert mail: {counts.get('mail_messages', 0)} new emails, {len(got)} roles")
        # Roles from alert mail are read once, by whichever run comes first; every run checks the last
        # mail_keep_days of them, so one person's on-demand run never hides them from another person (matches
        # and the already-seen list keep anyone from scoring one twice). Then they age out.
        keep = (datetime.now() - timedelta(days=int(cfg.get("mail_keep_days", 30)))).isoformat(timespec="seconds")
        for r in c.execute("SELECT * FROM postings WHERE ats='mail' AND closed IS NULL AND last_seen>=?", (keep,)):
            seen_ids.setdefault(r["id"], dict(r))
        c.execute("UPDATE postings SET closed=? WHERE ats='mail' AND closed IS NULL AND last_seen<?", (now, keep))
        # A career page shows only its first results, so a role that drops off it isn't closed: page roles age out
        # page_keep_days after they were last listed (any run, on-demand included).
        page_keep = (datetime.now() - timedelta(days=int(cfg.get("page_keep_days", 30)))).isoformat(timespec="seconds")
        c.execute("UPDATE postings SET closed=? WHERE ats='page' AND closed IS NULL AND last_seen<?", (now, page_keep))
        sent_keep = (datetime.now() - timedelta(days=60)).isoformat(timespec="seconds")
        c.execute("UPDATE postings SET closed=? WHERE ats IN ('link','pasted') AND closed IS NULL AND last_seen<?",
                  (now, sent_keep))
        c.commit()
        cost += evaluate(c, rid, pl, seen_ids, cfg, counts, log, today=today)
        if not dry and not only_person:
            for person in sorted({p for p, _ in pl}):
                make_digest(c, rid, person, cfg, log)
        health = health_line(counts, failed_ats)
        if health:
            log(health)
            counts["health"] = health
            if not dry and not only_person:
                admin_health(c, rid, health)
        return counts
    finally:
        c.execute("UPDATE runs SET finished=?, counts=?, cost=? WHERE id=?",
                  (S.now_iso(), json.dumps({k: v for k, v in counts.items() if k != "run_id"}), round(cost, 4),
                   rid))
        c.commit()
        counts["cost"] = round(cost, 2)
        c.close()
        lock.close()


def evaluate(c, rid, pl, seen_ids, cfg, counts, log, today=None):
    caps = cfg["caps"]
    cost = 0.0
    by_person = {}
    for person, srch in pl:
        by_person.setdefault(person, []).append(srch)
    for person, srchs in by_person.items():
        # each person gets their own page budget and time (a page one person read is already read for the next)
        detail_budget = int(caps.get("detail_fetch", 300))
        detail_deadline = CLOCK() + float(caps.get("detail_seconds", 600))
        matched = {r[0] for r in c.execute("SELECT posting_id FROM matches WHERE person=?", (person,))}
        skipped = set()
        to_score = {}
        drops = {}
        for srch in srchs:
            eff = S.effective(c, person, srch) if srch["id"] else S.profile(c, person)[0]
            terms = json.loads(srch["terms"])
            for pid, raw in seen_ids.items():
                if pid in matched or pid in to_score or pid in skipped:
                    continue
                r = c.execute("SELECT * FROM postings WHERE id=?", (pid,)).fetchone()
                if S.seen_hit(c, person, r) is not None:       # a repost of a role already scored or turned down
                    skipped.add(pid)
                    counts["already_seen"] = counts.get("already_seen", 0) + 1
                    continue
                p = row_dict(r, {"needs_detail": raw.get("needs_detail"), "matched_term": raw.get("matched_term"),
                                 "also_locations": raw.get("also_locations") or [], "_detail": raw.get("_detail")})
                why = FL.check(p, eff, terms, stage="list", today=today)
                if why:
                    drops.setdefault(pid, (srch["id"], why))
                    continue
                if p.get("needs_detail") and not r["description"]:
                    if detail_budget <= 0 or CLOCK() > detail_deadline:
                        drops.setdefault(pid, (srch["id"], "not read: this run's page budget ran out"))
                        continue
                    reader = SR.DETAIL.get(p["ats"])
                    if reader:
                        try:
                            det = reader(p)
                            detail_budget -= 1
                            counts["detail_read"] += 1
                            apply_detail(c, pid, p, det)
                            c.commit()        # never hold the write lock across the next page read
                        except Exception as e:
                            log(f"detail {p['url'][:80]} failed: {e}")
                why = FL.check(p, eff, terms, stage="full", today=today)
                if why:
                    drops.setdefault(pid, (srch["id"], why))
                    continue
                drops.pop(pid, None)
                to_score[pid] = (srch, eff, p)
        for pid, (sid, why) in drops.items():
            if pid not in to_score:
                c.execute("INSERT OR REPLACE INTO drops (run_id, person, search_id, posting_id, reason) "
                          "VALUES (?,?,?,?,?)", (rid, person, sid, pid, why))
        c.commit()
        cap = int(caps.get("score_per_person", 80))
        # under the cap, the most relevant first: a role word in the title beats one only in the
        # description, then the newest (27 Dec dry run: newest-first left 130 unscored, title hits among them)
        def rank(kv):
            srch, eff, p = kv[1]
            hit = bool(FL.term_hits(p.get("title"), json.loads(srch["terms"])))
            return (hit, p.get("posted") or (p.get("first_seen") or "")[:10])
        items = sorted(to_score.items(), key=rank, reverse=True)
        over = items[cap:]
        items = items[:cap]
        for pid, (srch, eff, p) in over:
            c.execute("INSERT OR REPLACE INTO drops (run_id, person, search_id, posting_id, reason) VALUES "
                      "(?,?,?,?,?)", (rid, person, srch["id"], pid, f"not scored: over this run's cap of {cap}"))
        c.commit()                    # the cap's drops, before the model calls
        if not items:
            log(f"{person}: nothing new passed the filters ({len(drops)} dropped)")
            continue
        verdicts = SC.recent_verdicts(c, person)
        groups = {}
        for pid, (srch, eff, p) in items:
            groups.setdefault(srch["id"], (eff, []))[1].append((pid, srch, p))
        for sid, (eff, lst) in groups.items():
            system = SC.system_prompt(eff, verdicts)
            res, spent = SC.score_many(system, [c.execute("SELECT * FROM postings WHERE id=?",
                                                          (pid,)).fetchone() for pid, _, _ in lst])
            cost += spent
            for (pid, srch, p), (prow, d, err) in zip(lst, res):
                if d is None:
                    log(f"score failed for #{pid}: {err}")
                    continue
                counts["scored"] += 1
                c.execute("INSERT OR IGNORE INTO matches (person, posting_id, search_id, run_id, score, fit, comp, "
                          "state, first_matched) VALUES (?,?,?,?,?,?,?,?,?)",
                          (person, pid, srch["id"], rid, d["score"], json.dumps(d), SC.comp_note(prow, eff), "new",
                           S.now_iso()))
                S.mark_seen(c, person, prow, f"scored {d['score']}")
            c.commit()
        log(f"{person}: {len(items)} scored, {len(drops)} dropped")
    return cost


# ─── one role a person sent, and a run on their ask ───────────────────────────

HOW = {"api": "read through the board's API", "page": "read from the page", "browser": "read in the browser",
       "pasted": "from your text", "mail": "from an alert email"}


def _person_plans(c, person, data):
    pl = [srch for who, srch in plans(c) if who == person]
    return pl or [{"id": 0, "name": "your profile", "terms": json.dumps(data.get("title_terms") or []),
                   "overrides": "{}", "cadence": "weekly", "status": "on"}]


def add_for(c, person, p, cfg=None, how="", today=None):
    """A role the person sent: into the pool, checked against their filters (noted, not applied: they asked
    for it), scored, marked shown, and put on their already-seen list. (reply, cost)."""
    from skills.job_search.tools import card
    cfg = cfg or config()
    pid, _ = upsert(c, p, S.now_iso())
    c.commit()
    r = c.execute("SELECT * FROM postings WHERE id=?", (pid,)).fetchone()
    head = f"Added #{pid} ({HOW.get(how, how)})." if how else f"Added #{pid}."
    m = c.execute("SELECT * FROM matches WHERE person=? AND posting_id=?", (person, pid)).fetchone()
    if m is not None:
        return f"#{pid} was already scored for you on {m['first_matched'][:10]}:\n" + card(r, m), 0.0
    data, ver = S.profile(c, person)
    if not ver:
        return (f"{head}\n{card(r)}\nNot scored: you have no job profile yet (ask for your job profile form)."), 0.0
    chosen, first_why, fallback = None, "", None
    for srch in _person_plans(c, person, data):
        eff = S.effective(c, person, srch) if srch["id"] else data
        why = FL.check(row_dict(r, {"also_locations": p.get("also_locations") or []}), eff,
                       json.loads(srch["terms"]), stage="full", today=today)
        if not why:
            chosen = (srch, eff)
            break
        if not first_why:
            first_why, fallback = why, (srch, eff)
    srch, eff = chosen or fallback
    notes = []
    if chosen is None:
        notes.append(f"Your filters would have left it out ({first_why}); scored anyway because you sent it.")
    elif srch["id"]:
        notes.append(f"It passes your filters (search: {srch['name']}).")
    else:
        notes.append("It passes your filters.")
    prior = S.seen_hit(c, person, r)
    if prior is not None:
        notes.append(f"You've seen a role like it before ({prior['why']}, {prior['added'][:10]}).")
    res, cost = SC.score_many(SC.system_prompt(eff, SC.recent_verdicts(c, person)), [r])
    prow, d, err = res[0]
    if d is None:
        return f"{head}\n{card(r)}\nNot scored: {err}.", cost
    now = S.now_iso()
    c.execute("INSERT OR IGNORE INTO matches (person, posting_id, search_id, run_id, score, fit, comp, state, "
              "first_matched, sent) VALUES (?,?,?,?,?,?,?,?,?,?)",
              (person, pid, srch["id"], None, d["score"], json.dumps(d), SC.comp_note(prow, eff), "sent", now, now))
    S.mark_seen(c, person, prow, f"added by you, scored {d['score']}")
    c.commit()
    m = c.execute("SELECT * FROM matches WHERE person=? AND posting_id=?", (person, pid)).fetchone()
    return "\n".join([head, card(r, m)] + notes), cost


def ondemand(owner, browser=None, path=None, cfg=None, browser_links=None):
    """A run for one person, on their ask (the job_search worker). (text for Chip's result turn, cost)."""
    person = S.person_of(owner)
    if not person:
        return "", 0.0
    cfg = cfg or config()
    od = cfg.get("ondemand") or {}
    cfg["caps"].update({"gather_seconds": od.get("gather_seconds", 600),
                        "detail_seconds": od.get("detail_seconds", 300),
                        "score_per_person": od.get("score_per_person", 40)})
    lines = []
    counts = run(kind="ondemand", path=path, cfg=cfg, log=lines.append, only_person=person, browser=browser,
                 browser_links=browser_links)
    if counts.get("note") == "another run is going":
        return (f"JOB SEARCH RUN for {person}: not started, another run has been going since "
                f"{counts.get('busy_since') or 'earlier'}. Tell them it'll be ready after that one; they can ask "
                f"again then."), 0.0
    if counts.get("note") == "no searches":
        return (f"JOB SEARCH RUN for {person}: nothing to search with. Their profile has no role words and they "
                f"have no saved search; offer to set one up."), 0.0
    c = S.connect(path)
    try:
        rows = c.execute("SELECT p.*, m.score AS m_score FROM matches m JOIN postings p ON p.id=m.posting_id "
                         "WHERE m.person=? AND m.run_id=? AND m.state='new' ORDER BY m.score DESC",
                         (person, counts["run_id"])).fetchall()
        thr, nm = int(cfg.get("threshold", 70)), int(cfg.get("near_miss_min", 55))
        top = [r for r in rows if r["m_score"] >= thr][:int(cfg.get("top", 5))]
        near = [r for r in rows if nm <= r["m_score"] < thr][:int(cfg.get("near_misses", 3))]
        out = [f"JOB SEARCH RUN for {person} (on their ask): {counts.get('gathered', 0)} roles read from "
               f"{counts.get('boards', 0)} boards ({counts.get('new', 0)} new to the pool); "
               f"{counts.get('scored', 0)} scored for them, {counts.get('already_seen', 0)} skipped as already "
               f"seen."]
        if top:
            out.append(f"Scored {thr}+:")
        for r in top:
            m = c.execute("SELECT * FROM matches WHERE person=? AND posting_id=?", (person, r["id"])).fetchone()
            out.append(_short(r, m))
        if near:
            out.append("Near misses:")
            for r in near:
                m = c.execute("SELECT * FROM matches WHERE person=? AND posting_id=?", (person, r["id"])).fetchone()
                out.append(_short(r, m))
        if not top and not near:
            out.append(f"Nothing new scored {nm} or more.")
        if counts.get("boards_skipped"):
            out.append(f"{counts['boards_skipped']} boards weren't reached in this run's time and wait for the next.")
        if counts.get("health"):
            out.append(counts["health"])
        out.append("Tell them in one short message (they can ask 'show N' or 'why N', or give a verdict). Never "
                   "apply for them or contact anyone.")
        shown = [r["id"] for r in top + near]
        for pid in shown:              # shown now: the weekly digest won't repeat them
            c.execute("UPDATE matches SET state='sent', sent=? WHERE person=? AND posting_id=? AND state='new'",
                      (S.now_iso(), person, pid))
        c.commit()
        return "\n".join(out), float(counts.get("cost") or 0.0)
    finally:
        c.close()


# ─── digests ──────────────────────────────────────────────────────────────────

def _short(r, m):
    fit = json.loads(m["fit"] or "{}")
    from skills.job_search.tools import pay_text, where_text
    out = [f"#{r['id']} {r['company']} — {r['title']}", f"   {where_text(r)}; {pay_text(r)}",
           f"   Fits: {fit.get('fit', '')}"]
    gap = fit.get("gap") or ("; ".join(fit.get("unknowns") or [])[:160])
    if gap:
        out.append(f"   Gap: {gap}")
    if fit.get("red_flags"):
        out.append(f"   Flags: {'; '.join(fit['red_flags'][:3])}")
    if r["url"]:
        out.append(f"   {r['url']}")
    return "\n".join(out)


def verdict_form(person_phone, rows):
    qs = []
    for r in rows:
        qs.append({"key": f"v_{r['id']}", "type": "single", "label": f"#{r['id']} {r['company']} — {r['title']}"[:290],
                   "options": ["Apply", "Maybe", "No"]})
        qs.append({"key": f"w_{r['id']}", "type": "text", "label": f"Why (#{r['id']}, optional)"})
    from skills import forms
    fid, token, exp = forms.create(person_phone, {"title": "This week's roles",
                                                  "intro": "Your call on each. The why teaches the scoring.",
                                                  "questions": qs}, purpose="job_verdicts", hours=168)
    return forms.url(token), exp


def admin_person():
    try:
        from chip_config import ADMIN_PHONE
        return S.person_of(ADMIN_PHONE)
    except Exception:
        return ""


def health_line(counts, failed_ats):
    """One line on board coverage for the admin, '' when every board answered."""
    parts = []
    if counts.get("boards_failed"):
        parts.append(f"{counts['boards_failed']} of {counts['boards']} boards failed ("
                     + ", ".join(f"{k} {v}" for k, v in sorted(failed_ats.items())) + ")")
    if counts.get("boards_partial"):
        parts.append(f"{counts['boards_partial']} read in part")
    if counts.get("boards_skipped"):
        parts.append(f"{counts['boards_skipped']} left for the next run (time budget)")
    if counts.get("boards_browser"):
        parts.append(f"{counts['boards_browser']} career page(s) need the browser (read on an on-demand run)")
    if counts.get("mail_failed"):
        parts.append(f"alert mail unread ({counts['mail_failed']} source(s): Gmail failed)")
    if counts.get("mail_empty"):
        parts.append(f"{counts['mail_empty']} alert email(s) gave no roles (a format change?)")
    return ("Job search health: " + "; ".join(parts) + ".") if parts else ""


def admin_health(c, rid, health):
    """The health line rides on the admin's own digest this run, else goes to the nightly digest."""
    row = c.execute("SELECT id, text FROM digests WHERE run_id=? AND person=? AND claimed IS NULL",
                    (rid, admin_person())).fetchone()
    if row is not None:
        c.execute("UPDATE digests SET text=? WHERE id=?", (row["text"] + "\n" + health, row["id"]))
        c.commit()
        return
    try:
        from skills import outbox
        outbox.notify("job_search", health, urgent=False, source="job_search")
    except Exception:
        pass


def make_digest(c, rid, person, cfg, log):
    thr, near = int(cfg.get("threshold", 70)), int(cfg.get("near_miss_min", 55))
    rows = c.execute("SELECT p.*, m.score AS m_score, m.fit AS m_fit FROM matches m JOIN postings p ON "
                     "p.id=m.posting_id WHERE m.person=? AND m.state='new' AND p.closed IS NULL ORDER BY "
                     "m.score DESC", (person,)).fetchall()
    top = [r for r in rows if r["m_score"] >= thr][:int(cfg.get("top", 5))]
    misses = [r for r in rows if near <= r["m_score"] < thr][:int(cfg.get("near_misses", 3))]
    if not top and not misses:
        log(f"{person}: no new matches; no digest")
        if person == admin_person():        # another person's empty week is theirs, not the admin's digest
            try:
                from skills import outbox
                outbox.notify("job_search", "Job search ran: nothing new cleared your profile this week.",
                              urgent=False, source="job_search")
            except Exception:
                pass
        return None
    lines = [f"Job search: {len(top)} new match{'es' if len(top) != 1 else ''} this week." if top else
             "Job search: no strong new matches this week; the closest:"]
    for r in top:
        m = c.execute("SELECT * FROM matches WHERE person=? AND posting_id=?", (person, r["id"])).fetchone()
        lines.append(_short(r, m))
    if misses:
        lines.append("Near misses:")
        for r in misses:
            fit = json.loads(r["m_fit"] or "{}")
            lines.append(f"#{r['id']} {r['company']} — {r['title']}: {fit.get('gap') or fit.get('fit', '')}"[:220])
    phone = None
    try:
        from chip_config import phone_by_name
        phone = phone_by_name(person)
    except Exception:
        pass
    shown = top + misses
    if phone:
        try:
            link, exp = verdict_form(phone, shown)
            lines.append(f"Your verdicts (apply / maybe / no): {link}")
        except Exception as e:
            log(f"verdict form not made: {e}")
    text = "\n".join(lines)
    if len(text) > 2600:
        text = text[:2550].rsplit("\n", 1)[0] + "\n(more: ask me for the rest)"
    c.execute("INSERT INTO digests (person, run_id, text, posting_ids, created) VALUES (?,?,?,?,?)",
              (person, rid, text, json.dumps([r["id"] for r in shown]), S.now_iso()))
    c.commit()
    log(f"{person}: digest of {len(top)} + {len(misses)} near misses waiting for the beat")
    return text


def deliver_due(path=None):
    """For the coordinator's beat: [(phone, text, digest id)] newly claimed (claimed before the send, so a
    refused send never repeats)."""
    c = S.connect(path)
    out = []
    try:
        for d in c.execute("SELECT * FROM digests WHERE claimed IS NULL ORDER BY id").fetchall():
            cur = c.execute("UPDATE digests SET claimed=? WHERE id=? AND claimed IS NULL", (S.now_iso(), d["id"]))
            c.commit()
            if cur.rowcount != 1:
                continue
            try:
                from chip_config import phone_by_name
                phone = phone_by_name(d["person"])
            except Exception:
                phone = None
            if not phone:
                c.execute("UPDATE digests SET outcome='no phone' WHERE id=?", (d["id"],))
                c.commit()
                continue
            out.append((phone, d["text"], d["id"]))
    finally:
        c.close()
    return out


def mark_sent(digest_id, ok, path=None):
    c = S.connect(path)
    try:
        d = c.execute("SELECT * FROM digests WHERE id=?", (digest_id,)).fetchone()
        c.execute("UPDATE digests SET sent=?, outcome=? WHERE id=?", (S.now_iso(), "sent" if ok else "not sent",
                                                                     digest_id))
        if ok and d is not None:
            for pid in json.loads(d["posting_ids"] or "[]"):
                c.execute("UPDATE matches SET state='sent', sent=? WHERE person=? AND posting_id=? AND state='new'",
                          (S.now_iso(), d["person"], pid))
        c.commit()
    finally:
        c.close()
