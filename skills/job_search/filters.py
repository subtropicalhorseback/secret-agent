"""
skills/job_search/filters.py — the hard filters, code only (27 Dec 2026)
=======================================================================
check(posting, eff, terms, stage) -> None (passes) or the reason it was dropped, in words. `eff` is the
person's profile with the search's overrides on top; `terms` the search's role words. Unknown pay and
unknown age PASS (marked later as "pay not posted"); a posting with no location passes as "location
unclear"; one with an office city outside the zone and no word of remote work in its text is an office job. stage "list" runs before a detail fetch (no pay yet for Greenhouse/Workday); stage "full" after.
"""
import re
from datetime import date, datetime

JUNIOR = re.compile(r"\b(intern|internship|new grad|graduate program|apprentice|apprenticeship|"
                    r"entry[- ]level|junior|jr\.?)\b", re.I)


def _words(s):
    """Lower case, '&' read as 'and' ("Research & Design" = "research and design"), punctuation to spaces."""
    s = str(s or "").lower().replace("&", " and ")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+/ ]+", " ", s))


def term_hits(text, terms):
    """Which role words appear in a text, as whole words/phrases."""
    t = f" {_words(text)} "
    out = []
    for term in terms:
        w = _words(term).strip()
        if w and re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", t):
            out.append(term)
    return out


def relevant(p, terms):
    """A title hit on any role word; or, in the description, a multi-word role phrase (single generic
    words like "risk" count only in the title). Workday results were searched with a term already."""
    if p.get("matched_term") and p["matched_term"] in terms:
        return True
    if term_hits(p.get("title"), terms):
        return True
    phrases = [t for t in terms if len(_words(t).split()) >= 2]
    return bool(phrases and term_hits(p.get("description"), phrases))


def in_zone(p, zone):
    if not zone:
        return False
    hay = " ".join(x for x in (p.get("city"), p.get("location")) if x).lower()
    hay_all = hay + " " + " ".join(p.get("also_locations") or []).lower()
    for z in zone:
        zl = str(z).lower().strip()
        if not zl:
            continue
        if zl in hay_all:
            return True
        city = (p.get("city") or "").lower().strip()
        if city and len(city) >= 4 and re.search(rf"\b{re.escape(city)}\b", zl):
            return True
    return False


def age_days(p, today=None):
    d = p.get("posted") or (p.get("first_seen") or "")[:10]
    if not d:
        return None
    try:
        return ((today or date.today()) - datetime.fromisoformat(str(d)[:10]).date()).days
    except ValueError:
        return None


def _money(v):
    return f"${int(v / 1000)}k"


def check(p, eff, terms, stage="full", today=None):
    # employment
    emp = p.get("employment") or ""
    want = eff.get("employment") or []
    if emp and want and emp not in want:
        return f"employment: {emp}"
    # level: words that rule a title out
    title = p.get("title") or ""
    levels = eff.get("levels") or []
    if JUNIOR.search(title) and "Entry" not in levels:
        return f"too junior ({JUNIOR.search(title).group(0)})"
    bad = [t for t in (eff.get("exclude_terms") or []) if term_hits(title, [t])]
    if bad:
        return f"title has '{bad[0]}'"
    # where
    kind = p.get("loc_kind") or ""
    state = (p.get("state") or "").upper()
    excluded = {s.upper() for s in (eff.get("excluded_states") or [])}
    if p.get("country") == "non-US" or kind == "remote_other":
        return "outside the US"
    if kind == "remote_us":
        if not eff.get("remote_ok", True):
            return "remote (your profile says no remote)"
        # remote limited to residents of excluded states ("Remote - California")
        if state and state in excluded and not re.search(r"\b(us|usa|united states|anywhere|nationwide)\b",
                                                         (p.get("location") or "").lower()):
            return f"remote only in {state}"
    elif kind in ("hybrid", "onsite"):
        if not eff.get(f"{kind}_ok", kind == "hybrid"):
            return f"{kind} (your profile says no {kind})"
        if state and state in excluded:
            return f"{kind} in {state}"
        if not in_zone(p, eff.get("zone") or []):
            where = ", ".join(x for x in (p.get("city"), state) if x) or p.get("location") or "?"
            return f"{kind} outside your zone ({where[:60]})"
    else:
        # not stated: an excluded state still drops it
        if state and state in excluded:
            return f"in {state}"
        if state and eff.get("zone") and not eff.get("remote_ok", True) and not in_zone(p, eff["zone"]):
            return "outside your zone"
        # an office city and no word of remote work, once the full text is read: an office job (27 Dec dry
        # run: office roles in other states passed as "unclear" and were scored)
        if stage == "full" and state and not in_zone(p, eff.get("zone") or []) \
                and not re.search(r"\bremote\b", f"{p.get('location') or ''} {p.get('description') or ''}", re.I):
            where = ", ".join(x for x in (p.get("city"), state) if x)
            return f"office in {where} (not marked remote), outside your zone"
    # age
    max_age = eff.get("max_age_days")
    a = age_days(p, today)
    if max_age and a is not None and a > int(max_age):
        return f"older than {int(max_age)} days ({a})"
    # role words
    if terms and not relevant(p, terms):
        # Greenhouse lists carry no description, so there the title decides (reading every remote
        # role's page to look for a phrase would cost hundreds of fetches a board).
        return "not about your role words"
    # pay
    if stage == "full":
        top = p.get("pay_max") or p.get("pay_min")
        floor = eff.get("floor_remote") if kind == "remote_us" else eff.get("floor_hybrid")
        if floor is None and kind not in ("remote_us",):
            floor = eff.get("floor_remote")
        if top and floor and top < floor:
            return f"pay tops out at {_money(top)}, under your {_money(floor)} floor"
    return None


def list_stage_relevant(p, terms):
    """Before a detail fetch: is it worth reading? A title hit, a Workday term hit, or a description we
    already hold with a phrase hit."""
    return relevant(p, terms)
