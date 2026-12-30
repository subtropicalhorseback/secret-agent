"""
skills/job_search/sources.py — read public job boards into one shape (27 Dec 2026)
==================================================================================
Ashby (posting-api, compensation included), Greenhouse (boards-api; list first, the detail with
pay_input_ranges and the description only for roles that pass the cheap filters), Lever (postings API) and
Workday career sites (the per-tenant JSON search the career page itself uses; searched with the people's
role words). Every posting comes out as a dict:

    ats, board, ext_id, url, title, company, location, loc_kind, city, state, country, employment,
    pay_min, pay_max, pay_src, posted (YYYY-MM-DD or None), description, needs_detail

loc_kind: remote_us | remote_other | hybrid | onsite | "" (not stated). Code only; no model.
"""
import html
import re
from datetime import date, datetime, timedelta

from skills.job_search import net

STATES = {"alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA",
          "colorado": "CO", "connecticut": "CT", "delaware": "DE", "florida": "FL", "georgia": "GA",
          "hawaii": "HI", "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS",
          "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD", "massachusetts": "MA",
          "michigan": "MI", "minnesota": "MN", "mississippi": "MS", "missouri": "MO", "montana": "MT",
          "nebraska": "NE", "nevada": "NV", "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM",
          "new york": "NY", "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK",
          "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC",
          "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT",
          "virginia": "VA", "washington": "WA", "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
          "district of columbia": "DC"}
ABBR = set(STATES.values())
CITY_STATE = {"new york city": "NY", "nyc": "NY", "san francisco": "CA", "sf": "CA", "los angeles": "CA",
              "seattle": "WA", "boston": "MA", "chicago": "IL", "austin": "TX", "houston": "TX",
              "dallas": "TX", "san antonio": "TX", "denver": "CO", "atlanta": "GA", "washington dc": "DC",
              "washington, dc": "DC", "palo alto": "CA", "mountain view": "CA", "menlo park": "CA",
              "san jose": "CA", "sunnyvale": "CA", "brooklyn": "NY", "jersey city": "NJ", "miami": "FL",
              "phoenix": "AZ", "portland": "OR", "philadelphia": "PA", "pittsburgh": "PA",
              "salt lake city": "UT", "nashville": "TN", "raleigh": "NC", "charlotte": "NC",
              "minneapolis": "MN", "detroit": "MI", "columbus": "OH", "plano": "TX", "irving": "TX",
              "round rock": "TX", "arlington": "VA", "mclean": "VA", "reston": "VA", "bellevue": "WA",
              "redmond": "WA", "oakland": "CA", "san diego": "CA", "irvine": "CA", "santa monica": "CA"}
NON_US = re.compile(r"\b(united kingdom|uk|london|canada|toronto|vancouver|ontario|british columbia|ireland|"
                    r"dublin|germany|berlin|munich|france|paris|india|bangalore|bengaluru|hyderabad|singapore|"
                    r"japan|tokyo|australia|sydney|melbourne|netherlands|amsterdam|spain|madrid|poland|"
                    r"warsaw|brazil|(?<!new )mexico|israel|tel aviv|switzerland|zurich|sweden|stockholm|korea|seoul|"
                    r"emea|apac|latam|europe|"
                    # 27 Dec: career pages list every country
                    r"malaysia|kuala lumpur|cyberjaya|selangor|penang|philippines|manila|china|shanghai|beijing|"
                    r"shenzhen|hong kong|taiwan|taipei|thailand|bangkok|vietnam|indonesia|jakarta|new zealand|"
                    r"auckland|portugal|lisbon|italy|milan|belgium|brussels|denmark|copenhagen|norway|oslo|finland|"
                    r"helsinki|austria|vienna|czech republic|czechia|prague|romania|bucharest|hungary|budapest|"
                    r"slovakia|bulgaria|sofia|serbia|belgrade|croatia|ukraine|turkey|istanbul|greece|egypt|cairo|"
                    r"south africa|johannesburg|cape town|nigeria|lagos|kenya|nairobi|morocco|saudi arabia|riyadh|"
                    r"united arab emirates|uae|dubai|abu dhabi|qatar|doha|pakistan|bangladesh|sri lanka|"
                    r"argentina|buenos aires|colombia|bogota|costa rica|chile|santiago|uruguay|montevideo|"
                    r"pune|chennai|mumbai|noida|gurgaon|gurugram|kolkata|ahmedabad|scotland|edinburgh|"
                    r"manchester|glasgow|belfast|wales|cardiff|luxembourg|montreal|quebec|calgary|ottawa|"
                    r"alberta)\b", re.I)
