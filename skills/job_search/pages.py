"""
skills/job_search/pages.py — career pages with no public API (boards of ats "page", 27 Dec 2026)
================================================================================================
A page board is {url, company}: the company's own job-search page. Each run:
1. robots.txt for the page (robots.py, the catch-all and AI-agent groups); a refusal switches the board off.
2. Its links: first the page as served (net, paced), else Chip's browser when the run is inside Chip's process
   (a JS-built page). A run outside Chip (the weekly script) never opens the browser: a page that needs it
   waits for an on-demand run (NeedsBrowser), and nothing of that board is closed.
3. Posting links: a board link (Greenhouse, Lever, Ashby, Workday) is read through that board's API; other
   links on the page's own site whose path looks like one posting. Roles already in the pool are only marked
   seen again; at most page_posts (10) new ones a site a run are opened, title hits on the role words first,
   each after its own robots check, read as text (the browser when the plain page is a shell: short, or without the title the listing gave) and its fields
   read by the model like a shared link (links.from_text). The rest wait for the next run.
Never logs in, never clicks or types (the browser's links op only reads).
"""
import hashlib
import html as _html
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from skills.job_search import filters as FL, links as LK, net, robots, store as S


class NeedsBrowser(RuntimeError):
    pass


# One posting's page: a job-ish path segment AND an id (3+ digits, or an R123-style requisition number). Career
# sites' own nav pages (/careers/pages/faqs, /careers/my-profile/sign-in) have the segment but no id (27 Dec: a
# live career-site page's nav links all passed the segment-only test).
JOB_PATH = re.compile(r"/(jobs?|careers?|positions?|openings?|requisitions?|vacanc(y|ies)|postings?|roles?|"
                      r"jobdetail\w*)(/|$)", re.I)
JOB_ID = re.compile(r"(\d{3,}|\b[A-Z]{0,3}R[-_]?\d{3,}\b)")
NOT_POSTING = re.compile(r"/(sign-?in|login|my-?profile|pages?|search|saved|alerts?|talent-?community)(/|$)", re.I)
NAV_TEXT = re.compile(r"^(search|view|see|show|browse|all|apply|sign|log|join|saved|next|previous|prev|more|back|"
                      r"home|careers?|jobs?|menu|filter|clear|reset|talent|privacy|cookie|benefits|teams?|locations?|"
                      r"students?|life at|our )\b", re.I)


# The search that listed a posting rides on its link (e.g. /job/123456/?keyword=widgets). It never
# identifies the posting, so it is dropped: one role reached from two searches is one key.
SEARCH_PARAMS = re.compile(r"^(keywords?|q|query|search|searchtext|text|term|location|loc|lat|lng|radius|page|"
                           r"sort(by)?|mode|lastselectedfacet|selectedfacets?)$", re.I)


def posting_url(href):
    x = urlsplit(href)
    q = [(k, v) for k, v in parse_qsl(x.query, keep_blank_values=True) if not SEARCH_PARAMS.match(k)]
    return urlunsplit((x.scheme, x.netloc, x.path, urlencode(q), ""))


def _norm_host(h):
    return h.lower().split(":")[0].removeprefix("www.")


def page_links(html, base):
    """[(absolute href, text)] from served HTML."""
    out = []
    for a in re.finditer(r"<a\b[^>]*?href=[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", html, re.S | re.I):
        href = urljoin(base, _html.unescape(a.group(1)))
        text = " ".join(_html.unescape(re.sub(r"<[^>]+>", " ", a.group(2))).split())[:160]
        out.append((href, text))
    return out


def posting_links(links, base, c=None):
    """(board refs, [(url, text)] page postings) among a page's links."""
    site = _norm_host(urlsplit(base).netloc)
    refs, posts, seen = {}, [], set()
    for href, text in links:
        ref = LK.posting_ref(href, c)
        if ref is not None:
            refs.setdefault(str(sorted(ref.items())), ref)
            continue
        x = urlsplit(href)
        host = _norm_host(x.netloc)
        if x.scheme not in ("http", "https") or not (host == site or host.endswith("." + site)
                                                     or site.endswith("." + host)):
            continue
        if (not JOB_PATH.search(x.path) or not JOB_ID.search(x.path + "?" + x.query) or NOT_POSTING.search(x.path)
                or len(text) < 4 or NAV_TEXT.match(text) or text.isdigit()):
            continue
        href = posting_url(href)
        key = S.norm_url(href)
        if key in seen:
            continue
        seen.add(key)
        posts.append((href, text))
    return list(refs.values()), posts


