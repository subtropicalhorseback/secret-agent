"""
skills/watches.py — watches: NWS alerts for the home county, and page/price watches
====================================================================================
Added 3 Dec 2026 (Phase 5). Code only: no model call anywhere in this file.

NWS ALERTS. Every 15 minutes (config/jobs.yaml `watches`) the active alerts
for the home county come from api.weather.gov (keyless). The location is the
household's own config — `location:` (lat, lon, name) in config/brief.yaml,
the same block the morning brief's weather uses; the county and forecast
zones are looked up from it once and cached. Only four classes are watched:
freeze, flood, heat, severe storm (CLASSES; every other event is ignored).

An alert reaches the admin ONLY when it is new or upgraded:
  * identity is the VTEC event (office.phenomenon.significance.number), so a
    routine update or extension of the same alert (CON/EXT, a new message id)
    stays quiet; without VTEC, the message `references` chain;
  * upgraded = a higher rank than what the admin was last told for that alert
    or its predecessor (watch -> warning -> emergency, then severity, then
    urgency). A watch upgraded to a warning is a new VTEC event, so it is
    matched to the same-class alert(s) present in the last good fetch;
  * a downgrade, a repeat, or a re-issue at the same rank stays quiet.
One short plain-text line per alert (what, where, until when) goes to Chip's
outbox as an urgent event. State: data/watches.json (CHIP_WATCHES_FILE).

PAGE WATCHES. `watch: list | add <url> <what> | drop <n>` (admin). Each watch
is fetched at most hourly through the gateway's plain HTTP path
(gateway.fetch -> web_utils.scrape_url, logged to the web log and page cache).
Scheduled checks never use the home route: when the VPN is down they wait.
Change is decided by code: <what> as /regex/, else the text right after the
phrase <what> (a price there if there is one), else the first price on the
page when <what> asks for a price. A change between two readings is one
urgent line; a page that can't be read (or no longer shows <what>) for three
checks in a row is one routine note. Readings are also recorded as gateway
observations, so Chip can answer "what was it last time" without a fetch.

Run: venv/bin/python3 skills/watches.py --run [--dry-run]
"""
import fcntl
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from urllib.parse import urlparse

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from chip_config import WORKSPACE  # noqa: E402
from skills.registry import register  # noqa: E402

NWS = "https://api.weather.gov"
NWS_HEADERS = {"User-Agent": "chip-household-assistant/1.0", "Accept": "application/geo+json"}
ZONES_MAX_AGE = 30 * 86400           # re-look-up the county/forecast zones monthly
KEEP_AFTER_END = 2 * 86400           # forget an alert two days after it ends or was last seen

# Event name -> class. Statements are follow-ups to an alert, never an alert.
CLASSES = [
    ("freeze", re.compile(r"\bfreeze\b|\bfrost\b|\bcold\b|wind chill", re.I)),
    ("flood", re.compile(r"\bflood", re.I)),
    ("heat", re.compile(r"\bheat\b", re.I)),
    ("severe storm", re.compile(r"severe thunderstorm|\btornado\b", re.I)),
]
STATEMENT = re.compile(r"\bstatement\b", re.I)
LEVELS = [(re.compile(r"\bemergency\b", re.I), 4), (re.compile(r"\bwarning\b", re.I), 3),
          (re.compile(r"\bwatch\b", re.I), 2), (re.compile(r"\badvisory\b", re.I), 1)]
SIG_FOR_LEVEL = {4: "W", 3: "W", 2: "A", 1: "Y"}
SEVERITY = {"Minor": 1, "Moderate": 2, "Severe": 3, "Extreme": 4}
URGENCY = {"Future": 1, "Expected": 2, "Immediate": 3}
VTEC_RX = re.compile(r"/O\.([A-Z]{3})\.([A-Z]{4})\.([A-Z]{2})\.([A-Z])\.(\d{4})\.")
ENDING = {"CAN", "EXP", "UPG"}

PAGE_EVERY = 55 * 60                 # page watches: at most hourly (the job runs every 15 min)
PAGE_MISS_ALERT = 3                  # consecutive unreadable checks before one note
MAX_PAGE_WATCHES = 20
PRICE = re.compile(r"(?<![\w.])(?:US\s?)?\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{2}))?(?![\d,])")
WANTS_PRICE = re.compile(r"price|cost|\$", re.I)
WALLED = {"bestbuy.com": ("Best Buy product pages fail on both routes (VPN and home), so this "
                          "watch will probably never get a reading.")}


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


