"""
skills/job_search/mail.py — roles from job-alert emails in the admin's Gmail (27 Dec 2026)
==========================================================================================
Read-only: google_tools.API list/get, nothing labelled, moved or answered. Each source in config
mail_sources = {name, query, parser, kinds?, domain?, max?}; each message is read once (the mail_seen table).

The roles come from the email's own fields. A site that bars automated reads or needs a login is never
fetched, and a tracking link is never visited (it carries the reader's own id): its destination is decoded
from the link and kept only when it is on the source's own domain.

Parsers:
- mba_exchange: the weekly digest. The plain text gives each role as "Title<tracking link>" and then its
  location line; the HTML gives the company (the logo's file name, or the bold text in the role's first link).
  The destination's sID is the role id. kinds: jobpremium (jobs) by default; dp (development programs) only
  when the source lists it.
- links: any alert. Links that land on a board's posting (Greenhouse, Lever, Ashby, Workday) are read through
  that board's API (links.py). Other links are counted and left alone: a parser for them waits for a real
  sample of that alert.
"""
import base64
import html as _html
import re
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from skills.job_search import links as LK, net, sources as SR, store as S


def _list(query, n):
    from skills import google_tools
    return google_tools.API.gmail_list(query, n)


def _get(mid):
    from skills import google_tools
    return google_tools.API.gmail_get(mid, "full")


LIST = _list              # tests replace: fn(query, n) -> [message id]
GET = _get                # tests replace: fn(message id) -> Gmail message (format full)


def header(msg, name):
    for h in (msg.get("payload") or {}).get("headers") or []:
        if str(h.get("name", "")).lower() == name.lower():
            return str(h.get("value") or "")
    return ""


def parts(msg):
    """(plain text, html) of a message."""
    plain, html = [], []

    def walk(p):
        mt = p.get("mimeType", "")
        data = (p.get("body") or {}).get("data")
        if data and not p.get("filename"):
            txt = base64.urlsafe_b64decode(data + "===").decode("utf-8", "replace")
            if mt == "text/plain":
                plain.append(txt)
            elif mt == "text/html":
                html.append(txt)
        for sp in p.get("parts") or []:
            walk(sp)
    walk(msg.get("payload") or {})
    return "\n".join(plain), "\n".join(html)


# ─── MBA-Exchange weekly digest ───────────────────────────────────────────────

def _dest(track, domain):
    """(kind, role id, clean destination URL) from a tracking link, or None."""
    try:
        q = parse_qs(urlsplit(_html.unescape(track)).query)
    except ValueError:
        return None
    red = (q.get("red2") or [""])[0]
    if not red:
        return None
    d = urlsplit(red)
    host = d.netloc.lower()
    if not (host == domain or host.endswith("." + domain)):
        return None                                   # a destination off the source's own domain: ignored
    dq = parse_qs(d.query)
    if dq.get("sID"):
        rid = dq["sID"][0]
    elif dq.get("cppID"):
        rid = f"dp_{(dq.get('cpyID') or [''])[0]}_{dq['cppID'][0]}"
    else:
        return None
    keep = {k: dq[k][0] for k in ("sID", "cpyID", "cppID") if dq.get(k)}
    return (q.get("typ") or [""])[0], rid, f"https://{host}{d.path}?{urlencode(keep)}"


def _place(s):
    """'USA (New York)' -> 'New York, United States'; 'USA Remote' -> 'Remote, United States'."""
    m = re.match(r"^\s*USA\b(.*)$", s or "", re.I)
    if not m:
        return (s or "").strip()
    rest = m.group(1)
    bits = (["Remote"] if re.search(r"\bremote\b", rest, re.I) else []) + re.findall(r"\(([^)]*)\)", rest)[:1]
    return ", ".join([b.strip() for b in bits if b.strip()] + ["United States"])


def _company_name(slug):
    words = _html.unescape(unquote(slug)).replace("-", " ").split()
    return " ".join(w if w in ("&", "and", "of", "the") else w[:1].upper() + w[1:] for w in words)


_LINE = re.compile(r"^(?P<title>.*?\S)\s*<(?P<url>https?://[^>\s]+)>\s*$")
_WORKPLACE = re.compile(r"^(remote|hybrid|on-?site|in office)$", re.I)


