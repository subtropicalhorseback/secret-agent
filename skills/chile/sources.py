"""
skills/chile/sources.py — curation, not feeds (spec 7.6)
========================================================
Domain allowlist from config/chile/sources.yaml; fetch refuses anything
outside it. At build, code searches the topic and each anchor, keeps
allowlisted results only, and fetches them. A lesson needs >=3 documents from
>=2 publishers, and lead-only sources (Wikipedia) don't count toward 2 of
them; otherwise it is held_sources. Reference files the admin drops in
data/chile/reference/<n>/ are ingested as text_source='reference'.
"""
import glob
import os
from urllib.parse import urlsplit

MAX_PER_LESSON = 8


def load():
    import chip_config
    cfg = chip_config.load_yaml_config("chile/sources") or {}
    return {"domains": {d.lower(): p for d, p in (cfg.get("domains") or {}).items()},
            "lead_only": {d.lower() for d in cfg.get("lead_only") or []},
            "search_sites": [d.lower() for d in cfg.get("search_sites") or []]}


def publisher(url, cfg):
    """(domain, publisher) when the URL is allowlisted, else (None, None)."""
    host = urlsplit(str(url)).netloc.lower().split(":")[0]
    for d, p in sorted(cfg["domains"].items(), key=lambda kv: -len(kv[0])):
        if host == d or host.endswith("." + d):
            return d, p
    return None, None


def _relevant(r, info):
    """The result's title or summary mentions an anchor or a topic word."""
    import re
    text = f"{r.get('title', '')} {r.get('body', '')}".lower()
    words = [w for w in re.findall(r"[a-záéíóúñü']{5,}", info["topic"].lower())]
    return any(a.lower() in text for a in info["anchors"]) or any(w in text for w in words)


def candidates(info, cfg, search):
    """Allowlisted, relevant search results: the topic and each anchor on the
    open web, then the topic on each preferred site (search_sites) — open-web
    search alone finds mostly Wikipedia (live check, 24 Nov 2026)."""
    seen, out = set(), []
    topic_q = info["topic"] if "chile" in info["topic"].lower() else f"{info['topic']} Chile"
    queries = [topic_q] + [a if "chile" in a.lower() else f"{a} Chile" for a in info["anchors"]]
    queries += [f"{topic_q} site:{d}" for d in cfg.get("search_sites", [])]
    for q in queries:
        res = search(q, 8)
        if isinstance(res, str):
            continue
        for r in res or []:
            url = r.get("href") or r.get("url")
            dom, pub = publisher(url, cfg)
            if not dom or url in seen or not _relevant(r, info):
                continue
            seen.add(url)
            out.append({"url": url, "title": r.get("title", ""), "summary": r.get("body", ""),
                        "domain": dom, "publisher": pub})
    # Non-lead publishers first, so the 8 slots aren't spent on Wikipedia.
    out.sort(key=lambda c: c["domain"] in cfg["lead_only"])
    return out


def enough(docs, cfg):
    """(ok, reason). docs: [{publisher, domain}]."""
    pubs = {d["publisher"] for d in docs}
    solid = {d["publisher"] for d in docs if d["domain"] not in cfg["lead_only"]}
    if len(docs) < 3:
        return False, f"only {len(docs)} source documents (need 3)"
    if len(pubs) < 2:
        return False, "sources from one publisher only (need 2)"
    if pubs & {d["publisher"] for d in docs if d["domain"] in cfg["lead_only"]} and len(solid) < 2:
        return False, "Wikipedia used without 2 other publishers"
    return True, ""


def reference_dir(n):
    from chip_config import WORKSPACE
    base = os.getenv("CHIP_CHILE_REFERENCE_DIR") or f"{WORKSPACE}/data/chile/reference"
    return os.path.join(base, str(n))


def pin(run, conn, info, fetcher, search=None, cfg=None):
    """Fetch and store this lesson's sources. Returns (doc_ids, reason|None, pinned)."""
    from skills import gateway
    cfg = cfg or load()
    search = search or gateway.search
    pinned, doc_ids, meta = [], [], []
    for path in sorted(glob.glob(os.path.join(reference_dir(info["n"]), "*"))):
        did = fetcher.add_reference_file(path, {"id": "chile:reference", "agency": "Reference file",
                                                "title": os.path.basename(path)})
        did = did or conn.execute("SELECT doc_id FROM documents WHERE product='chile' AND canonical_url=?",
                                  (f"file://{path}",)).fetchone()[0]
        doc_ids.append(did); pinned.append(f"file://{path}")
        meta.append({"publisher": "Reference file", "domain": "reference"})
    for cand in candidates(info, cfg, search)[:MAX_PER_LESSON * 2]:
        if len(doc_ids) >= MAX_PER_LESSON:
            break
        src = {"id": f"chile:{cand['domain']}", "agency": cand["publisher"]}
        new = fetcher.collect_articles(src, [{"url": cand["url"], "title": cand["title"],
                                              "summary": cand["summary"]}])
        if not new:      # fetched before (another lesson) — reuse that document
            from skills.grounded.fetch import canonical_url
            r = conn.execute("SELECT doc_id FROM documents WHERE product='chile' AND canonical_url=?",
                             (canonical_url(cand["url"]),)).fetchone()
            new = [r[0]] if r else []
        for did in new:
            if did not in doc_ids:
                doc_ids.append(did); pinned.append(cand["url"])
                meta.append({"publisher": cand["publisher"], "domain": cand["domain"]})
    ok, reason = enough(meta, cfg)
    return doc_ids, (None if ok else reason), pinned
