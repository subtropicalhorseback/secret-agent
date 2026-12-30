"""Brief sources (Appendix A): RSS feeds, the Guardian Content API (needs
GUARDIAN_API_KEY, K13), and aggregators that name the original agency (via).
Returns collected document ids and each source's outcome, so an interest
whose every source failed is a collection_failed gap."""
import os

from skills.brief import prefilter


def guardian_items(src, fetcher, key):
    reqs = [("https://content.guardianapis.com/search",
             {"params": {"section": s, "api-key": key, "show-fields": "bodyText,byline", "page-size": 30,
                         "order-by": "newest"}}) for s in src.get("sections", [])]
    import json
    items, ok = [], False
    for (url, status, content, err), (u, kw) in zip(fetcher.get_many(reqs), reqs):
        fetcher.record(src["id"], f"{u}?section={kw['params']['section']}", status,
                       b"" if not content else b"(api body)", err)
        if status != 200 or not content:
            continue
        ok = True
        for r in json.loads(content).get("response", {}).get("results", []):
            f = r.get("fields") or {}
            items.append({"url": r.get("webUrl"), "title": r.get("webTitle", ""), "published": r.get("webPublicationDate"),
                          "text": f.get("bodyText") or "", "summary": f.get("bodyText", "")[:300],
                          "byline": f.get("byline") or ""})
    return items if ok else None


def collect(conn, cfg, fetcher, stage=None):
    """(doc_ids, outcomes {source_id: 'ok'|'failed'|'no_key'})"""
    interests = cfg["interests"]
    outcomes, pool = {}, []
    for src in cfg["sources"]:
        if stage is not None and stage.expired():
            outcomes[src["id"]] = "budget"
            continue
        if src.get("kind") == "guardian":
            key = os.getenv(src.get("key_env", "GUARDIAN_API_KEY"))
            if not key:
                try:
                    from skills.google_client import env_setting
                    key = env_setting(src.get("key_env", "GUARDIAN_API_KEY"))
                except Exception:
                    key = None
            if not key:
                outcomes[src["id"]] = "no_key"
                continue
            items = guardian_items(src, fetcher, key)
            if items is None:
                outcomes[src["id"]] = "failed"
                continue
            outcomes[src["id"]] = "ok"
            for it in prefilter.select(items, interests, cfg["max_articles"]):
                pool.append(("api", src, it))
            continue
        entries = fetcher.rss_entries(src)
        if entries is None:
            outcomes[src["id"]] = "failed"
            continue
        outcomes[src["id"]] = "ok"
        for e in prefilter.select(entries, interests, cfg["max_articles"], src.get("interests", [])):
            pool.append(("rss", src, e))
    pool.sort(key=lambda x: -x[2]["score"])
    pool = pool[:cfg["max_articles"]]
    ids = []
    for kind, src, e in pool:
        if stage is not None and stage.expired():
            break
        if kind == "api":
            ids += fetcher.add_api_items(src, [e])
        else:
            ids += fetcher.collect_articles(src, [e])
    return ids, outcomes


def failed_interests(cfg, outcomes):
    """Interests whose every mapped source failed (collection_failed)."""
    out = []
    for it in cfg["interests"]:
        mapped = [s["id"] for s in cfg["sources"] if it["id"] in s.get("interests", [])]
        if mapped and all(outcomes.get(s) in ("failed", "no_key", "budget", None) for s in mapped):
            out.append(it["id"])
    return out
