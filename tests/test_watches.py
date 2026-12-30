"""Watches (Phase 5, 3 Dec 2026): NWS alerts (new / upgraded / repeat) and
page watches (watch: list | add | drop).

Standalone, no pytest, no network, no signal-cli: api.weather.gov and page
fetches are fakes, outbox.notify is captured, every file is a temp path and
every alert is invented. Exits non-zero on failure.
"""
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="watches_test_")
for k, v in {"CHIP_WATCHES_FILE": "watches.json", "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db",
             "CHIP_WEBLOG_DIR": "weblog", "CHIP_WORKLOG_DIR": "wl", "SIGNAL_SOCKET": "no.sock",
             "CHIP_TRACE_LOG": "trace.log"}.items():
    os.environ[k] = os.path.join(T, v)
os.environ["TZ"] = "America/Denver"
time.tzset()

from datetime import datetime  # noqa: E402

from skills import outbox, web_utils  # noqa: E402
from skills import watches as W  # noqa: E402
from skills.registry import SKILL_REGISTRY  # noqa: E402

SENT = []
outbox.notify = lambda *a, **k: (_ for _ in ()).throw(AssertionError("real outbox.notify called"))
outbox.direct_send = lambda *a, **k: (_ for _ in ()).throw(AssertionError("direct send called"))
FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


def notify(kind, text, urgent=False, source=None, **k):
    SENT.append((kind, text, urgent))
    return "queued"


NOW = datetime(2026, 12, 5, 12, 0).astimezone()
WHERE = "Example County, ZZ"
N = [0]


def feat(event, etn, action="NEW", phen="FZ", sig="A", severity="Moderate", urgency="Future",
         ends="2026-12-06T09:00:00-07:00", refs=(), status="Actual", mtype="Alert", vtec=True):
    N[0] += 1
    p = {"id": f"urn:oid:invented.{N[0]}", "event": event, "status": status, "messageType": mtype,
         "severity": severity, "urgency": urgency, "ends": ends, "expires": ends,
         "references": [{"identifier": r} for r in refs], "parameters": {}}
    if vtec:
        p["parameters"]["VTEC"] = [f"/O.{action}.KXXX.{phen}.{sig}.{etn:04d}.261206T0000Z-261206T1500Z/"]
    return {"properties": p}


print("classes")
check("freeze / flood / heat / severe storm mapped; statements and the rest ignored",
      [W.classify(e) for e in ("Hard Freeze Warning", "Frost Advisory", "Extreme Cold Warning", "Flash Flood Warning",
                               "Extreme Heat Watch", "Severe Thunderstorm Warning", "Tornado Watch",
                               "Flood Statement", "Dense Fog Advisory", "Freezing Fog Advisory")]
      == ["freeze", "freeze", "freeze", "flood", "heat", "severe storm", "severe storm", None, None, None])

print("NWS: new, repeat, upgrade, downgrade")
alerts = {}
out = W.evaluate([feat("Freeze Watch", 1)], alerts, NOW, WHERE)
check("a new alert: one line, what + where + until",
      [t for _, t, _ in out] == [f"NWS: Freeze Watch for {WHERE} until 9 AM tomorrow."], out)
ok1 = NOW.isoformat(timespec="seconds")
out = W.evaluate([feat("Freeze Watch", 1, action="CON")], alerts, NOW, WHERE, prev_ok=ok1)
check("a repeat / routine update of the same alert (new message id, CON) stays quiet", out == [], out)
watch_id = alerts["KXXX.FZ.A.0001"]["ids"][-1]
up = feat("Freeze Warning", 2, sig="W", urgency="Expected", refs=[watch_id])
up["properties"]["parameters"]["VTEC"].insert(0, "/O.UPG.KXXX.FZ.A.0001.261206T0000Z-261206T1500Z/")
out = W.evaluate([up], alerts, NOW, WHERE, prev_ok=ok1)
check("watch -> warning (a new VTEC event) is an upgrade",
      [t for _, t, _ in out] == [f"NWS: Freeze Watch upgraded to Freeze Warning for {WHERE} until 9 AM tomorrow."],
      out)
