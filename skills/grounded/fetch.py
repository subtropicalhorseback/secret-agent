"""
skills/grounded/fetch.py — getting source text into the store (spec 5.3)
========================================================================
Kinds: rss (requests + feedparser), api (a per-source adapter the product
supplies), html (requests + trafilatura), file (a local reference PDF or text).
The VPN gate is the caller's policy; fetch never routes around it. Every
request is logged through gateway.log_web. Concurrency: 6 at once, 2 per host.
Agency comes from code only: first-party sources from the registry; for an
aggregator, `via` is the aggregator and the agency is the named origin (RSS
<source>, or a byline beginning Reuters / Associated Press / AP / AFP). An
entry with no known agency is dropped.
"""
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from skills.grounded import store

UA = "Mozilla/5.0 (X11; Linux aarch64) Chip/1.0 (+personal news reader)"
MIN_ARTICLE_CHARS = 400
_DROP = re.compile(r"^(utm_.*|ocid|at_.*|cmpid)$", re.I)
_BYLINE = re.compile(r"^\s*(?:by\s+)?(Reuters|Associated Press|AP|AFP)\b", re.I)
_AGENCY_NAMES = {"reuters": "Reuters", "associated press": "AP", "ap": "AP", "afp": "AFP"}


def canonical_url(url):
    p = urlsplit(str(url).strip())
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not _DROP.match(k)]
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path, urlencode(q), ""))


def agency_for(entry, source):
    """(agency, via) or (None, None) to drop the entry."""
    if not source.get("aggregator"):
        return source.get("agency"), None
    origin = (entry.get("origin") or "").strip()
    if not origin:
        m = _BYLINE.match(entry.get("byline") or "")
        origin = m.group(1) if m else ""
    if not origin:
        return None, None
    return _AGENCY_NAMES.get(origin.lower(), origin), source.get("agency")


def extract_article(html):
    import trafilatura
    return trafilatura.extract(html, include_comments=False, include_tables=False,
                               favor_precision=True) or ""