# ─── state (data/watches.json, flock'd: the coordinator and the job both write) ─

def state_path():
    return os.getenv("CHIP_WATCHES_FILE") or f"{WORKSPACE}/data/watches.json"


def _empty():
    return {"nws": {"alerts": {}}, "pages": [], "next_id": 1}


class _lock:
    def __enter__(self):
        p = state_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        self._fh = open(p + ".lock", "w")
        fcntl.flock(self._fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            fcntl.flock(self._fh, fcntl.LOCK_UN)
            self._fh.close()
        except Exception:
            pass


def _read():
    try:
        with open(state_path()) as f:
            st = json.load(f)
    except FileNotFoundError:
        return _empty()
    base = _empty()
    base.update(st)
    base["nws"].setdefault("alerts", {})
    return base


def load_state():
    with _lock():
        return _read()


def modify_state(fn):
    """Read-modify-write under one lock; fn edits the dict in place and may
    return a value, which is returned."""
    with _lock():
        st = _read()
        out = fn(st)
        p = state_path()
        tmp = p + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f, indent=1)
        os.replace(tmp, p)
        return out


# ─── time words ───────────────────────────────────────────────────────────────

def _local(iso):
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.astimezone()).astimezone()


def _clock(dt):
    return dt.strftime("%-I:%M %p").replace(":00 ", " ")


def when_words(dt, now):
    """'9 AM today', '6:30 PM tomorrow', 'Sat 5 Dec 9 AM'."""
    if dt is None:
        return "further notice"
    d, today = dt.date(), now.date()
    if d == today:
        return f"{_clock(dt)} today"
    if d == today + timedelta(days=1):
        return f"{_clock(dt)} tomorrow"
    return f"{dt:%a} {dt.day} {dt:%b} {_clock(dt)}"


# ─── NWS: classify, identify, decide ──────────────────────────────────────────

def classify(event):
    if not event or STATEMENT.search(event):
        return None
    for name, rx in CLASSES:
        if rx.search(event):
            return name
    return None


def level(event):
    for rx, n in LEVELS:
        if rx.search(event or ""):
            return n
    return 0


def rank(p):
    return [level(p.get("event")), SEVERITY.get(p.get("severity"), 0), URGENCY.get(p.get("urgency"), 0)]


def vtec_key(p):
    """('KXXX.FZ.W.0003', 'NEW') from the alert's VTEC; (None, 'ending') when
    every VTEC on it is a cancel/expiry/upgrade-away; (None, None) without VTEC."""
    found = []
    for s in (p.get("parameters") or {}).get("VTEC") or []:
        m = VTEC_RX.search(str(s))
        if m:
            found.append(m.groups())
    if not found:
        return None, None
    live = [g for g in found if g[0] not in ENDING]
    if not live:
        return None, "ending"
    want = SIG_FOR_LEVEL.get(level(p.get("event")))
    g = next((g for g in live if g[3] == want), live[0])
    return f"{g[1]}.{g[2]}.{g[3]}.{g[4]}", g[0]