out = W.evaluate([feat("Frost Advisory", 3, sig="Y", urgency="Expected")], alerts, NOW, WHERE, prev_ok=ok1)
check("a downgrade to an advisory while the warning was current stays quiet", out == [], out)
flood = {}
W.evaluate([feat("Flash Flood Warning", 7, phen="FF", sig="W", severity="Severe", urgency="Immediate")],
           flood, NOW, WHERE)
out = W.evaluate([feat("Flash Flood Warning", 7, action="CON", phen="FF", sig="W", severity="Extreme",
                       urgency="Immediate")], flood, NOW, WHERE, prev_ok=ok1)
check("the same alert at higher severity is an upgrade",
      len(out) == 1 and "upgraded to Extreme severity" in out[0][1], out)
out = W.evaluate([feat("Dense Fog Advisory", 4, phen="FG", sig="Y"), feat("Heat Advisory", 5, phen="HT", sig="Y",
                                                                           status="Test"),
                  feat("Tornado Watch", 6, phen="TO", mtype="Cancel"),
                  feat("Flood Watch", 8, phen="FA", action="CAN")], {}, NOW, WHERE)
check("other classes, tests, cancels and ending VTEC actions are ignored", out == [], out)
out = W.evaluate([feat("Heat Advisory", 9, phen="HT", sig="Y", ends="2026-12-05T10:00:00-07:00")], {}, NOW, WHERE)
check("an alert already over says nothing", out == [], out)

print("NWS: the job (fake api.weather.gov)")
CALLS = []
FEEDS = {"alerts": [feat("Flood Watch", 11, phen="FA")]}


def http_get(url):
    CALLS.append(url)
    if "/points/" in url:
        return {"properties": {"county": "https://api.weather.gov/zones/county/ZZC001",
                               "forecastZone": "https://api.weather.gov/zones/forecast/ZZZ002"}}
    if "/alerts/active" in url:
        if FEEDS.get("fail"):
            raise RuntimeError("api.weather.gov: HTTP 503")
        return {"features": FEEDS["alerts"]}
    raise AssertionError(url)


LOC = {"lat": 10.0, "lon": -20.0, "name": WHERE}
sent = W.run_nws(loc=LOC, http_get=http_get, notify=notify, now=NOW)
check("zones come from /points, alerts are asked for those zones",
      CALLS[0].endswith("/points/10.0000,-20.0000") and CALLS[1].endswith("/alerts/active?zone=ZZC001,ZZZ002"),
      CALLS)
check("one urgent nws_alert through the outbox",
      SENT == [("nws_alert", f"NWS: Flood Watch for {WHERE} until 9 AM tomorrow.", True)], SENT)
SENT.clear(); CALLS.clear()
W.run_nws(loc=LOC, http_get=http_get, notify=notify, now=NOW)
check("second run: quiet, and the zones are cached", SENT == [] and len(CALLS) == 1, (SENT, CALLS))
FEEDS["alerts"] = [feat("Flood Warning", 12, phen="FA", sig="W", urgency="Expected")]
W.run_nws(loc=LOC, http_get=http_get, notify=lambda *a, **k: (SENT.append(a), "failed")[1], now=NOW)
SENT.clear()
W.run_nws(loc=LOC, http_get=http_get, notify=notify, now=NOW)
check("an alert the outbox could not take is tried again next run",
      [t for _, t, _ in SENT] == [f"NWS: Flood Watch upgraded to Flood Warning for {WHERE} until 9 AM tomorrow."],
      SENT)
FEEDS["fail"] = True
before = dict(W.load_state()["nws"]["alerts"])
web_utils_vpn = web_utils.vpn_down
code = W.run(notify=notify, http_get=http_get, fetch=lambda u: ("", {"failed": True}), vpn_down=lambda: False)
check("unreadable alerts: exit 1, saved alerts kept (no re-send storm later)",
      code == 1 and W.load_state()["nws"]["alerts"] == before and "503" in W.load_state()["nws"]["last_error"])