# Places abroad whose names US towns share: a US state in the same location string makes them US
# ("Paris, TX", "Melbourne, FL", "Athens, GA", "Dublin, OH", "London, KY", "Vancouver, WA").
US_TWINS = {"london", "dublin", "paris", "berlin", "melbourne", "athens", "warsaw", "amsterdam", "vancouver",
            "ontario", "madrid", "sydney", "toronto", "manchester", "belfast", "santiago", "sofia", "cairo",
            "lisbon", "milan", "vienna", "oslo", "montevideo", "lagos", "glasgow", "cardiff", "edinburgh",
            "quebec", "calgary", "ottawa", "chile", "wales", "luxembourg", "turkey", "uk"}


# ─── small parsers ────────────────────────────────────────────────────────────

def strip_html(s, double=False):
    s = str(s or "")
    if double:
        s = html.unescape(s)
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>|</div>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n", s).strip()


def to_date(v):
    """YYYY-MM-DD from an ISO string or epoch milliseconds; None if unreadable."""
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)) or str(v).isdigit():
            return datetime.fromtimestamp(int(v) / 1000).date().isoformat()
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).date().isoformat()
    except (ValueError, OSError, OverflowError):
        m = re.match(r"(\d{4}-\d{2}-\d{2})", str(v))
        return m.group(1) if m else None


