"""
skills/job_search/robots.py — robots.txt, read before any page that isn't a board's published API (27 Dec 2026)
================================================================================================================
Used before a career page, a posting page someone shares, or a page a resume is tailored to. The boards'
documented JSON APIs (Ashby posting-api, Greenhouse boards-api, Lever api, a Workday site's own search) are
published for programs and are not checked here; their posting PAGES are (jobs.lever.co, for one, bars
AI agents, so a Lever link is read through api.lever.co and never through its page).

RFC 9309 matching, written out because urllib.robotparser ignores * and $ in paths (it would read
"Disallow: /*?page=" as allowing every page): groups by user agent (several user-agent lines share one
group; the same agent named twice combines), the longest matching rule wins, allow wins a tie, an empty
Disallow allows everything, /robots.txt itself is always allowed.

A page is read only when EVERY agent checked may read it: the catch-all group and the groups sites write for
AI agents (config robots_agents, default AGENTS). The file is fetched through net (paced, generic agent, the
VPN check) and kept KEEP_DAYS in the job-search DB. No file (any 4xx) = allowed, as RFC 9309 says; a 5xx or
no answer = not allowed this time, asked again after RETRY_S.
"""
import re
import time
from urllib.parse import urlsplit

AGENTS = ["ClaudeBot", "Claude-User", "Claude-SearchBot", "Claude-Web", "anthropic-ai", "GPTBot", "CCBot",
          "Google-Extended"]
KEEP_DAYS = 30
RETRY_S = 3600

_mem = {}                 # origin -> (status, body, fetched_epoch)


def _fetch(url):
    """(status, text) for a robots.txt URL; status 0 = no answer."""
    from skills.job_search import net
    try:
        return 200, net.get_text(url)
    except net.NetError as e:
        m = re.match(r"http (\d{3})", str(e))
        return (int(m.group(1)) if m else 0), ""


FETCH = _fetch            # tests replace: fn(url) -> (status, text)


# ─── parsing and matching (RFC 9309) ──────────────────────────────────────────

def parse(text):
    """[(agents, [(allow, pattern)])] in file order."""
    groups, cur, in_rules = [], None, False
    for raw in str(text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        key, val = key.strip().lower(), val.strip()
        if key == "user-agent":
            if cur is None or in_rules:
                cur = ([], [])
                groups.append(cur)
                in_rules = False
            cur[0].append(val.split("/")[0].strip().lower())     # the product token
        elif key in ("allow", "disallow") and cur is not None:
            in_rules = True
            cur[1].append((key == "allow", val))
    return groups


def _rules_for(groups, agent):
    agent = agent.lower()
    named = [r for agents, rules in groups for r in rules if agent in agents]
    if any(agent in agents for agents, _ in groups):
        return named
    return [r for agents, rules in groups for r in rules if "*" in agents]


def _matches(pattern, path):
    if not pattern:
        return False
    end = pattern.endswith("$")
    body = pattern[:-1] if end else pattern
    rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in body)
    return re.match(rx + ("$" if end else ""), path) is not None


def allowed_for(groups, agent, path):
    """True when this agent may read this path (path = path plus ?query)."""
    if path.split("?", 1)[0] == "/robots.txt":
        return True
    best = None                       # (length, allow)
    for allow, pat in _rules_for(groups, agent):
        if _matches(pat, path):
            cand = (len(pat), allow)
            if best is None or cand[0] > best[0] or (cand[0] == best[0] and allow):
                best = cand
    return True if best is None else best[1]


# ─── the cache and the check ──────────────────────────────────────────────────

def _load(origin, path=None):
    now = time.time()
    got = _mem.get(origin)
    if got is None:
        from skills.job_search import store as S
        c = S.connect(path)
        try:
            r = c.execute("SELECT status, body, fetched FROM robots WHERE origin=?", (origin,)).fetchone()
        finally:
            c.close()
        if r is not None:
            got = (r["status"], r["body"], float(r["fetched"]))
    fresh = got is not None and (now - got[2] < (KEEP_DAYS * 86400 if got[0] and got[0] < 500 else RETRY_S))
    if fresh:
        return got
    status, body = FETCH(origin + "/robots.txt")
    got = (status, body, now)
    _mem[origin] = got
    from skills.job_search import store as S
    c = S.connect(path)
    try:
        c.execute("INSERT OR REPLACE INTO robots (origin, status, body, fetched) VALUES (?,?,?,?)",
                  (origin, status, body[:200000], str(now)))
        c.commit()
    finally:
        c.close()
    return got


def check(url, agents=None, path=None):
    """(ok, why). ok only when the catch-all group and every AI-agent group allow the page."""
    x = urlsplit(str(url or ""))
    if x.scheme not in ("http", "https") or not x.netloc:
        return False, "not a web address"
    origin = f"{x.scheme}://{x.netloc.lower()}"
    status, body, _ = _load(origin, path)
    if status == 0 or status >= 500:
        return False, f"{x.netloc} didn't answer for its robots.txt; try again later"
    if status != 200:
        return True, ""                       # no robots.txt: nothing is disallowed
    groups = parse(body)
    page = (x.path or "/") + (f"?{x.query}" if x.query else "")
    for agent in ["*"] + list(agents or AGENTS):
        if not allowed_for(groups, agent, page):
            who = "every crawler" if agent == "*" else agent
            return False, f"{x.netloc}'s robots.txt doesn't allow {who} to read that page"
    return True, ""


def forget():
    _mem.clear()