def evaluate(features, alerts, now, where, prev_ok=None):
    """Pure decision step. `alerts` (the saved per-alert state) is updated in
    place. prev_ok: when the last good fetch was (an alert seen then is what
    the admin's current picture holds). Returns [(key, text, previous_told)]:
    one line per alert the admin should hear about."""
    current = {}
    for f in features or []:
        p = f.get("properties") or f
        if p.get("status") != "Actual" or p.get("messageType") == "Cancel":
            continue
        cls = classify(p.get("event"))
        if not cls:
            continue
        key, action = vtec_key(p)
        if action == "ending":
            continue
        refs = [r.get("identifier") for r in (p.get("references") or []) if r.get("identifier")]
        if key is None:                       # no VTEC: follow the references chain
            key = next((k for k, s in alerts.items() if set(refs) & set(s.get("ids", []))), None) \
                or f"id:{p.get('id')}"
        rk = rank(p)
        if key in current and current[key]["rank"] >= rk:
            continue
        current[key] = {"class": cls, "event": p.get("event"), "rank": rk, "refs": refs,
                        "id": p.get("id"), "severity": p.get("severity"), "urgency": p.get("urgency"),
                        "ends": p.get("ends") or p.get("expires")}
    out = []
    stamp = now.isoformat(timespec="seconds")
    ok = _local(prev_ok)
    before = set(alerts)                      # only alerts known before this fetch can be predecessors
    in_last = {k for k in before if ok and (_local(alerts[k].get("last_seen")) or ok - timedelta(1)) >= ok}
    for key, a in current.items():
        old = alerts.get(key)
        end = _local(a["ends"])
        until = when_words(end, now)
        text, prev = None, (old or {}).get("told")
        if old:
            told = prev
            if prev is None or a["rank"] > prev:
                told = a["rank"]
                if a["event"] != old.get("event"):
                    text = f"NWS: {old.get('event')} upgraded to {a['event']} for {where} until {until}."
                else:
                    text = (f"NWS: {a['event']} for {where} upgraded to {a['severity']} severity, "
                            f"{a['urgency']} urgency, until {until}.")
            entry = old
        else:
            preds = [alerts[k] for k in before if alerts[k].get("class") == a["class"] and (
                     k in in_last or set(a["refs"]) & set(alerts[k].get("ids", [])))]
            best = max(preds, key=lambda s: s.get("told") or [0, 0, 0], default=None)
            if best and a["rank"] <= (best.get("told") or [0, 0, 0]):
                told = best.get("told")                         # a re-issue or a downgrade: quiet
            elif best:
                told = a["rank"]
                text = f"NWS: {best.get('event')} upgraded to {a['event']} for {where} until {until}."
            else:
                told = a["rank"]
                text = f"NWS: {a['event']} for {where} until {until}."
            entry = alerts[key] = {"first_seen": stamp, "ids": []}
        if end is not None and end <= now:
            text = None                                         # already over: nothing to say
        ids = entry.get("ids", [])
        entry.update({"class": a["class"], "event": a["event"], "rank": a["rank"], "told": told,
                      "ends": a["ends"], "last_seen": stamp,
                      "ids": ids if a["id"] in ids else (ids + [a["id"]])[-10:]})
        if text:
            out.append((key, text, prev))
    for key in list(alerts):
        s = alerts[key]
        last = max(filter(None, [_local(s.get("ends")), _local(s.get("last_seen"))]), default=None)
        if last is None or (now - last).total_seconds() > KEEP_AFTER_END:
            del alerts[key]
    return out


# ─── NWS: fetch ───────────────────────────────────────────────────────────────

def home_location():
    """The household's location: config/brief.yaml `location:` (gitignored)."""
    import chip_config
    loc = (chip_config.load_yaml_config("brief") or {}).get("location") or {}
    if loc.get("lat") is None or loc.get("lon") is None:
        raise RuntimeError("no home location: set location.lat/lon/name in config/brief.yaml")
    return {"lat": float(loc["lat"]), "lon": float(loc["lon"]), "name": str(loc.get("name") or "home")}


def _http_json(url, http_get=None):
    if http_get:
        return http_get(url)
    import requests
    last = None
    for attempt in range(2):
        try:
            r = requests.get(url, headers=NWS_HEADERS, timeout=20)
            if r.status_code == 200:
                return r.json()
            last = RuntimeError(f"HTTP {r.status_code}")
            if r.status_code < 500:
                break
        except Exception as e:
            last = e
        if attempt == 0:
            time.sleep(3)
    raise RuntimeError(f"api.weather.gov: {type(last).__name__}: {str(last)[:120]}")


def zones(loc, nws_state, now, http_get=None):
    """County + forecast zone for the location, cached for a month."""
    tag = f"{loc['lat']:.4f},{loc['lon']:.4f}"
    z, at = nws_state.get("zones"), _local(nws_state.get("zones_at"))
    if z and nws_state.get("zones_for") == tag and at and (now - at).total_seconds() < ZONES_MAX_AGE:
        return z
    try:
        p = _http_json(f"{NWS}/points/{tag}", http_get)["properties"]
        z = [u.rstrip("/").rsplit("/", 1)[-1] for u in (p.get("county"), p.get("forecastZone")) if u]
    except Exception:
        if nws_state.get("zones") and nws_state.get("zones_for") == tag:
            return nws_state["zones"]                           # keep the old zones over none
        raise
    if not z:
        raise RuntimeError("api.weather.gov: no zones for the home location")
    nws_state.update(zones=z, zones_at=now.isoformat(timespec="seconds"), zones_for=tag)
    return z