class Fetcher:
    """Network I/O runs in threads; every database write happens on the
    calling thread (sqlite connections aren't shared across threads)."""

    def __init__(self, run, conn, global_limit=6, per_host=2, timeout=20, http_get=None):
        self.run, self.conn = run, conn
        self.product = run.product
        self._global = threading.BoundedSemaphore(global_limit)
        self._per_host, self._per_host_n = {}, per_host
        self._lock = threading.Lock()
        self.timeout = timeout
        self._http_get = http_get        # tests inject a fake

    # ── network ──
    def _host_sem(self, url):
        host = urlsplit(url).netloc.lower()
        with self._lock:
            if host not in self._per_host:
                self._per_host[host] = threading.BoundedSemaphore(self._per_host_n)
            return self._per_host[host]

    def _get(self, url, headers=None, auth=None, params=None):
        with self._global, self._host_sem(url):
            if self._http_get:
                return self._http_get(url, headers=headers, auth=auth, params=params)
            import requests
            r = requests.get(url, headers={"User-Agent": UA, **(headers or {})}, auth=auth,
                             params=params, timeout=self.timeout)
            return r.status_code, r.content

    def get_many(self, requests_):
        """[(url, kwargs)] -> [(url, status, content|None, error|None)] in order."""
        def one(item):
            url, kw = item
            try:
                status, content = self._get(url, **(kw or {}))
                return url, status, content, None
            except Exception as e:
                return url, None, None, f"{type(e).__name__}: {e}"[:300]
        if not requests_:
            return []
        with ThreadPoolExecutor(max_workers=6) as ex:
            return list(ex.map(one, requests_))

    def record(self, source_id, url, status, content, error=None):
        """fetches row + web log. Returns the raw sha or None."""
        sha = path = None
        nbytes = len(content) if content else 0
        if content and status and 200 <= status < 300:
            sha, path = store.put_raw(content)
            outcome = "ok"
        else:
            outcome = error or f"http {status}"
        self.conn.execute("INSERT INTO fetches (run_id, product, source_id, url, status_code, fetched_at, "
                          "raw_sha256, raw_path, bytes, outcome) VALUES (?,?,?,?,?,?,?,?,?,?)",
                          (self.run.run_id, self.product, source_id, url, status, store.now(), sha, path,
                           nbytes, outcome))
        self.conn.commit()
        try:
            from skills import gateway
            gateway.log_web("fetch", via=self.product, url=url, status=status, outcome=outcome, bytes=nbytes)
        except Exception:
            pass
        return sha if outcome == "ok" else None

    # ── documents ──
    def known(self, url):
        return self.conn.execute("SELECT doc_id FROM documents WHERE product=? AND canonical_url=?",
                                 (self.product, canonical_url(url))).fetchone() is not None

    def add_document(self, url, source, agency, via, title, published, text, text_source, hits=None):
        """Insert one collected document; None if the URL was seen before."""
        cu = canonical_url(url)
        if self.known(cu):
            return None
        sha, path = store.put_text(text)
        cur = self.conn.execute(
            "INSERT INTO documents (product, canonical_url, source_id, agency, via, title, published_at, "
            "first_seen_at, text_sha256, text_path, text_source, prefilter_hits, run_id, status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'collected')",
            (self.product, cu, source["id"], agency, via, title, published, store.now(), sha, path,
             text_source, ",".join(hits or []) or None, self.run.run_id))
        self.conn.commit()
        return cur.lastrowid

    # ── kinds ──
    def rss_entries(self, source):
        import feedparser
        (_, status, content, err), = self.get_many([(source["url"], {})])
        if not self.record(source["id"], source["url"], status, content, err):
            return None                                   # the source failed
        feed = feedparser.parse(content)
        out = []
        for e in feed.entries:
            src = e.get("source") or {}
            out.append({"url": e.get("link"), "title": e.get("title", ""),
                        "summary": re.sub(r"<[^>]+>", " ", e.get("summary", "")).strip(),
                        "published": e.get("published") or e.get("updated"),
                        "origin": (src.get("title") if isinstance(src, dict) else "") or "",
                        "byline": e.get("author", "")})
        return [x for x in out if x["url"]]

    def collect_articles(self, source, entries):
        """Fetch article pages for entries (already prefiltered by the
        product), extract text, and add documents. Returns doc ids."""
        todo = []
        for e in entries:
            agency, via = agency_for(e, source)
            if not agency or self.known(e["url"]):
                continue
            todo.append((e, agency, via))
        results = self.get_many([(e["url"], {}) for e, _, _ in todo])
        ids = []
        for (e, agency, via), (url, status, content, err) in zip(todo, results):
            raw = self.record(source["id"], url, status, content, err)
            text, kind = "", "article"
            if raw:
                text = extract_article(content.decode("utf-8", "replace") if isinstance(content, bytes)
                                       else content)
            if len(text) < MIN_ARTICLE_CHARS:
                text, kind = (e.get("summary") or ""), "feed_summary"
            if len(text.split()) < 6:
                continue
            did = self.add_document(url, source, agency, via, e.get("title"), e.get("published"),
                                    text, kind, e.get("hits"))
            if did:
                ids.append(did)
        return ids

    def add_api_items(self, source, items):
        """Items from a product's API adapter: dicts with url, title,
        published, text, and agency/origin (+ byline) for aggregators."""
        ids = []
        for it in items:
            agency, via = agency_for(it, source)
            if not agency or len((it.get("text") or "").split()) < 6:
                continue
            did = self.add_document(it["url"], source, agency, via, it.get("title"), it.get("published"),
                                    it["text"], "api_body", it.get("hits"))
            if did:
                ids.append(did)
        return ids

    def add_reference_file(self, path, source):
        if str(path).lower().endswith(".pdf"):
            text = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True,
                                  timeout=120).stdout.decode("utf-8", "replace")
        else:
            text = open(path, encoding="utf-8", errors="replace").read()
        return self.add_document(f"file://{path}", source, source.get("agency", "reference"), None,
                                 source.get("title") or path.rsplit("/", 1)[-1], None, text, "reference")