def mba_exchange(msg, src, cfg, c=None):
    domain = str(src.get("domain") or "mba-exchange.com").lower()
    kinds = set(src.get("kinds") or ["jobpremium"])
    board = re.sub(r"[^a-z0-9]+", "-", str(src.get("name") or "mail").lower()).strip("-")
    plain, html = parts(msg)
    companies = {}
    for a in re.finditer(r"<a\b[^>]*?href=\"([^\"]+)\"[^>]*>(.*?)</a>", html, re.S | re.I):
        d = _dest(a.group(1), domain)
        if not d or d[1] in companies:
            continue
        inner = a.group(2)
        m = re.search(r"companyLogo/\d+_(.+?)_s_normalized", inner, re.I)
        if m:
            companies[d[1]] = _company_name(m.group(1))
        elif re.search(r"<span[^>]*bold|<b\b|<strong\b", inner, re.I):
            text = " ".join(_html.unescape(re.sub(r"<[^>]+>", " ", inner)).split())
            if 1 < len(text) <= 80:
                companies[d[1]] = text
    lines = plain.splitlines()
    out, got = [], set()
    for i, line in enumerate(lines):
        m = _LINE.match(line.strip())
        if not m or m["title"].startswith("["):
            continue
        d = _dest(m["url"], domain)
        if not d or d[0] not in kinds or d[1] in got:
            continue
        kind, rid, url = d
        loc = []
        for nxt in lines[i + 1:i + 5]:
            n = nxt.strip()
            if not n:
                if loc:
                    break
                continue
            if "<http" in n or n.startswith("[") or (n.isupper() and len(n) > 3):
                break
            if loc and not _WORKPLACE.match(n):
                break
            loc.append(n)
            if len(loc) == 2:
                break
        got.add(rid)
        company = companies.get(rid, "")
        title = _html.unescape(m["title"]).strip()[:200]
        p = SR.make("mail", board, rid, url, title, company or "company not named", _place(" ".join(loc)),
                    description=(f"(From the {src.get('name') or 'job alert'} email. The posting itself needs a "
                                 f"login, so only its title, company and place are known.)"))
        if not company:
            p["dedupe"] = f"mail|{board}|{rid}"       # no company: never folded into another role of that title
        out.append(p)
    return out


# ─── any alert: links to a board's posting ────────────────────────────────────

def _unwrap(url, depth=0):
    """The URL and any http(s) URLs carried in its query (a redirect's destination)."""
    out = [url]
    if depth < 2:
        try:
            for vals in parse_qs(urlsplit(url).query).values():
                for v in vals:
                    if re.match(r"https?://", v):
                        out += _unwrap(v, depth + 1)
        except ValueError:
            pass
    return out


def board_links(msg, src, cfg, c=None, counts=None):
    plain, html = parts(msg)
    urls = re.findall(r"href=\"([^\"]+)\"", html) + re.findall(r"https?://[^\s<>\"]+", plain)
    out, refs, other = [], {}, 0
    for u in urls:
        found = False
        for cand in _unwrap(_html.unescape(u)):
            ref = LK.posting_ref(cand, c)
            if ref is not None:
                refs.setdefault(str(sorted(ref.items())), ref)
                found = True
                break
        other += not found
    for ref in list(refs.values())[:int(src.get("max_reads", 10))]:
        try:
            out.append(LK.read_ref(ref, c))
        except (LK.LinkError, net.NetError):
            continue
    if counts is not None:
        counts["mail_links_skipped"] = counts.get("mail_links_skipped", 0) + other
    return out


PARSERS = {"mba_exchange": mba_exchange, "links": board_links}


# ─── one pass over every source ───────────────────────────────────────────────

def gather(c, cfg, counts, log):
    """New roles from every mail source's unread-by-us messages. Never raises."""
    out = []
    for src in cfg.get("mail_sources") or []:
        name = str(src.get("name") or "mail")
        parser = PARSERS.get(str(src.get("parser") or ""))
        if parser is None or not src.get("query"):
            log(f"mail source {name}: no parser or query; skipped")
            continue
        try:
            ids = LIST(str(src["query"]), int(src.get("max", 10)))
        except Exception as e:
            counts["mail_failed"] = counts.get("mail_failed", 0) + 1
            log(f"mail source {name}: Gmail read failed: {type(e).__name__}: {str(e)[:120]}")
            continue
        for mid in ids:
            if c.execute("SELECT 1 FROM mail_seen WHERE source=? AND msg_id=?", (name, mid)).fetchone():
                continue
            try:
                msg = GET(mid)
            except Exception as e:
                log(f"mail source {name}: message unreadable ({type(e).__name__}); left for the next run")
                continue
            subject = header(msg, "Subject")
            try:
                roles = (parser(msg, src, cfg, c, counts) if parser is board_links else parser(msg, src, cfg, c))
            except Exception as e:
                log(f"mail source {name}: couldn't parse '{subject[:80]}': {type(e).__name__}: {str(e)[:120]}")
                roles = []
            c.execute("INSERT OR REPLACE INTO mail_seen (source, msg_id, subject, roles, at) VALUES (?,?,?,?,?)",
                      (name, mid, subject[:200], len(roles), S.now_iso()))
            c.commit()
            counts["mail_messages"] = counts.get("mail_messages", 0) + 1
            if not roles:
                counts["mail_empty"] = counts.get("mail_empty", 0) + 1
                log(f"mail source {name}: '{subject[:80]}' gave no roles")
            out += roles
    return out