def run_nws(loc=None, http_get=None, notify=None, now=None, dry_run=False):
    """One check. Returns the lines sent (or that would be). Raises when the
    alerts could not be read (the job then counts a failure)."""
    loc = loc or home_location()
    now = now or datetime.now().astimezone()
    snap = load_state()["nws"]
    z = zones(loc, snap, now, http_get)
    feats = _http_json(f"{NWS}/alerts/active?zone={','.join(z)}", http_get).get("features") or []
    result = {}

    def _apply(st):
        nws = st["nws"]
        nws.update({k: snap[k] for k in ("zones", "zones_at", "zones_for") if k in snap})
        result["out"] = evaluate(feats, nws["alerts"], now, loc["name"], prev_ok=nws.get("last_ok"))
        nws.update(last_ok=now.isoformat(timespec="seconds"), last_count=len(feats))
        nws.pop("last_error", None)
    if dry_run:
        st = load_state()
        _apply(st)
    else:
        modify_state(_apply)
    out = result["out"]
    if dry_run:
        for _, text, _ in out:
            print(f"(dry run, not sent) {text}")
        return [t for _, t, _ in out]
    if notify is None:
        from skills import outbox
        notify = outbox.notify
    failed = {}
    for key, text, prev in out:
        if notify("nws_alert", text, urgent=True, source="watches") == "failed":
            failed[key] = prev
    if failed:                                                  # not delivered: try again next run
        def _undo(st):
            al = st["nws"]["alerts"]
            for k, prev in failed.items():
                if k not in al:
                    continue
                if prev is None:
                    del al[k]                                   # never told: it is new again next run
                else:
                    al[k]["told"] = prev
        modify_state(_undo)
    return [t for _, t, _ in out]


# ─── page watches ─────────────────────────────────────────────────────────────

def _host(url):
    return urlparse(url).netloc.lower().removeprefix("www.")


def _walled(url):
    h = _host(url)
    return next((note for dom, note in WALLED.items() if h == dom or h.endswith("." + dom)), None)


def _price(m):
    whole = m.group(1)
    return f"${whole}.{m.group(2)}" if m.group(2) else f"${whole}"


def extract(text, what):
    """The reading <what> asks for, or None. Code only."""
    t = " ".join((text or "").split())
    w = " ".join((what or "").split())
    if not t or not w:
        return None
    if len(w) > 2 and w.startswith("/") and w.endswith("/"):
        try:
            m = re.search(w[1:-1], t, re.I)
        except re.error:
            return None
        if not m:
            return None
        return (m.group(1) if m.groups() and m.group(1) is not None else m.group(0)).strip()[:120] or None
    i = t.lower().find(w.lower())
    if i >= 0:
        after = t[i + len(w): i + len(w) + 200]
        m = PRICE.search(after)
        if m:
            return _price(m)
        if WANTS_PRICE.search(w):
            before = list(PRICE.finditer(t[max(0, i - 120): i]))
            if before:
                return _price(before[-1])
        near = after.strip(" :-–—|")[:80].strip()
        return near or None
    if WANTS_PRICE.search(w):
        m = PRICE.search(t)
        return _price(m) if m else None
    return None


def _gateway_fetch(url):
    from skills import gateway
    return gateway.fetch(url, kind="price", fresh=True)


def check_page(w, fetch=None):
    """Fetch one watch's page and read it. {'value': str} or {'error': str}."""
    try:
        text, meta = (fetch or _gateway_fetch)(w["url"])
    except Exception as e:
        return {"error": f"{type(e).__name__}: {str(e)[:100]}"}
    if not meta or meta.get("failed") or meta.get("live_failed") or meta.get("cached"):
        return {"error": str((meta or {}).get("live_failed") or text or "fetch failed")[:120]}
    v = extract(text, w["what"])
    if v is None:
        return {"error": f"'{w['what']}' not found on the page"}
    return {"value": v}