def workday_posted(text, today=None):
    """'Posted Today' / 'Posted Yesterday' / 'Posted 4 Days Ago' / 'Posted 30+ Days Ago' -> a date."""
    today = today or date.today()
    t = str(text or "").lower()
    if "today" in t:
        return today.isoformat()
    if "yesterday" in t:
        return (today - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s*days?", t)
    if m:
        return (today - timedelta(days=int(m.group(1)))).isoformat()
    return None


_MONEY = r"\$\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s?([kK])?"
_RANGE = re.compile(_MONEY + r"\s*(?:-|–|—|to)\s*" + _MONEY + r"(?:\s*(?:USD|per|/|a|an)?\s*(year|yr|annum|annually|hour|hr))?",
                    re.I)


def _amt(num, k):
    v = float(num.replace(",", ""))
    return int(v * 1000) if k else int(v)


def pay_from_text(text):
    """(min, max) annual USD from the first salary range in a description; hourly ranges x 2080.
    None when there's no believable range (bonus or equity figures are skipped by the size check)."""
    for m in _RANGE.finditer(text or ""):
        lo, hi = _amt(m.group(1), m.group(2)), _amt(m.group(3), m.group(4))
        unit = (m.group(5) or "").lower()
        if unit in ("hour", "hr") or (hi < 500 and not m.group(2) and not m.group(4)):
            lo, hi = lo * 2080, hi * 2080
        if lo > hi:
            lo, hi = hi, lo
        if 30000 <= lo <= 1_500_000 and 30000 <= hi <= 1_500_000 and hi <= lo * 3:
            return lo, hi
    return None


def place(text):
    """(city, state) from a location string like 'Springfield, IL', 'Portland, Oregon, United States'."""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if not t:
        return "", ""
    # a ZIP after the state ("TX 75024", "Texas 78701") is dropped; a ZIP or street-address part never names the city
    parts = [re.sub(r"\s+\d{5}(-\d{4})?$", "", p.strip()) for p in re.split(r"[,|;/]| - ", t) if p.strip()]
    parts = [p for p in parts if p and not re.match(r"^\d{5}(-\d{4})?$", p)]
    state = ""
    for p in parts:
        if p.upper() in ABBR and len(p) == 2:
            state = p.upper()
            break
        if p.lower() in STATES:
            state = STATES[p.lower()]
            break
    city = ""
    for p in parts:
        lp = p.lower()
        if lp in STATES or (p.upper() in ABBR and len(p) == 2) or lp in ("united states", "usa", "us",
                                                                         "remote", "hybrid", "on-site",
                                                                         "onsite", "in-office"):
            continue
        if re.search(r"remote|hybrid|office|location", lp) or re.match(r"^\d", p):
            continue
        city = p
        break
    if not state and city.lower() in CITY_STATE:
        state = CITY_STATE[city.lower()]
    return city, state


def loc_kind(location, hint=""):
    """remote_us | remote_other | hybrid | onsite | ''. hint: an ATS's own workplace field."""
    h = str(hint or "").lower().replace("-", "").replace(" ", "")
    t = str(location or "")
    low = t.lower()
    hits = {m.group(0).lower() for m in NON_US.finditer(low)}
    non_us = bool(hits) and not re.search(r"united states|\busa?\b|\bu\.s\.", low)
    if non_us and hits <= US_TWINS and place(t)[1]:
        non_us = False
    if h in ("remote",) or (not h and re.search(r"\bremote\b", low)):
        if non_us and not any(s.lower() in low for s in ("us", "united states")):
            return "remote_other"
        return "remote_us"
    if non_us:
        return "remote_other" if "remote" in low else "onsite_other"
    if h == "hybrid" or (not h and "hybrid" in low):
        return "hybrid"
    if h in ("onsite", "inoffice", "office"):
        return "onsite"
    return ""


def dedupe_key(company, title, kind):
    norm = lambda s: re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()
    return f"{norm(company)}|{norm(title)}|{kind or ''}"


def make(ats, board, ext_id, url, title, company, location, hint="", employment="", pay=None, pay_src="",
         posted=None, description="", needs_detail=False, also_locations=()):
    kind = loc_kind(location, hint)
    city, state = place(location)
    if kind in ("hybrid", "onsite", "") and not state and also_locations:
        for loc in also_locations:
            c2, s2 = place(loc)
            if s2:
                city, state = c2, s2
                break
    if kind == "onsite_other":          # an office outside the US
        kind, country = "onsite", "non-US"
    else:
        country = "non-US" if kind == "remote_other" else ("US" if state else "")
    lo, hi = (pay or (None, None))
    return {"ats": ats, "board": board, "ext_id": str(ext_id), "url": url, "title": str(title or "").strip(),
            "company": str(company or board).strip(), "location": str(location or "").strip(),
            "loc_kind": kind, "city": city, "state": state, "country": country,
            "employment": employment, "pay_min": lo, "pay_max": hi, "pay_src": pay_src if lo or hi else "",
            "posted": posted, "description": description, "needs_detail": needs_detail,
            "also_locations": list(also_locations or [])}


def employment_of(v):
    s = str(v or "").lower().replace("-", "").replace("_", "").replace(" ", "")
    return {"fulltime": "Full-time", "parttime": "Part-time", "contract": "Contract", "contractor": "Contract",
            "temporary": "Contract", "intern": "Internship", "internship": "Internship"}.get(s, "")


# ─── Ashby ────────────────────────────────────────────────────────────────────

def _ashby_pay(comp):
    comp = comp or {}
    comps = list(comp.get("summaryComponents") or [])
    for tier in comp.get("compensationTiers") or []:
        comps += tier.get("components") or []
    for c in comps:
        if (c.get("compensationType") == "Salary" and str(c.get("currencyCode") or "USD") == "USD"
                and (c.get("minValue") or c.get("maxValue"))):
            lo, hi = c.get("minValue"), c.get("maxValue")
            mult = 2080 if "HOUR" in str(c.get("interval") or "").upper() else 1
            return (int(lo * mult) if lo else None, int(hi * mult) if hi else None)
    return None


def ashby(board, company=""):
    d = net.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{board}",
                     params={"includeCompensation": "true"})
    return [ashby_item(j, board, company) for j in d.get("jobs") or [] if j.get("isListed") is not False]