CALLS.clear()
check("VPN down: exit 0 and nothing fetched", W.run(http_get=http_get, vpn_down=lambda: True) == 0 and not CALLS)

print("page watches")
PAGE = ("Acme Widget 3000 In stock. Price $1,299.99 Was $1,499.00. Ships in 2 days. "
        "Model number: AW-3000 Rating 4.5 of 5")
check("price right after the phrase", W.extract(PAGE, "price") == "$1,299.99")
check("/regex/ with a group", W.extract(PAGE, r"/Rating ([\d.]+)/") == "4.5")
check("text right after a phrase", W.extract(PAGE, "Ships in") == "2 days. Model number: AW-3000 Rating 4.5 of 5")
check("a phrase not on the page is no reading", W.extract(PAGE, "Out of stock") is None)
web_utils.vpn_down = lambda: False
PAGES = {"https://shop.example.invalid/widget": PAGE}


def fetch(url):
    t = PAGES.get(url)
    return (t, {"cached": False}) if t else ("Scrape Error: 404", {"cached": False, "failed": True})


r = W.command("add https://shop.example.invalid/widget price", sender="+15550100009", fetch=fetch)
check("add: numbered, first reading shown", r.startswith("Watch 1 added: price on shop.example.invalid")
      and "Reading now: $1,299.99." in r, r)
r = W.command("add https://www.bestbuy.com/site/some-tv/123.p price", fetch=fetch)
check("a Best Buy page is added with the warning that it fails on both routes",
      "Watch 2 added" in r and "fail on both routes" in r, r)
check("a bad address is refused", "web address" in W.command("add not-a-url price"))
SENT.clear()
W.run_pages(fetch=fetch, notify=notify, now=NOW, force=True)
check("unchanged page: quiet (the Best Buy miss is counted, not announced)", SENT == [], SENT)
PAGES["https://shop.example.invalid/widget"] = PAGE.replace("$1,299.99", "$1,199.99")
W.run_pages(fetch=fetch, notify=notify, now=NOW, force=True)
check("a changed reading: one urgent line, old -> new, with the link",
      SENT[0] == ("page_watch", "Watch 1: price on shop.example.invalid changed: $1,299.99 -> $1,199.99. "
                  "https://shop.example.invalid/widget", True), SENT)
check("three misses in a row (add, then two checks): one routine note, not urgent",
      len(SENT) == 2 and SENT[1][0] == "page_watch" and SENT[1][2] is False and "Watch 2" in SENT[1][1], SENT)
SENT.clear()
W.run_pages(fetch=fetch, notify=notify, now=NOW, force=True)
check("…and only once per failing streak", SENT == [], SENT)
SENT.clear()
W.run_pages(fetch=fetch, notify=notify, now=NOW)
check("checked at most hourly", SENT == [] and W.run_pages(fetch=fetch, notify=notify, now=NOW) == [])
from skills import gateway  # noqa: E402
obs = [o["value"] for o in gateway.find_observations("price shop")]
check("readings are recorded as gateway observations", sorted(obs) == ["$1,199.99", "$1,299.99"], obs)
ls = W.command("list")
check("list: NWS status and the page watches",
      ls.startswith("NWS alerts for ") and "1. shop.example.invalid — price — $1,199.99" in ls
      and "2. bestbuy.com — price — no reading yet" in ls, ls)
check("drop removes by number", W.command("drop 2").startswith("Watch 2 dropped")
      and "bestbuy" not in W.command("list") and W.command("drop 9") == "No watch 9.")
check("watch: is a registered skill", "watch" in SKILL_REGISTRY)
web_utils.vpn_down = web_utils_vpn

print()
if FAILS:
    print(f"{len(FAILS)} FAILED:")
    for f in FAILS:
        print(" -", f)
    sys.exit(1)
print("all checks passed")