def apply_result(w, res, now):
    """Update one watch from a check. Returns (text, urgent) or None."""
    w["last_checked"] = now.isoformat(timespec="seconds")
    if "error" in res:
        w["misses"] = int(w.get("misses", 0)) + 1
        w["last_error"] = res["error"]
        if w["misses"] == PAGE_MISS_ALERT:
            return (f"Watch {w['id']} ({w['what']}, {_host(w['url'])}): no reading for "
                    f"{PAGE_MISS_ALERT} checks in a row: {res['error']}", False)
        return None
    w["misses"] = 0
    w.pop("last_error", None)
    old, new = w.get("value"), res["value"]
    w["value"] = new
    if old is None:                                            # the first reading is the baseline
        w["value_at"] = w["last_checked"]
        return None
    if new != old:
        w["value_at"] = w["last_checked"]
        return (f"Watch {w['id']}: {w['what']} on {_host(w['url'])} changed: {old} -> {new}. {w['url']}", True)
    return None


def _observe(w):
    try:
        from skills import gateway
        gateway.record_observation(f"{w['what']} ({_host(w['url'])})", w["value"],
                                   kind="price" if str(w["value"]).startswith("$") else "default",
                                   source_url=w["url"], owner="watches", request_id=f"watch-{w['id']}")
    except Exception as e:
        log(f"observation not recorded: {type(e).__name__}")


def run_pages(fetch=None, notify=None, now=None, dry_run=False, force=False):
    now = now or datetime.now().astimezone()
    due = []
    for w in load_state()["pages"]:
        at = _local(w.get("last_checked"))
        if force or at is None or (now - at).total_seconds() >= PAGE_EVERY:
            due.append(w)
    if not due:
        return []
    results = {w["id"]: check_page(w, fetch) for w in due}
    msgs, changed = [], []

    def _apply(st):
        for w in st["pages"]:
            if w["id"] in results:
                before = w.get("value")
                m = apply_result(w, results[w["id"]], now)
                if m:
                    msgs.append(m)
                if w.get("value") is not None and w.get("value") != before:
                    changed.append(dict(w))
    if dry_run:
        _apply(load_state())
        for text, _ in msgs:
            print(f"(dry run, not sent) {text}")
        return [t for t, _ in msgs]
    modify_state(_apply)
    for w in changed:
        _observe(w)
    if notify is None:
        from skills import outbox
        notify = outbox.notify
    for text, urgent in msgs:
        notify("page_watch", text, urgent=urgent, source="watches")
    return [t for t, _ in msgs]


# ─── the job ──────────────────────────────────────────────────────────────────

def run(dry_run=False, notify=None, http_get=None, fetch=None, vpn_down=None):
    """Returns the exit code: 1 only when the NWS alerts could not be read."""
    if vpn_down is None:
        from skills.web_utils import vpn_down
    if vpn_down():
        log("VPN down: no checks this run (scheduled jobs never use the home route)")
        return 0
    code = 0
    try:
        sent = run_nws(http_get=http_get, notify=notify, dry_run=dry_run)
        log(f"nws ok: {len(sent)} line(s){' (dry run)' if dry_run else ''}")
    except Exception as e:
        code = 1
        log(f"nws failed: {e}")
        if not dry_run:
            def _err(st):
                st["nws"]["last_error"] = f"{datetime.now():%Y-%m-%d %H:%M} {str(e)[:160]}"
            try:
                modify_state(_err)
            except Exception:
                pass
    try:
        lines = run_pages(fetch=fetch, notify=notify, dry_run=dry_run)
        if lines:
            log(f"pages: {len(lines)} line(s)")
    except Exception as e:
        log(f"page watches failed: {type(e).__name__}: {str(e)[:160]}")
    return code


# ─── watch: list | add <url> <what> | drop <n> ────────────────────────────────

USAGE = ("watch: list — what is being watched\n"
         "watch: add <url> <what> — watch a page; <what> is the phrase the reading follows "
         "(e.g. price), or /regex/\n"
         "watch: drop <n> — stop watch n")


