"""
skills/job_search/net.py — polite HTTP for the job boards (27 Dec 2026)
======================================================================
Public job-board APIs only (no logins, no personal data in any request). Refuses while the VPN is down
(web_utils.vpn_blocked, like every other web path), at most ~1 request a second per host, one retry on
429/5xx, every call in the web log. Tests replace HTTP with a fake.
"""
import json
import threading
import time
from urllib.parse import urlsplit

UA = "Mozilla/5.0 (X11; Linux aarch64) chip-household-assistant/1.0"
MIN_GAP = 1.0
TIMEOUT = 25
# Hosts that share one rate limit: every Workday tenant sits behind the same edge, so tenants are paced as
# one host (a dry run: most tenants answered 429 at 1 s per tenant).
GROUPS = {"myworkdayjobs.com": 3.0}
RETRY_429 = 30            # seconds to wait before the one retry after a 429 (or its Retry-After, max 60)

_last = {}
_lock = threading.Lock()


class NetError(RuntimeError):
    pass


_RETRY_AFTER = threading.local()


def _requests(method, url, params=None, body=None, headers=None):
    import requests
    h = {"User-Agent": UA, "Accept": "application/json", **(headers or {})}
    if method == "POST":
        r = requests.post(url, json=body, params=params, headers=h, timeout=TIMEOUT)
    else:
        r = requests.get(url, params=params, headers=h, timeout=TIMEOUT)
    _RETRY_AFTER.value = r.headers.get("Retry-After")
    return r.status_code, r.content


def _retry_wait(status):
    if status != 429:
        return 5
    ra = getattr(_RETRY_AFTER, "value", None)
    try:
        return max(5, min(60, int(ra)))
    except (TypeError, ValueError):
        return RETRY_429


HTTP = _requests          # tests replace: fn(method, url, params, body, headers) -> (status, bytes)
SLEEP = time.sleep


def _pace_key(host):
    for dom, gap in GROUPS.items():
        if host == dom or host.endswith("." + dom):
            return dom, gap
    return host, MIN_GAP


def _wait(host):
    key, min_gap = _pace_key(host)
    with _lock:
        gap = min_gap if MIN_GAP else 0          # MIN_GAP = 0 (tests) turns pacing off
        gap = gap - (time.time() - _last.get(key, 0))
        _last[key] = time.time() + max(0, gap)
    if gap > 0:
        SLEEP(gap)


def _log(event, url, outcome, ms):
    try:
        from skills.gateway import log_web
        log_web(event, url=url[:300], via="jobs", outcome=outcome, ms=ms)
    except Exception:
        pass


def request(method, url, params=None, body=None, headers=None, want="json"):
    if HTTP is _requests:
        try:
            from skills.web_utils import vpn_blocked
            if vpn_blocked():
                raise NetError("the VPN is down; web reads are refused")
        except ImportError:
            pass
    host = urlsplit(url).netloc.lower()
    for attempt in (1, 2):
        _wait(host)
        t0 = time.time()
        try:
            status, content = HTTP(method, url, params, body, headers)
        except NetError:
            raise
        except Exception as e:
            _log("jobs_fetch", url, f"{type(e).__name__}", int((time.time() - t0) * 1000))
            if attempt == 2:
                raise NetError(f"{type(e).__name__}: {str(e)[:150]}")
            continue
        ms = int((time.time() - t0) * 1000)
        if status in (429, 500, 502, 503, 504) and attempt == 1:
            _log("jobs_fetch", url, f"http {status}, retrying", ms)
            SLEEP(_retry_wait(status))
            continue
        _log("jobs_fetch", url, "ok" if status == 200 else f"http {status}", ms)
        if status != 200:
            raise NetError(f"http {status}")
        if want == "json":
            try:
                return json.loads(content)
            except ValueError:
                raise NetError("not JSON")
        return content.decode("utf-8", "replace") if isinstance(content, bytes) else str(content)
    raise NetError("no answer")


def get_json(url, params=None):
    return request("GET", url, params=params)


def post_json(url, body):
    return request("POST", url, body=body, headers={"Content-Type": "application/json"})


def get_text(url):
    return request("GET", url, want="text", headers={"Accept": "text/html,text/plain,*/*"})
