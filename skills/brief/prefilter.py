"""Prefilter (spec 6.3.1): title and summary against each interest's
keywords (and exclude_keywords); keep the top max_articles by Σ(priority × hits).
Collection does not have to clear the inclusion bar — only drafting does."""
import re


def hits_for(entry, interests, source_interests=()):
    """{interest: hits}. A catch_all interest counts one hit for every entry
    from a source mapped to it (the news, broadly) unless excluded."""
    text = f"{entry.get('title', '')} {entry.get('summary', '')}"
    out = {}
    for it in interests:
        if any(re.search(rf"(?<!\w){re.escape(x.strip())}(?!\w)", text, re.I) for x in it["exclude_keywords"] if x.strip()):
            continue
        n = sum(1 for k in it["keywords"] if k.strip() and re.search(rf"(?<!\w){re.escape(k.strip())}(?!\w)", text, re.I))
        if not n and it.get("catch_all") and it["id"] in (source_interests or ()):
            n = 1
        if n:
            out[it["id"]] = n
    return out


def select(entries, interests, max_articles, source_interests=()):
    prio = {i["id"]: float(i["priority"]) for i in interests}
    scored = []
    for e in entries:
        h = hits_for(e, interests, source_interests)
        if h:
            scored.append((sum(prio[k] * n for k, n in h.items()), e, sorted(h)))
    scored.sort(key=lambda x: -x[0])
    out = []
    for score, e, ids in scored[:max_articles]:
        e = dict(e, hits=ids, score=score)
        out.append(e)
    return out