def ashby_item(j, board, company=""):
    addr = ((j.get("address") or {}).get("postalAddress") or {})
    loc = j.get("location") or ""
    region = addr.get("addressRegion") or ""
    if region and region.lower() not in loc.lower():
        loc = f"{loc}, {region}"
    if addr.get("addressCountry") and addr["addressCountry"].lower() not in loc.lower():
        loc = f"{loc}, {addr['addressCountry']}"
    also = [s.get("location", "") for s in (j.get("secondaryLocations") or []) if isinstance(s, dict)]
    pay = _ashby_pay(j.get("compensation"))
    desc = j.get("descriptionPlain") or strip_html(j.get("descriptionHtml"))
    if not pay:
        pay = pay_from_text(desc)
        src = "description" if pay else ""
    else:
        src = "posted"
    return make("ashby", board, j.get("id"), j.get("jobUrl") or j.get("applyUrl") or "", j.get("title"),
                company or board, loc, hint=j.get("workplaceType") or "",
                employment=employment_of(j.get("employmentType")), pay=pay, pay_src=src,
                posted=to_date(j.get("publishedAt")), description=desc, also_locations=also)


# ─── Greenhouse ───────────────────────────────────────────────────────────────

def greenhouse(board, company=""):
    d = net.get_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs")
    out = []
    for j in d.get("jobs") or []:
        hint = gh_hint(j)
        loc = (j.get("location") or {}).get("name") or ""
        out.append(make("greenhouse", board, j.get("id"), j.get("absolute_url") or "", j.get("title"),
                        company or j.get("company_name") or board, loc, hint=hint,
                        posted=to_date(j.get("first_published") or j.get("updated_at")), needs_detail=True))
    return out


def greenhouse_detail(p):
    return gh_fields(net.get_json(f"https://boards-api.greenhouse.io/v1/boards/{p['board']}/jobs/{p['ext_id']}",
                                  params={"pay_transparency": "true"}))


def gh_hint(j):
    for m in j.get("metadata") or []:
        if str(m.get("name") or "").lower() in ("location type", "workplace type", "remote"):
            return str(m.get("value") or "")
    return ""