RETRY_DAYS = 7


def _opened(c, key, outcome):
    c.execute("INSERT OR REPLACE INTO page_opened (key, outcome, at) VALUES (?,?,?)",
              (key, outcome, S.now_iso()))
    c.commit()                # never hold the write lock across the next page read


def _ext(url):
    return hashlib.sha1(S.norm_url(url).encode()).hexdigest()[:16]


def read(b, extra, terms, cfg, c, browser=None, browser_links=None, log=print):
    """The board's postings (dicts for run.upsert). Raises net.NetError (failed), NeedsBrowser (waits)."""
    url = extra.get("url") or ""
    ok, why = robots.check(url, cfg.get("robots_agents") or None)
    if not ok:
        raise net.NetError(f"robots: {why}")
    links, final = [], url
    try:
        links = page_links(net.get_text(url), url)
    except net.NetError as e:
        log(f"page {b['slug'][:60]}: as served: {e}")
    refs, posts = posting_links(links, final, c)
    if not refs and not posts:
        if browser_links is None:
            raise NeedsBrowser("its job links only appear in a browser; read on an on-demand run")
        got = browser_links(url)
        final = got.get("url") or url
        refs, posts = posting_links([(h, t) for h, t in got.get("links") or []], final, c)
    out = []
    for ref in refs[:int(cfg["caps"].get("page_refs", 40))]:
        try:
            out.append(LK.read_ref(ref, c))
        except (LK.LinkError, net.NetError) as e:
            log(f"page {b['slug'][:60]}: board link {ref.get('ats')} unread: {e}")
    # page_opened: every posting page opened, with what came of it. One that read but has no row of its own was
    # folded into the same role from another board; one that didn't read is tried again after RETRY_DAYS. Neither
    # is opened on every run (a browser load and a model call each).
    retry = (datetime.now() - timedelta(days=RETRY_DAYS)).isoformat(timespec="seconds")
    known, new, skipped = [], [], 0
    for href, text in posts:
        key = f"page:{b['slug']}:{_ext(href)}"
        r = c.execute("SELECT * FROM postings WHERE key=?", (key,)).fetchone()
        if r is None:
            o = c.execute("SELECT outcome, at FROM page_opened WHERE key=?", (key,)).fetchone()
            if o is not None and (o["outcome"] == "read" or o["at"] >= retry):
                skipped += 1
                continue
        (known if r is not None else new).append((href, text, r))
    for href, text, r in known:               # already in the pool: seen again, nothing opened
        d = dict(r)
        d["needs_detail"] = False
        out.append(d)
    new.sort(key=lambda x: bool(FL.term_hits(x[1], terms)), reverse=True)
    limit = int(cfg["caps"].get("page_posts", 10))
    for href, text, _ in new[:limit]:
        ext = _ext(href)
        try:
            p, how = LK.read_url(href, cfg, browser, expect=text)
        except LK.LinkError as e:
            log(f"page {b['slug'][:60]}: {href[:80]} not read: {e}")
            _opened(c, f"page:{b['slug']}:{ext}", f"not read: {e}"[:200])
            continue
        _opened(c, f"page:{b['slug']}:{ext}", "read")
        p.update(ats="page", board=b["slug"], ext_id=ext)
        if p["company"] == "company not stated":
            p["company"] = b["company"] or p["company"]
        p.pop("dedupe", None)
        out.append(p)
    if skipped:
        log(f"page {b['slug'][:60]}: {skipped} posting(s) opened before and not kept (folded or unread) skipped")
    if len(new) > limit:
        log(f"page {b['slug'][:60]}: {len(new) - limit} new postings wait for the next run (limit {limit})")
    return out