def list_text(now=None):
    now = now or datetime.now().astimezone()
    st = load_state()
    nws = st["nws"]
    try:
        where = home_location()["name"]
    except Exception:
        where = "home (no location set in config/brief.yaml)"
    lines = [f"NWS alerts for {where} ({', '.join(c for c, _ in CLASSES)}):"]
    ok = _local(nws.get("last_ok"))
    if not ok:
        lines.append("  not checked yet")
    else:
        live = [s for s in nws.get("alerts", {}).values()
                if (_local(s.get("last_seen")) or now) >= ok and (_local(s.get("ends")) or now) >= now]
        lines.append(f"  last checked {when_words(ok, now)}; "
                     + ("; ".join(f"{s['event']} until {when_words(_local(s.get('ends')), now)}" for s in live)
                        if live else "none active"))
    if nws.get("last_error"):
        lines.append(f"  last error: {nws['last_error']}")
    pages = st["pages"]
    if not pages:
        lines.append("Page watches: none. " + USAGE.splitlines()[1])
    else:
        lines.append("Page watches:")
        for w in pages:
            v = w.get("value")
            got = (f"{v} (since {when_words(_local(w.get('value_at')), now)})" if v is not None
                   else "no reading yet")
            err = f"; last check failed: {w['last_error']}" if w.get("last_error") else ""
            lines.append(f"  {w['id']}. {_host(w['url'])} — {w['what']} — {got}{err}")
    return "\n".join(lines)


def add(url, what, by="", fetch=None, now=None):
    """Add a watch and take its first reading. Returns the reply text."""
    now = now or datetime.now().astimezone()
    url, what = (url or "").strip(), " ".join((what or "").split())
    if not re.match(r"^https?://[^\s/]+\.[^\s/]+", url):
        return "That doesn't look like a web address (http:// or https://).\n" + USAGE
    if not what:
        return "Say what to watch after the address, e.g. price.\n" + USAGE

    def _add(st):
        if len(st["pages"]) >= MAX_PAGE_WATCHES:
            return None
        w = {"id": int(st.get("next_id", 1)), "url": url, "what": what, "added_by": by,
             "added_at": now.isoformat(timespec="seconds")}
        st["next_id"] = w["id"] + 1
        st["pages"].append(w)
        return w
    w = modify_state(_add)
    if w is None:
        return f"Already {MAX_PAGE_WATCHES} page watches; drop one first."
    reply = [f"Watch {w['id']} added: {what} on {_host(url)}, checked hourly."]
    from skills.web_utils import vpn_down
    if vpn_down():
        reply.append("The VPN is down, so the first reading waits for it.")
    else:
        res = check_page(w, fetch)

        def _first(st):
            for x in st["pages"]:
                if x["id"] == w["id"]:
                    apply_result(x, res, now)
                    return dict(x)
        x = modify_state(_first) or {}
        if "value" in res:
            reply.append(f"Reading now: {res['value']}.")
            _observe(x)
        else:
            reply.append(f"First check got no reading: {res['error']}.")
    note = _walled(url)
    if note:
        reply.append(note)
    return " ".join(reply)


def drop(n):
    try:
        wid = int(str(n).strip().lstrip("#"))
    except ValueError:
        return "Give the watch number from watch: list."

    def _drop(st):
        for i, w in enumerate(st["pages"]):
            if w["id"] == wid:
                return st["pages"].pop(i)
    w = modify_state(_drop)
    return f"Watch {wid} dropped ({w['what']} on {_host(w['url'])})." if w else f"No watch {wid}."


def command(payload, sender="", fetch=None):
    p = (payload or "").strip()
    verb, _, rest = p.partition(" ")
    verb = verb.lower().rstrip(":")
    if verb in ("", "list", "ls", "status"):
        return list_text()
    if verb == "add":
        url, _, what = rest.strip().partition(" ")
        return add(url, what, by=str(sender)[-4:], fetch=fetch)
    if verb in ("drop", "remove", "rm", "delete", "del", "stop"):
        return drop(rest)
    return USAGE


@register("watch", help="Watches: watch: list | add <url> <what> | drop <n>")
async def handle_watch(session, sender, clean_text, rag_context, history):
    import asyncio
    return await asyncio.to_thread(command, clean_text, sender), False


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="NWS alert + page watches (one pass)")
    ap.add_argument("--run", action="store_true", help="check NWS alerts and due page watches")
    ap.add_argument("--dry-run", action="store_true", help="print what would be sent; save and send nothing")
    ap.add_argument("--list", action="store_true", help="print the watch list")
    a = ap.parse_args()
    if a.list:
        print(list_text())
        sys.exit(0)
    if not (a.run or a.dry_run):
        ap.print_help()
        sys.exit(2)
    sys.exit(run(dry_run=a.dry_run))