def gh_fields(d):
    desc = strip_html(d.get("content"), double=True)
    pay, src = None, ""
    for r in d.get("pay_input_ranges") or []:
        if str(r.get("currency_type") or "USD") == "USD" and (r.get("min_cents") or r.get("max_cents")):
            lo, hi = r.get("min_cents"), r.get("max_cents")
            pay, src = ((int(lo) // 100 if lo else None), (int(hi) // 100 if hi else None)), "posted"
            break
    if not pay:
        pay = pay_from_text(desc)
        src = "description" if pay else ""
    offices = [o.get("name", "") for o in d.get("offices") or []]
    return {"description": desc, "pay": pay, "pay_src": src, "also_locations": offices}


# ─── Lever ────────────────────────────────────────────────────────────────────

def lever(board, company=""):
    d = net.get_json(f"https://api.lever.co/v0/postings/{board}", params={"mode": "json"})
    return [lever_item(j, board, company) for j in (d if isinstance(d, list) else [])]


def lever_item(j, board, company=""):
    cat = j.get("categories") or {}
    loc = cat.get("location") or ""
    if j.get("country") and j["country"] not in ("US",) and j["country"].lower() not in loc.lower():
        loc = f"{loc}, {j['country']}" if j["country"] != "US" else loc
    sr = j.get("salaryRange") or {}
    pay = None
    if sr and str(sr.get("currency") or "USD") == "USD" and (sr.get("min") or sr.get("max")):
        mult = 2080 if "hour" in str(sr.get("interval") or "").lower() else 1
        pay = ((int(sr["min"] * mult) if sr.get("min") else None), (int(sr["max"] * mult) if sr.get("max")
                                                                     else None))
    lists = " ".join(f"{li.get('text', '')}: {strip_html(li.get('content'))}" for li in j.get("lists") or [])
    desc = "\n".join(x for x in (j.get("descriptionPlain"), lists, j.get("additionalPlain")) if x)
    src = "posted" if pay else ""
    if not pay:
        pay = pay_from_text(desc)
        src = "description" if pay else ""
    return make("lever", board, j.get("id"), j.get("hostedUrl") or "", j.get("text"), company or board,
                loc, hint=j.get("workplaceType") or "", employment=employment_of(cat.get("commitment")),
                pay=pay, pay_src=src, posted=to_date(j.get("createdAt")), description=desc,
                also_locations=cat.get("allLocations") or [])


# ─── Workday ──────────────────────────────────────────────────────────────────

def workday(board, company, host, site, terms, pages=5, today=None):
    """Search one career site with each role word; returns postings found (needs_detail)."""
    tenant = host.split(".")[0]
    base = f"https://{host}/wday/cxs/{tenant}/{site}"
    seen, out = set(), []
    for term in terms:
        for page in range(pages):
            try:
                d = net.post_json(f"{base}/jobs", {"appliedFacets": {}, "limit": 20, "offset": page * 20,
                                                   "searchText": term})
            except net.NetError as e:
                if not out:
                    raise                     # nothing read: the board failed
                out[0].setdefault("_partial", f"stopped at '{term}' page {page + 1}: {e}")
                return out                    # keep what was read; the rest waits for the next run
            items = d.get("jobPostings") or []
            for j in items:
                path = j.get("externalPath") or ""
                if not path or path in seen:
                    continue
                seen.add(path)
                p = make("workday", board, path, f"https://{host}/en-US/{site}{path}", j.get("title"), company,
                         j.get("locationsText") or "", employment=employment_of(j.get("timeType")),
                         posted=workday_posted(j.get("postedOn"), today), needs_detail=True)
                p["_detail"] = f"{base}{path}"
                p["matched_term"] = term
                out.append(p)
            if len(items) < 20 or (page + 1) * 20 >= int(d.get("total") or 0):
                break
    return out


def workday_detail(p):
    d = net.get_json(p.get("_detail") or "")
    info = d.get("jobPostingInfo") or {}
    desc = strip_html(info.get("jobDescription"))
    locs = [info.get("location") or ""] + list(info.get("additionalLocations") or [])
    pay = pay_from_text(desc)
    return {"description": desc, "pay": pay, "pay_src": "description" if pay else "",
            "location": info.get("location") or "", "hint": info.get("remoteType") or "",
            "also_locations": locs, "employment": employment_of(info.get("timeType"))}


def board_url_slug(url):
    """(ats, slug) from a board or posting URL; None if it isn't one we read."""
    u = str(url or "")
    for ats, pat in (("ashby", r"jobs\.ashbyhq\.com/([A-Za-z0-9._-]+)"),
                     ("greenhouse", r"(?:job-boards|boards)\.greenhouse\.io/([A-Za-z0-9_-]+)"),
                     ("greenhouse", r"boards-api\.greenhouse\.io/v1/boards/([A-Za-z0-9_-]+)"),
                     ("lever", r"jobs\.lever\.co/([A-Za-z0-9._-]+)")):
        m = re.search(pat, u)
        if m and m.group(1).lower() not in ("embed", "api", "v1", "jobs"):
            return ats, m.group(1)
    return None


READERS = {"ashby": ashby, "greenhouse": greenhouse, "lever": lever}
DETAIL = {"greenhouse": greenhouse_detail, "workday": workday_detail}
