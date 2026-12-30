"""Morning brief on the grounded core (spec 6; amendments A3, A6; tests B1–B6).

Standalone, no pytest, no network, no real models: feeds, pages, instrument
APIs, Yahoo Finance, the citations model, the tagger, the judges, the
composer, the embedder and Signal are fakes. Every store is a temp dir; all
data is invented. Exits non-zero on failure.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import types
from datetime import date, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="brief_")
for k, v in {"CHIP_GROUNDED_DB": "g.db", "CHIP_GROUNDED_DIR": "files", "CHIP_GROUNDED_DATA_ROOT": "data",
             "CHIP_BRIEF_DATA_DIR": "data/brief", "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEBLOG_DIR": "weblog",
             "CHIP_WEB_DB": "web.db", "CHIP_WORKLOG_DIR": "wl", "CHIP_CALL_LOG": "calls.log"}.items():
    os.environ[k] = os.path.join(T, v)

from skills import documents  # noqa: E402
from skills.brief import config as bconfig, instruments, pipeline, prefilter, select  # noqa: E402
from skills.grounded import entities, runs, store  # noqa: E402
import skills.brief_tools as brief_tools  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


CFG = bconfig.load({
    "shadow": False,
    "location": {"lat": 40.0, "lon": -100.0, "county_fips": "00000", "precip_station": "KXXX"},
    "page_profile": "letter",
    "instruments": {"futures": {"widget": {"symbol": "XX=F", "label": "Widget futures"}},
                    "hay": [{"state": "Nebraska", "kinds": ["other"], "labels": {"other": "Hay, grass/other (Nebraska)"}}],
                    "cash": [{"name": "commodity_a", "label": "Commodity A cash", "report_id": 9999,
                              "filters": {"class_description": "WIDGET", "grade_description": "Total all grades"}}]},
    "interests": [
        {"id": "ag_policy", "label": "Ag policy", "priority": 0.95, "min_features": 1, "words": 60,
         "keywords": ["blight", "USDA"]},
        {"id": "world", "label": "World", "priority": 0.6, "min_features": 1, "words": 80, "catch_all": True,
         "keywords": ["flood", "summit"], "exclude_keywords": ["football"]},
        {"id": "ai_gen", "label": "AI", "priority": 0.6, "min_features": 2, "words": 60, "keywords": ["chatbot"]},
        {"id": "us_substance", "label": "United States", "priority": 0.7, "min_features": 1, "words": 60,
         "keywords": ["Congress"], "drop_if_feature": "electoral_meta"}],
    "sources": [{"id": "wire_rss", "kind": "rss", "url": "https://feeds.example.invalid/world.xml", "agency": "Wire One",
                 "interests": ["world", "ag_policy", "ai_gen"]},
                {"id": "dead_rss", "kind": "rss", "url": "https://dead.example.invalid/us.xml", "agency": "Wire Two",
                 "interests": ["us_substance"]}]})

print("B1 prefilter")
picked = prefilter.select([{"title": "Flood hits the delta", "summary": ""},
                           {"title": "Football summit ends", "summary": ""},
                           {"title": "USDA expands blight response", "summary": ""},
                           {"title": "Cooking tips", "summary": ""}], CFG["interests"], 10)
check("keywords pick articles and exclusions drop them",
      [p["title"] for p in picked] == ["USDA expands blight response", "Flood hits the delta"], picked)
check("…ranked by priority × hits", picked[0]["hits"] == ["ag_policy"])
broad = prefilter.select([{"title": "Cooking tips", "summary": ""}, {"title": "A quiet day in parliament",
                                                                    "summary": ""}], CFG["interests"], 10, ["world"])
check("a catch-all interest takes the news broadly from its sources (exclusions still apply)",
      [p["title"] for p in broad] == ["Cooking tips", "A quiet day in parliament"] and
      prefilter.select([{"title": "Football summit", "summary": ""}], CFG["interests"], 10, ["world"]) == [])

ARTS = {
    "https://news.example.invalid/flood": ("Flood hits the delta",
        ["Floodwaters covered 1,200 square kilometres of the delta region on Monday, the agency said.",
         "The river crested at 9.5 metres at the main gauge, officials reported on Monday.",
         "Relief teams moved 3,400 residents to shelters by Monday evening, the ministry said."]),
    "https://news.example.invalid/blight": ("USDA expands blight response",
        ["The USDA said it would open a second sterile fly facility with 228 new positions.",
         "The department reported 14 new blight detections in the border zone last week.",
         "Officials said inspections at border crossings would continue through December."]),
    "https://news.example.invalid/summit": ("Leaders meet at trade summit",
        ["Leaders of 12 countries signed a trade framework at the summit on Tuesday.",
         "The framework cuts tariffs on 40 product lines over five years, the statement said."]),
}
RSS = ("<?xml version='1.0'?><rss version='2.0'><channel><title>Wire</title>" +
       "".join(f"<item><title>{t}</title><link>{u}</link><description>{t}</description>"
               f"<pubDate>Mon, 07 Jan 2030 05:00:00 GMT</pubDate></item>" for u, (t, _) in ARTS.items()) +
       "<item><title>Football summit</title><link>https://news.example.invalid/fb</link><description>x</description></item>"
       "</channel></rss>")
NWS_POINT = {"properties": {"forecast": "https://api.weather.gov/gridpoints/X/1,1/forecast",
                            "observationStations": "https://api.weather.gov/gridpoints/X/1,1/stations"}}
NWS_FC = {"properties": {"periods": [
    {"startTime": "2030-01-07T06:00:00-06:00", "isDaytime": True, "temperature": 57, "shortForecast": "Sunny"},
    {"startTime": "2030-01-07T18:00:00-06:00", "isDaytime": False, "temperature": 36, "shortForecast": "Clear"},
    {"startTime": "2030-01-08T06:00:00-06:00", "isDaytime": True, "temperature": 60, "shortForecast": "Cloudy"},
    {"startTime": "2030-01-08T18:00:00-06:00", "isDaytime": False, "temperature": 41, "shortForecast": "Rain"}]}}
NWS_OBS = {"features": [{"properties": {"timestamp": "2030-01-07T05:00:00+00:00",
                                        "precipitationLastHour": {"value": 2.54}}}]}
USDM = [{"mapDate": "2030-01-01T00:00:00", "d0": 100.0, "d1": 57.68, "d2": 0.0, "d3": 0.0, "d4": 0.0}]
CPC = ("<html><body><p>ENSO DIAGNOSTIC DISCUSSION issued by CLIMATE PREDICTION CENTER 3 January 2030</p>"
       "<p>ENSO Alert System Status: La Niña Advisory</p>\n\n<p>Synopsis: La Niña is favored to continue.</p>"
       "\n\n</body></html>")
def _hay_pdf():
    from fpdf import FPDF
    pdf = FPDF(); pdf.add_page(); pdf.set_font("Courier", "", 7)
    for line in ("Prices Received for Hay by Type - States: December 2029 with Comparisons ........ 18",
                 "Nebraska ............. 1.00 2.00 3.00",
                 "Prices Received for Hay by Type - States and United States: December 2029 with Comparisons",
                 "                 All hay              Alfalfa hay              Other hay",
                 "Kansas ............ 116.00 123.00 119.00 123.00 127.00 128.00 103.00 105.00 106.00",
                 "Nebraska ............. 153.00 144.00 147.00 229.00 230.00 225.00 132.00 120.00 125.00"):
        pdf.cell(0, 5, line, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())
HAY_PDF = _hay_pdf()
HTTP = []


def fake_http(url, headers=None, auth=None, params=None):
    HTTP.append(url)
    if url == "https://feeds.example.invalid/world.xml":
        return 200, RSS.encode()
    if url.startswith("https://dead."):
        return 503, b""
    if url in ARTS:
        t, sents = ARTS[url]
        return 200, ("<html><body><article><h1>" + t + "</h1>" + "".join(f"<p>{s}</p>" for s in sents * 3)
                     + "</article></body></html>").encode()
    if "/points/" in url:
        return 200, json.dumps(NWS_POINT).encode()
    if url.endswith("/forecast"):
        return 200, json.dumps(NWS_FC).encode()
    if "/observations" in url:
        return 200, json.dumps(NWS_OBS).encode()
    if "usdmdataservices" in url:
        return 200, json.dumps(USDM).encode()
    if "cpc.ncep" in url:
        return 200, CPC.encode()
    if "datamart.ams.usda.gov" in url and "/Detail" in url:
        price = {"01/06/2030": "219.06", "12/30/2029": "216.00", "12/09/2029": "210.00"}[url.rsplit("=", 1)[1]]
        return 200, json.dumps({"results": [
            {"class_description": "WIDGET", "grade_description": "Over 80%", "weighted_avg_price": "1.00"},
            {"class_description": "WIDGET", "grade_description": "Total all grades", "weighted_avg_price": price,
             "head_count": "37,429"}]}).encode()
    if "datamart.ams.usda.gov" in url:
        return 200, json.dumps({"results": [{"report_date": d} for d in
                                            ("01/06/2030", "12/30/2029", "12/16/2029", "12/09/2029")]}).encode()
    if url.endswith("/publication/agricultural-prices"):
        return 200, b'<a href="/sites/default/release-files/1/agpr0130.pdf">Jan</a>'
    if url.endswith("agpr0130.pdf"):
        return 200, HAY_PDF
    return 404, b""


class FakeYF:
    class Ticker:
        def __init__(self, sym):
            self.sym = sym

        @property
        def info(self):                    # the quote names the contract the '=F' symbol is on
            return {"shortName": "Widget Futures,Feb-2030", "underlyingSymbol": "XX.CME"} if self.sym == "XX=F" else {}

        def history(self, period="5d"):
            import pandas as pd
            days = pd.date_range("2029-11-25", "2030-01-04", freq="D")      # 41 daily closes
            return pd.DataFrame({"Close": [150.0 + i for i in range(len(days))]}, index=days)

MODEL_CALLS = []


def x_call(msgs, system, model):
    MODEL_CALLS.append("extract")
    text = msgs[0]["content"][0]["source"]["data"]
    out, seen = [], set()
    for s in re.split(r"(?<=\.)\s+", text):
        if len(s.split()) >= 6 and s not in seen and s in text:
            seen.add(s); a = text.index(s)
            out.append(types.SimpleNamespace(type="text", text=s, citations=[types.SimpleNamespace(
                type="char_location", cited_text=s, start_char_index=a, end_char_index=a + len(s))]))
    return types.SimpleNamespace(content=out)


def j_call(prompt, schema):
    MODEL_CALLS.append("json")
    if "personal_consequence" in schema["properties"]["items"]["items"]["properties"]:
        n = len(re.findall(r"^\d+\. CLAIM:", prompt, re.M))
        yes = {"answer": True, "reason": "r"}
        no = {"answer": False, "reason": "r"}
        return {"items": [{"i": i, "personal_consequence": yes, "scope_beyond_origin": no,
                           "predicted_ripple": no, "electoral_meta": no} for i in range(1, n + 1)]}
    lines = re.findall(r"^(\d+)\. (.+)$", prompt, re.M)
    out = []
    for i, t in lines:
        tags = (["ag_policy"] if re.search(r"USDA|blight|inspections|department", t, re.I) else
                ["world"] if re.search(r"[Ff]lood|river|[Rr]elief|summit|trade|framework", t) else ["none"])
        ents = [{"name": "Delta Agency", "kind": "org"}] if "agency" in t or "ministry" in t else []
        out.append({"i": int(i), "entities": ents + [{"name": "Exampleland", "kind": "place"}],
                    "tags": tags, "event_date": "2030-01-06", "numbers": []})
    return {"items": out}


def g_call(prompt):
    n = len(re.findall(r"CLAIM:", prompt))
    return {"verdicts": [{"i": i, "verdict": "supported"} for i in range(1, n + 1)]}


def c_call(msgs, model):
    """Two stories: blocks 0–1 as one paragraph, block 2 as the next."""
    blocks = msgs[0]["content"][0]["source"]["content"]
    out = []
    for i, b in enumerate(blocks[:3]):
        text = b["text"] + (" " if i == 0 else "\n\n" if i == 1 else " ")
        out.append(types.SimpleNamespace(type="text", text=text, citations=[types.SimpleNamespace(
            type="content_block_location", document_index=0, start_block_index=i, end_block_index=i + 1)]))
    return types.SimpleNamespace(content=out)

ASSESS_SEEN, COLD_SEEN = [], []


def assess_call(prompt, schema):
    ASSESS_SEEN.append(prompt)
    n = len(re.findall(r"^\[\d+\] ", prompt, re.M))
    fixed = "cold reader flagged" in prompt
    return {"notes": [{"paragraph": i, "note": ("Exampleland is a small coastal state; its port is its main "
                                                 "export route." + (" The port authority is state-run." if fixed else "")
                                                 + " Outlook: likely (55-80%) that traffic keeps growing, "
                                                 "moderate confidence.")} for i in range(1, n + 1)]}


def cold_call(prompt, schema):
    COLD_SEEN.append(prompt)
    return {"issues": [{"paragraph": 1, "problems": ["who runs the port is never said"]}]}


CALLS = {"extract": x_call, "json": j_call, "gemini": g_call, "compose": c_call,
         "assess": assess_call, "cold": cold_call,
         "embed": lambda t: [1.0 if i == hash(t) % 768 else 0.0 for i in range(768)]}
SENT, NOTES = [], []


def fake_signal(conn, draft_id, path, caption, key=None, shadow=False, what=None, **k):
    from skills.grounded import deliver as gd
    SENT.append((path, caption)); gd._record(conn, draft_id, "signal", "sent", key); return "sent"


def maker(title, md, profile, out):
    return documents._make_pdf_basic(title, md, profile, out)

c = store.connect()

print("B1 VPN: blocked through 06:00 → aborted, one note")
from datetime import timedelta  # noqa: E402
ticks = iter([datetime(2030, 1, 7, 5, 45) + timedelta(minutes=i) for i in range(40)])
SLEEPS = []
st, info = pipeline.run(today=date(2030, 1, 7), cfg=CFG, calls=CALLS, http_get=fake_http, yf=FakeYF,
                        clock=lambda: next(ticks), sleep=SLEEPS.append, notify=lambda k, t, **x: NOTES.append(t),
                        signal=fake_signal, maker=maker, conn=c, vpn_down=lambda: True)
check("the run aborts with one note and no PDF", st == "aborted" and len(NOTES) == 1
      and "VPN down" in NOTES[0] and not SENT and not HTTP, (st, NOTES, HTTP))
check("…after waiting a minute at a time until 06:00", SLEEPS and set(SLEEPS) == {60})

print("full run")
NOTES.clear(); MODEL_CALLS.clear()
clock = lambda: datetime(2030, 1, 8, 5, 46)  # noqa: E731
st, info = pipeline.run(today=date(2030, 1, 8), cfg=CFG, calls=CALLS, http_get=fake_http, yf=FakeYF,
                        clock=clock, sleep=lambda s: None, notify=lambda k, t, **x: NOTES.append(t),
                        signal=fake_signal, maker=maker, conn=c, vpn_down=lambda: False,
                        ingest_fn=lambda *a, **k: True)
check("the brief is built and delivered", st == "sent" and len(SENT) == 1, (st, info and info.get("note")))
check("each sourced paragraph is followed by an italic context note", "*Context — Exampleland is a small coastal state"
      in info["md"], info["md"][:800])
check("the cold reader's problem is answered in a revised note", COLD_SEEN and any("cold reader flagged" in p for p in
      ASSESS_SEEN) and "The port authority is state-run." in info["md"], (len(COLD_SEEN), len(ASSESS_SEEN)))
check("the context step is told which outlets back each paragraph", ASSESS_SEEN and "(outlets: " in ASSESS_SEEN[0])
from skills.brief import context as _ctx  # noqa: E402
_k, _p = _ctx.check_note('Background here. "A quote." The deal is worth 75 million. It began in 2019. '
                         'Outlook: things will improve.', "The port handled 40 ships.")
check("note checks: quotes and unsourced figures dropped; years kept; an outlook needs ICD terms and confidence",
      _k == "Background here. It began in 2019." and any("K1" in x for x in _p) and any("K2" in x for x in _p)
      and any("K3" in x for x in _p), (_k, _p))
_k2, _p2 = _ctx.check_note("Outlook: very likely (80-95%) that the port expands, high confidence.", "")
check("…a proper ICD 203 outlook passes", _k2.startswith("Outlook: very likely") and not _p2, (_k2, _p2))
run_id = info["run_id"]
check("a football story was filtered out before fetching", "https://news.example.invalid/fb" not in HTTP)

print("B2 instruments (I7, A3)")
lines = info and json.loads(c.execute("SELECT draft_json FROM drafts WHERE draft_id=?",
                                      (info["draft"],)).fetchone()[0])["extra"]["instruments"]
check("weather, rain, drought, ENSO and futures lines all carry an as-of date and a reading row",
      lines and all(l["as_of"] and l["series"] and c.execute("SELECT 1 FROM readings WHERE series=? AND as_of=?",
                                                              (l["series"], l["as_of"])).fetchone()
                    for l in lines), lines)
check("the drought line reads the cumulative county share",
      any("58% in moderate drought" in l["text"] or "57" in l["text"] for l in lines if "Drought" in l["text"]), lines)
check("ENSO status parsed from the discussion", any("La Niña Advisory" in l["text"] for l in lines), lines)
check("futures are attributed to CME via Yahoo Finance", any("CME via Yahoo Finance" in l["text"] for l in lines))
mk = {l["label"]: l for l in lines if "label" in l}
cash_row = mk.get("Commodity A cash", {})
check("cash: the latest weekly price, dated by its report week",
      cash_row.get("latest") == "$219.06/cwt" and cash_row.get("as_of_text") == "weekly · Jan 06", cash_row)
check("cash: 7-day change vs the previous week, 30-day vs four weeks back",
      cash_row.get("d7") == "+3.06 (+1.4%)" and cash_row.get("d30") == "+9.06 (+4.3%)", cash_row)


def _wx_http(obs):
    def h(url, **k):
        if "/points/" in url:
            return 200, json.dumps(NWS_POINT).encode()
        if url.endswith("/forecast"):
            return 200, json.dumps(NWS_FC).encode()
        if "/observations" in url:
            return 200, json.dumps(obs).encode()
        return 404, b""
    return h


def _ob(ts, mm):
    return {"properties": {"timestamp": ts, "precipitationLastHour": {"value": mm}}}


from skills.brief import instruments as _ins  # noqa: E402
from datetime import date as _date  # noqa: E402
_ins.weather(c, run_id, CFG["location"], http_get=_wx_http({"features": [
    _ob("2030-02-10T14:55:00+00:00", 2.54), _ob("2030-02-10T14:35:00+00:00", 1.27),
    _ob("2030-02-10T14:15:00+00:00", 0.5), _ob("2030-02-10T13:55:00+00:00", 2.54)]}))
rain = [x["text"] for x in _ins.tables(c, _date(2030, 2, 10), CFG)["conditions"] if x["text"].startswith("Rain")]
check("rain: overlapping 20-minute reports count once per hour (2.54 + 2.54 mm = 0.20 in)",
      rain == ["Rain, last 24 hours: 0.20 in (NWS KXXX, 2030-02-10)"], rain)
_ins.weather(c, run_id, CFG["location"], http_get=_wx_http({"features": [
    _ob("2030-02-11T14:55:00+00:00", None), _ob("2030-02-11T13:55:00+00:00", None)]}))
rain = [x["text"] for x in _ins.tables(c, _date(2030, 2, 11), CFG)["conditions"] if x["text"].startswith("Rain")]
check("rain: a station reporting null is 'none reported', not yesterday's figure",
      rain == ["Rain, last 24 hours: none reported (NWS KXXX, 2030-02-11)"], rain)
rain = [x["text"] for x in _ins.tables(c, _date(2030, 2, 20), CFG)["conditions"] if x["text"].startswith("Rain")]
check("rain: a reading more than two days old is never printed as current",
      rain == ["Rain: no report from NWS KXXX since 2030-02-11"], rain)
HAY_TXT = """                      Exampleland Direct Hay Report
                      Market News                                                              Fri Jan 03, 2030
                                                                  North
                                                            Hay (Conventional)
Brome Grass - Premium (Ask/Per Bale)
                           Qty         Price Range      Wtd Avg               Freight/Use
Large Round                           130.00-140.00                   F.O.B.-Dealer
                                                                  South
                                                            Hay (Conventional)
Brome Grass - Premium (Ask/Per Bale)
                           Qty         Price Range      Wtd Avg               Freight/Use
Large Round                            80.00-95.00                             F.O.B.
Small Square                           13.00-15.00                F.O.B.-Dealer
Source:    Market News                                                                     Page 1 of 2
                      Exampleland Direct Hay Report                                     Fri Jan 03, 2030
Brome Grass - Good/Premium (Ask/Per Bale)
Large Round                               75.00                                F.O.B.
Brome Grass - Utility (Ask/Per Bale)
Large Round                            50.00-55.00                          F.O.B.
"""
_hw, _hrows = _ins.parse_ams_hay(HAY_TXT)
_spec = {"name": "brome_rounds", "region": "South", "product": "Brome Grass", "package": "Large Round",
         "unit": "bale", "label": "Hay, Brome large rounds, good–premium"}
_picked, _where = _ins.pick_ams_hay(_hrows, _spec)
check("weekly hay: the report date, and the region carries across a page break",
      str(_hw) == "2030-01-03" and [r["region"] for r in _hrows].count("South") == 4, (_hw, _hrows))
check("weekly hay: good-to-premium large rounds in the configured region, utility left out",
      _where == "South" and sorted((r["lo"], r["hi"]) for r in _picked) == [(75.0, 75.0), (80.0, 95.0)], _picked)
_alt, _w2 = _ins.pick_ams_hay(_hrows, dict(_spec, region="West", state="Example State"))
check("weekly hay: a region with no trades falls back to statewide, named by the spec's state",
      _w2 == "Example State" and len(_alt) == 3, _alt)
check("weekly hay: with no state in the spec the fallback says statewide",
      _ins.pick_ams_hay(_hrows, dict(_spec, region="West"))[1] == "statewide")
from skills.grounded import persist as _ps  # noqa: E402
_ps.reading(c, "hay_weekly.brome_rounds", "2030-01-03", value=85.0, value_text="$75–95/bale", unit="$/bale",
            source_id="USDA AMS South", source_url="https://example.invalid/hay.pdf", mirror=False)
_ps.reading(c, "hay_weekly.brome_rounds", "2029-12-06", value=80.0, value_text="$70–90/bale", unit="$/bale",
            source_id="USDA AMS South", source_url="https://example.invalid/hay.pdf", mirror=False)
_cfg_w = dict(CFG, instruments=dict(CFG.get("instruments", {}), hay_weekly=[_spec],
                                    hay=[{"state": "Nebraska", "kinds": ["other"]}]))
_mk = {m["label"]: m for m in _ins.tables(c, _date(2030, 1, 5), _cfg_w)["markets"]}
_hrow = _mk.get("Hay, Brome large rounds, good–premium (South)", {})
check("weekly hay row: the range, the 30-day change on the midpoint, dated by the report",
      _hrow.get("latest") == "$75–95/bale" and _hrow.get("d30") == "+5.00 (+6.2%)"
      and _hrow.get("as_of_text") == "Jan 03 (weekly report)", _hrow)
check("…and the monthly NASS rows step aside while the weekly report is current",
      not any(k.startswith("Hay, other") or k == "Hay, other (Nebraska)" for k in _mk), list(_mk))
fut = mk.get("Widget futures (Feb '30)", {})
check("futures: 7- and 30-day change from daily closes, the line named by its contract", fut.get("latest") == "190.00"
      and fut.get("d7") == "+7.00 (+3.8%)" and fut.get("d30") == "+30.00 (+18.8%)", fut)
hay = mk.get("Hay, grass/other (Nebraska)", {})
check("hay: monthly NASS price, month-over-month in the 30-day column, no 7-day",
      hay.get("latest") == "$125/ton" and hay.get("d30") == "+5.00 (+4.2%)" and hay.get("d7") == "—"
      and hay.get("as_of_text") == "Dec 2029 (monthly)", hay)
n_model = len(MODEL_CALLS)
c2 = store.connect(os.path.join(T, "ins.db"))
r2 = runs.start_run("brief", "daily", "2030-01-09", conn=c2)
instruments.collect(c2, r2.run_id, CFG, http_get=fake_http, yf=FakeYF)
check("instruments call no model", len(MODEL_CALLS) == n_model)
print("futures: one contract per line (6 Dec 2026: a roll showed corn +3.0% on the week; the contract fell)")
import pandas as _pd  # noqa: E402
_DAYS = _pd.date_range("2030-02-01", "2030-03-05", freq="D")


def roll_yf(month, year, series_by_sym, info_raises=False):
    class Y:
        class Ticker:
            def __init__(self, sym):
                self.sym = sym

            @property
            def info(self):
                if info_raises:
                    raise RuntimeError("quote unavailable")
                return {"shortName": f"Corn Futures,{month}-{year}", "underlyingSymbol": "ZC.CBT"}

            def history(self, period="3mo"):
                return _pd.DataFrame({"Close": series_by_sym[self.sym]}, index=_DAYS)
    return Y


_n = len(_DAYS)
_stitched = [400.0] * (_n - 2) + [450.0, 450.0]          # the '=F' series jumps at the roll
_SYMS = {"ZC=F": _stitched, "ZCH30.CBT": [450.0 - 0.1 * i for i in range(_n)], "ZCZ29.CBT": [400.0] * _n}
_CORN = {"instruments": {"futures": {"corn": {"symbol": "ZC=F", "label": "Corn futures (front month)", "unit": "¢/bu"}}}}
c5 = store.connect(os.path.join(T, "roll.db"))
instruments.futures(c5, "r_old", _CORN["instruments"]["futures"], yf=roll_yf("Dec", "2029", _SYMS))
instruments.futures(c5, "r_new", _CORN["instruments"]["futures"], yf=roll_yf("Mar", "2030", _SYMS))
_row = instruments.tables(c5, date(2030, 3, 6), _CORN)["markets"][0]
check("after a roll the line is the new contract alone: its name, its own 7-day change (not the jump)",
      _row["label"] == "Corn futures (Mar '30)" and _row["d7"] == "-0.70 (-0.2%)" and _row["latest"] == "446.80 ¢/bu",
      _row)
check("…each contract in its own series; the '=F' closes are not stored",
      {r[0] for r in c5.execute("SELECT DISTINCT series FROM readings")} ==
      {"futures.corn:ZCZ29.CBT", "futures.corn:ZCH30.CBT"})
c6 = store.connect(os.path.join(T, "noquote.db"))
instruments.futures(c6, "r_x", _CORN["instruments"]["futures"], yf=roll_yf("Mar", "2030", _SYMS, info_raises=True))
_row6 = instruments.tables(c6, date(2030, 3, 6), _CORN)["markets"][0]
check("no contract in the quote: the '=F' close is shown with no changes, label as configured",
      _row6["label"] == "Corn futures (front month)" and _row6["d7"] == "—" and _row6["d30"] == "—"
      and _row6["latest"] == "450.00 ¢/bu", _row6)
print("futures: Yahoo's underlying symbol is now the contract itself (20 Dec 2026: 'LEG27G27.CME')")
check("candidates: an underlying that is a contract is used as it stands, never doubled",
      instruments.contract_candidates({"shortName": "Live Cattle Futures,Feb-2027", "underlyingSymbol": "LEG27.CME"})
      == ["LEG27.CME"]
      and instruments.contract_candidates({"shortName": "Corn Futures,Mar-2027", "underlyingSymbol": "ZC.CBT"})
      == ["ZCH27.CBT"]
      and instruments.contract_candidates({"shortName": "Live Cattle Futures,Feb-2027",
                                           "underlyingSymbol": "LEZ26.CME"}) == ["LEG27.CME", "LEZ26.CME"],
      instruments.contract_candidates({"shortName": "Live Cattle Futures,Feb-2027", "underlyingSymbol": "LEZ26.CME"}))


def live_yf(info, series_by_sym):
    class Y:
        class Ticker:
            def __init__(self, sym):
                self.sym = sym

            @property
            def info(self):
                return info

            def history(self, period="3mo"):
                if self.sym not in series_by_sym:
                    return _pd.DataFrame({"Close": []})
                return _pd.DataFrame({"Close": series_by_sym[self.sym]}, index=_DAYS)
    return Y


_LIVE = {"instruments": {"futures": {"live": {"symbol": "LE=F", "label": "Live cattle futures", "unit": "¢/lb"}}}}
_feb = [220.0 + 0.1 * i for i in range(_n)]
c7 = store.connect(os.path.join(T, "live_new.db"))
instruments.futures(c7, "r7", _LIVE["instruments"]["futures"],
                    yf=live_yf({"shortName": "Live Cattle Futures,Feb-2027", "underlyingSymbol": "LEG27.CME"},
                               {"LE=F": _feb, "LEG27.CME": _feb}))
_row7 = instruments.tables(c7, date(2030, 3, 6), _LIVE)["markets"][0]
check("today's quote shape: the contract's own changes and its month on the line",
      _row7["label"] == "Live cattle futures (Feb '27)" and _row7["d7"] != "—", _row7)
c8 = store.connect(os.path.join(T, "live_roll.db"))
instruments.futures(c8, "r8", _LIVE["instruments"]["futures"],
                    yf=live_yf({"shortName": "Live Cattle Futures,Feb-2027", "underlyingSymbol": "LEZ26.CME"},
                               {"LE=F": [210.0] * _n, "LEG27.CME": _feb, "LEZ26.CME": [210.0] * _n}))
check("name and underlying disagree: the contract whose close matches the '=F' close wins",
      {r[0] for r in c8.execute("SELECT DISTINCT series FROM readings")} == {"futures.live:LEZ26.CME"},
      list(c8.execute("SELECT DISTINCT series FROM readings")))
c9 = store.connect(os.path.join(T, "live_none.db"))
instruments.futures(c9, "r9", _LIVE["instruments"]["futures"],
                    yf=live_yf({"shortName": "Live Cattle Futures,Feb-2027", "underlyingSymbol": "LEZ26.CME"},
                               {"LE=F": [199.0] * _n, "LEG27.CME": _feb, "LEZ26.CME": [210.0] * _n}))
check("…and neither matching: the '=F' close with no changes, never a guess",
      {r[0] for r in c9.execute("SELECT DISTINCT series FROM readings")} == {"futures.live"},
      list(c9.execute("SELECT DISTINCT series FROM readings")))
check("contract names: LEG27.CME is Feb '27; a continuous symbol has none",
      instruments.contract_month("LEG27.CME") == "Feb '27" and instruments.contract_month("LE=F") is None)

print("B5 gaps")
gaps = dict((r[0], r[1]) for r in c.execute("SELECT section_id, kind FROM gaps WHERE run_id=?", (run_id,)))
check("an interest whose only source failed is collection_failed", gaps.get("us_substance") == "collection_failed",
      gaps)
check("an interest with healthy sources but nothing selected is quiet", gaps.get("ai_gen") == "quiet", gaps)
pdf_text = subprocess.run(["pdftotext", info["pdf"], "-"], capture_output=True).stdout.decode()
flat = " ".join(pdf_text.split())
check("the collection failure prints in the footer", "United States not collected" in flat, flat[-400:])
check("the quiet interest is absent from the PDF", "AI" not in re.findall(r"\bAI\b", flat) or "## AI" not in info["md"])
day = open(os.path.join(os.environ["CHIP_BRIEF_DATA_DIR"], "days", "2030-01-08.md")).read()
check("…but present in the day file", "AI: quiet" in day, day[-300:])

print("B6 render")
from pypdf import PdfReader  # noqa: E402
check("a full Letter page (612pt wide)", round(float(PdfReader(info["pdf"]).pages[0].mediabox.width)) == 612)
check("weather and markets are tables", "| Day | High | Low | Sky |" in info["md"] and "| Latest | 7-day | 30-day |"
      in info["md"])
check("no source list at the end", "**Sources**" not in info["md"] and "\n1. " not in info["md"])
secs = json.loads(c.execute("SELECT draft_json FROM drafts WHERE draft_id=?", (info["draft"],)).fetchone()[0])["sections"]
paras = [p for s_ in secs for p in s_["paragraphs"]]
check("stories are paragraphs, each with one tag by code", paras and all(p["tag"].startswith("[") for p in paras)
      and any(p["text"].count(". ") >= 1 for p in paras), paras[:2])
tags_in_md = sum(info["md"].count(p["tag"]) for p in paras)
sents = c.execute("SELECT text, tag FROM draft_sentences WHERE draft_id=?", (info["draft"],)).fetchall()
check("tags aren't repeated sentence by sentence", sum(1 for s_ in sents if s_["tag"]) == len(paras) < len(sents),
      (len(paras), len(sents)))
heads = re.sub(r"^Morning brief [^:]+: ", "", info["note"]).split(";")[0].split(" · ")
check("every Signal-note headline appears in the PDF", heads and all(" ".join(h.split()) in flat for h in heads),
      (heads, flat[:300]))
check("the note is at most 600 characters", len(info["note"]) <= 600)

print("B3 grouping")
cg = store.connect(os.path.join(T, "grp.db"))
rg = runs.start_run("brief", "daily", "2030-01-10", conn=cg)
d = cg.execute("INSERT INTO documents (product, canonical_url, source_id, agency, first_seen_at, status) VALUES "
               "('brief','u','s','A',?, 'extracted')", (store.now(),)).lastrowid


def mk(text, ed, ents, vec):
    import numpy as np
    cid = cg.execute("INSERT INTO claims (doc_id, run_id, text, cited_text, char_start, char_end, event_date, status, "
                     "created_at) VALUES (?,?,?,?,0,1,?,'verified',?)", (d, rg.run_id, text, text, ed, store.now())).lastrowid
    for name, kind, active in ents:
        eid = entities.resolve(cg, name, kind)
        if active:
            cg.execute("UPDATE entities SET status='active' WHERE entity_id=?", (eid,))
        cg.execute("INSERT OR IGNORE INTO claim_entities VALUES (?,?)", (cid, eid))
    v = np.asarray(vec, dtype="float32"); v = v / np.linalg.norm(v)
    cg.execute("INSERT INTO claim_embeddings VALUES (?,?,?)", (cid, v.astype("float16").tobytes(), store.now()))
    cg.commit()
    return cid

A = mk("a", "2030-01-09", [("Chile", "place", True), ("Peru", "place", True)], [1, 0, 0])
B = mk("b", "2030-01-09", [("Chile", "place", True), ("Peru", "place", True)], [1, 0, 0])
check("claims sharing only country entities never group", select.group(cg, [A, B])[A] != select.group(cg, [A, B])[B])
Cc = mk("c", "2030-01-09", [("Nvidia", "company", True)], [1, 0, 0])
D = mk("d", "2030-01-09", [("Nvidia", "company", True)], [0.7, 0.714, 0])
check("a shared company, same date, cosine 0.7: not grouped", len(set(select.group(cg, [Cc, D]).values())) == 2)
E = mk("e", "2030-01-09", [("Nvidia", "company", True)], [0.95, 0.31, 0])
check("…cosine 0.95: grouped", len(set(select.group(cg, [Cc, E]).values())) == 1)
F = mk("f", None, [("Nvidia", "company", True)], [1, 0, 0])
check("an unknown event date never groups", len(set(select.group(cg, [Cc, F]).values())) == 2)
G = mk("g", "2030-01-09", [("Smallco", "company", False)], [1, 0, 0])
H = mk("h", "2030-01-09", [("Smallco", "company", False)], [1, 0, 0])
check("a shared PROPOSED (not active) entity doesn't group", len(set(select.group(cg, [G, H]).values())) == 2)

print("B4 novelty and recurrence (A6)")
rprev = runs.start_run("brief", "daily", "2030-01-08", conn=cg)
P = mk("p", "2030-01-08", [], [1, 0, 0])
cg.execute("INSERT INTO brief_claim_scores (claim_id, run_id, eligible, selected) VALUES (?,?,1,1)", (P, rprev.run_id))
cg.commit()
R = mk("r", "2030-01-10", [], [0.92, 0.392, 0])
S = mk("s", "2030-01-10", [], [0.8, 0.6, 0])
cg.execute("UPDATE runs SET status='shadow' WHERE run_id=?", (rprev.run_id,)); cg.commit()
check("a shadow run's pick is no repeat: the reader never got it (3 Dec 2026)",
      select.novelty(cg, R, "2030-01-10") == 1.0)
cg.execute("UPDATE runs SET status='delivered' WHERE run_id=?", (rprev.run_id,)); cg.commit()
check("a repeat at cosine 0.92 scores ×0.3", select.novelty(cg, R, "2030-01-10") == 0.3)
check("an escalation at cosine 0.8 scores ×1.0", select.novelty(cg, S, "2030-01-10") == 1.0)
cfg_r = dict(CFG, recurrence={"window_days": 7, "threshold": 3, "max_lines": 3})
for i in range(4):
    x = mk(f"lith{i}", "2030-01-10", [("Chile", "place", True), ("Lithium", "other", True),
                                       ("Peru", "place", True), ("Newco", "company", False)], [0, 1, 0])
    cg.execute("INSERT INTO brief_claim_scores (claim_id, run_id, interest, eligible, selected) VALUES (?,?,?,1,0)",
               (x, rg.run_id, "world"))
cg.commit()
rec = select.recurrence(cg, "2030-01-10", cfg_r)
texts = [r["text"] for r in rec]
check("recurrence counts eligible claims that were never selected", any("Lithium: 4 items" in t or
                                                                       "Chile + Lithium: 4 items" in t for t in texts),
      texts)
check("country–country pairs never count", not any("Chile + Peru" in t or "Peru + Chile" in t for t in texts), texts)
check("A6: a proposed entity is never counted", not any("Newco" in t for t in texts), texts)
check("at most 3 lines", len(rec) <= 3, rec)
check("each line cites its claims", all(len(r["claim_ids"]) >= 3 for r in rec))

print("near-duplicates and reuse")
from skills.brief import pipeline as _pl  # noqa: E402
cd = store.connect(os.path.join(T, "dup.db"))
rd = runs.start_run("brief", "daily", "2030-01-12", conn=cd)
dd = cd.execute("INSERT INTO documents (product, canonical_url, source_id, agency, first_seen_at, status) VALUES "
                "('brief','u1','s','A',?, 'extracted')", (store.now(),)).lastrowid
dd2 = cd.execute("INSERT INTO documents (product, canonical_url, source_id, agency, first_seen_at, status) VALUES "
                 "('brief','u2','s','B',?, 'extracted')", (store.now(),)).lastrowid


def mk2(doc, text, vec, run_id):
    import numpy as np
    cid = cd.execute("INSERT INTO claims (doc_id, run_id, text, cited_text, char_start, char_end, status, created_at) "
                     "VALUES (?,?,?,?,0,1,'verified',?)", (doc, run_id, text, text, store.now())).lastrowid
    cd.execute("INSERT INTO claim_tags VALUES (?, 'world')", (cid,))
    v = np.asarray(vec, dtype="float32"); v /= np.linalg.norm(v)
    cd.execute("INSERT INTO claim_embeddings VALUES (?,?,?)", (cid, v.astype("float16").tobytes(), store.now()))
    cd.commit()
    return cid
X1 = mk2(dd, "Leader said data centres must stay home.", [1, 0, 0], rd.run_id)
X2 = mk2(dd2, "Leader said firms may not build data centres abroad.", [0.97, 0.243, 0], rd.run_id)
X3 = mk2(dd2, "A flood hit the delta.", [0, 0, 1], rd.run_id)
yes = (True, "r"); no = (False, "r")
feats = {x: {"personal_consequence": yes, "scope_beyond_origin": no, "predicted_ripple": no,
             "electoral_meta": no} for x in (X1, X2, X3)}
ch = select.select(cd, rd, [X1, X2, X3], feats, CFG)
picked = [cid for v in ch.values() for cid in v]
check("two near-identical stories from different outlets: only one makes the brief",
      len(picked) == 2 and X3 in picked and (X1 in picked) != (X2 in picked), picked)
print("balance: no interest takes every slot")
cb = dict(CFG, max_selected_claims=4, max_per_interest=2)
ids_ag, ids_w = [], []
for i in range(4):
    a_ = mk2(dd, f"Ag item {i} about grazing rules.", [1.0 if k == i else 0.0 for k in range(10)], rd.run_id)
    cd.execute("DELETE FROM claim_tags WHERE claim_id=?", (a_,)); cd.execute("INSERT INTO claim_tags VALUES (?, 'ag_policy')", (a_,))
    ids_ag.append(a_)
    w_ = mk2(dd2, f"World item {i} about a summit.", [1.0 if k == i + 5 else 0.0 for k in range(10)], rd.run_id)
    ids_w.append(w_)
cd.commit()
fb = {x: {"personal_consequence": yes, "scope_beyond_origin": no, "predicted_ripple": no, "electoral_meta": no}
      for x in ids_ag + ids_w}
chb = select.select(cd, runs.start_run("brief", "daily", "2030-01-13", conn=cd), ids_ag + ids_w, fb, cb)
check("with a cap of 2, the low-priority interest still gets its share",
      len(chb.get("ag_policy", [])) == 2 and len(chb.get("world", [])) == 2, chb)
Z1 = mk2(dd, "He said the delta would flood again.", [0, 0.3, 0.95], rd.run_id)
Z2 = mk2(dd2, "The river authority said a flood hit the upper basin.", [0.3, 0.95, 0], rd.run_id)
fz = {x: {"personal_consequence": yes, "scope_beyond_origin": no, "predicted_ripple": no, "electoral_meta": no}
      for x in (Z1, Z2)}
chz = select.select(cd, runs.start_run("brief", "daily", "2030-01-14", conn=cd), [Z1, Z2], fz, CFG)
pz = [cid for v in chz.values() for cid in v]
check("a claim that can't stand alone ('He said…') is never selected; one that names its subject is",
      Z1 not in pz and Z2 in pz, pz)
print("layout: news (6 Dec 2026): one pass by score, every interest weighs the same")
N_AG, N_W = [], []
for i in range(4):
    a_ = mk2(dd, f"News ag item {i} on grazing permits.", [1.0 if k == i else 0.0 for k in range(16)], rd.run_id)
    cd.execute("DELETE FROM claim_tags WHERE claim_id=?", (a_,)); cd.execute("INSERT INTO claim_tags VALUES (?, 'ag_policy')", (a_,))
    N_AG.append(a_)
    N_W.append(mk2(dd2, f"News world item {i} on a summit.", [1.0 if k == i + 8 else 0.0 for k in range(16)], rd.run_id))
cd.commit()
one = {"personal_consequence": yes, "scope_beyond_origin": no, "predicted_ripple": no, "electoral_meta": no}
two = dict(one, predicted_ripple=yes)
fn = {**{x: one for x in N_AG}, **{x: two for x in N_W}}          # the world stories matter more today
cn = dict(CFG, max_selected_claims=4, max_per_interest=2, layout="news")
rn = runs.start_run("brief", "daily", "2030-01-15", conn=cd)
chn = select.select(cd, rn, N_AG + N_W, fn, cn)
check("no quota: the stories that matter most fill the brief, whatever the interest",
      sorted(chn.get("world", [])) == sorted(N_W) and not chn.get("ag_policy"), chn)
chs = select.select(cd, runs.start_run("brief", "daily", "2030-01-16", conn=cd), N_AG + N_W, fn,
                    dict(cn, layout="sections"))
check("…while layout: sections keeps the cap", len(chs.get("ag_policy", [])) == 2 and len(chs.get("world", [])) == 2,
      chs)
eq = {x: one for x in N_AG + N_W}
rq = runs.start_run("brief", "daily", "2030-01-17", conn=cd)
select.select(cd, rq, [N_AG[0], N_W[0]], eq, cn)
sq = dict(cd.execute("SELECT claim_id, score FROM brief_claim_scores WHERE run_id=? AND claim_id IN (?,?)",
                     (rq.run_id, N_AG[0], N_W[0])).fetchall())
check("equal weights: the same features score the same in any interest (priority no longer counts)",
      len(sq) == 2 and abs(sq[N_AG[0]] - sq[N_W[0]]) < 1e-9, sq)
check("every sentence ends with its own stop before the tag",
      _pl._ended("analysts said") == "analysts said." and _pl._ended("by HSBC . Firms rose") == "by HSBC. Firms rose." and _pl._ended('he "won."') == 'he "won."')
from skills.grounded import countries as _ct  # noqa: E402
check("regions count like countries (never a recurrence finding)",
      _ct.is_country("Latin America") and _ct.is_country("Middle East") and not _ct.is_country("Nvidia"))
from skills.grounded import render as _rn  # noqa: E402
for i, ag in enumerate(("Wire A", "Wire B", "Wire C", "Wire D", "Wire E")):
    di = cd.execute("INSERT INTO documents (product, canonical_url, source_id, agency, first_seen_at, status) VALUES "
                    "('brief', ?, 's', ?, ?, 'extracted')", (f"tagcap{i}", ag, store.now())).lastrowid
    mk2(di, f"Tag cap claim {i} text here.", [0.2, 0.2, 0.2], rd.run_id)
tc = [r[0] for r in cd.execute("SELECT claim_id FROM claims WHERE text LIKE 'Tag cap claim%'")]
check("a tag names at most three outlets", _rn.agency_tag(cd, tc) == "[Wire A, Wire B, Wire C +2]",
      _rn.agency_tag(cd, tc))
old = runs.start_run("brief", "daily", "2030-01-11", conn=cd)
Y = mk2(dd, "An earlier run verified this.", [0, 1, 0], old.run_id)
reuse = _pl.recent_unused(cd, rd.run_id, datetime.now())
check("claims verified by an earlier run today are reused", Y in reuse, reuse)
cd.execute("INSERT INTO brief_claim_scores (claim_id, run_id, selected) VALUES (?,?,1)", (Y, old.run_id))
cd.execute("UPDATE runs SET status='delivered' WHERE run_id=?", (old.run_id,)); cd.commit()
check("…but not once a delivered brief has used them", Y not in _pl.recent_unused(cd, rd.run_id, datetime.now()))

print("context: each story brings background from its own article")
ctxd = cd.execute("INSERT INTO documents (product, canonical_url, source_id, agency, first_seen_at, status) VALUES "
                  "('brief','ctx1','s','A',?, 'extracted')", (store.now(),)).lastrowid
ctxd2 = cd.execute("INSERT INTO documents (product, canonical_url, source_id, agency, first_seen_at, status) VALUES "
                   "('brief','ctx2','s','B',?, 'extracted')", (store.now(),)).lastrowid
K = [mk2(ctxd, f"Context doc fact {i} about the river authority.", [0.1 * (i + 1), 0.2, 0.3], rd.run_id)
     for i in range(6)]
cd.execute("UPDATE claims SET status='rejected' WHERE claim_id=?", (K[3],))
usedrun = runs.start_run("brief", "daily", "2030-01-09", conn=cd)
cd.execute("INSERT INTO brief_claim_scores (claim_id, run_id, selected) VALUES (?,?,1)", (K[4],
                                                                                      usedrun.run_id))
cd.execute("UPDATE runs SET status='delivered' WHERE run_id=?", (usedrun.run_id,))
O1 = mk2(ctxd2, "The port authority opened a new berth.", [0.0, 0.3, -0.2], rd.run_id)   # unrelated story
cd.commit()
ids, outline = _pl.with_context(cd, [K[1], K[0], O1], per_story=3)
check("a story's news comes first, then up to N verified, unused claims from the same article",
      ids == [K[1], K[0], K[2], K[5], O1], ids)
check("the outline tells the composer which blocks are news and which background",
      outline == "Story 1: news 0-1; background 2-3\nStory 2: news 4", outline)

evd1 = cd.execute("INSERT INTO documents (product, canonical_url, source_id, agency, first_seen_at, status) VALUES "
                  "('brief','ev1','s','Wire A',?, 'extracted')", (store.now(),)).lastrowid
evd2 = cd.execute("INSERT INTO documents (product, canonical_url, source_id, agency, first_seen_at, status) VALUES "
                  "('brief','ev2','s','Wire B',?, 'extracted')", (store.now(),)).lastrowid
E1 = mk2(evd1, "The tribunal rejected the request on Saturday.", [0.2, 0.9, 0.1, 0.0], rd.run_id)
E1b = mk2(evd1, "The hearing was held in a port city.", [0.0, 0.0, 0.0, 1.0], rd.run_id)
E2 = mk2(evd2, "A UN-backed court turned down the bid on Saturday.", [0.21, 0.88, 0.12, 0.0], rd.run_id)
E2b = mk2(evd2, "The project is offshore.", [0.0, 0.0, 1.0, 0.0], rd.run_id)
from skills.grounded import entities as _ent0  # noqa: E402
_eid0 = _ent0.resolve(cd, "Example Tribunal", "org")
cd.execute("UPDATE entities SET status='active', is_country=0 WHERE entity_id=?", (_eid0,))
for _c in (E1, E2):
    cd.execute("INSERT OR IGNORE INTO claim_entities VALUES (?,?)", (_c, _eid0))
cd.commit()
ids, outline = _pl.with_context(cd, [E1, E2], per_story=1)
check("two outlets on one event are one story, background drawn from both",
      outline == "Story 1: news 0-1; background 2-3 (2 outlets on one event: write it once, combining them)"
      and ids[:2] == [E1, E2] and set(ids[2:]) == {E1b, E2b}, (ids, outline))

from skills.grounded import entities as _ent  # noqa: E402
nd = [cd.execute("INSERT INTO documents (product, canonical_url, source_id, agency, first_seen_at, status) VALUES "
                 "('brief', ?, 's', ?, ?, 'extracted')", (f"named{i}", f"Outlet {i}", store.now())).lastrowid
      for i in range(4)]
N1 = mk2(nd[0], "The tribunal ruled against the bid.", [1, 0, 0, 0, 0, 0], rd.run_id)
N2 = mk2(nd[1], "Judges in Hamburg declined the request.", [0.75, 0.6614, 0, 0, 0, 0], rd.run_id)
N3 = mk2(nd[2], "Fishing quotas were cut.", [0, 0, 0, 0, 1, 0], rd.run_id)
N4 = mk2(nd[3], "A different court ruled on tariffs.", [0.75, 0, 0.6614, 0, 0, 0], rd.run_id)
for _nm in ("Sea Lion project", "Hamburg tribunal"):
    _eid = _ent.resolve(cd, _nm, "project")
    cd.execute("UPDATE entities SET status='active', is_country=0 WHERE entity_id=?", (_eid,))
    for _c in (N1, N2):
        cd.execute("INSERT OR IGNORE INTO claim_entities VALUES (?,?)", (_c, _eid))
cd.commit()
ids, outline = _pl.with_context(cd, [N1, N2, N3, N4], per_story=0)
check("worded differently (0.75) but sharing two names: one story; 0.75 with none: separate",
      outline.splitlines()[0].endswith("(2 outlets on one event: write it once, combining them)")
      and len(outline.splitlines()) == 3 and ids[:2] == [N1, N2], outline)

S1 = mk2(nd[0], "A minister praised a foreign election result.", [0, 0, 0, 0, 0, 0.5, 0.86], rd.run_id)
S2 = mk2(nd[1], "A national exam starts on Monday.", [0, 0, 0, 0, 0, 0.55, 0.83], rd.run_id)
_, so = _pl.with_context(cd, [S1, S2], per_story=0)
check("near-identical vectors with no name in common are still two stories (Spanish-language false match, 29 Nov)",
      len(so.splitlines()) == 2 and "outlets" not in so, so)

print("brief tools (6.4)")
open(os.environ["CHIP_CALL_LOG"], "w").write(
    f"2030-01-08T05:50:00 id={run_id}:compose_world [brief] stage=model round=1 model=claude-opus-5 thinking=on "
    f"tokens_in=1000 tokens_out=200 stop_reason=end_turn tools=[]\n")
st_txt = brief_tools.status({"n": 3}, conn=c, log_path=os.environ["CHIP_CALL_LOG"])
check("brief_status reports status, delivery, gaps, stages and cost",
      "signal sent" in st_txt and "collection_failed" in st_txt and "stages:" in st_txt and "$" in st_txt, st_txt[:400])
hist_txt = brief_tools.history({"series": "futures.widget", "start": "2030-01-01", "end": "2030-01-31"}, conn=c)
check("brief_history returns a reading series", "190.0" in hist_txt, hist_txt)
_dd = tempfile.mkdtemp(prefix="brief_days_")
open(os.path.join(_dd, "2030-01-08.md"), "w").write(
    "## World\nA flood hit the valley. [Example Wire]\n*Context — Relief is likely.*\n\n"
    "## Selected claims\n- [1] SECRETCLAIMLIST\n\n## Editor (editor)\n- Thread EDITORLINE\n\n## Gaps\n- none\n")
rd = brief_tools.read({"date": "2030-01-08"}, days_dir=_dd)
check("brief_read gives the brief as delivered, Context notes included, not the claim list",
      "A flood hit the valley" in rd and "Context —" in rd and "SECRETCLAIMLIST" not in rd and "EDITORLINE" not in rd, rd)
rd2 = brief_tools.read({"date": "2030-01-08", "detail": True}, days_dir=_dd)
check("…detail adds the editor and the gaps", "EDITORLINE" in rd2 and "## Gaps" in rd2 and "SECRETCLAIMLIST" not in rd2, rd2)
check("…and a missing day lists the latest ones", "2030-01-08" in brief_tools.read({"date": "2030-01-01"}, days_dir=_dd))

print("brief v3: the editor groups, each story is written alone, one note per thread")
from skills.brief import editor as _ed  # noqa: E402
U = [{"interest": "world", "outlets": "A", "titles": f"T{i}", "lead_texts": ["x"], "score": s, "docs": [i]}
     for i, s in enumerate([0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2])]
th, dr = _ed.normalize({"threads": [{"title": "Big", "section": "nowhere", "stories": [1, 2, 2, 99, 3, 4, 5, 6],
                                     "link": "one probe"}],
                        "dropped": [{"story": 7, "reason": "listing"}, {"story": 8, "reason": "listing"},
                                    {"story": 1, "reason": "dup"}]}, U, {"world": "World", "ag_policy": "Ag"})
placed = sorted(i for t in th for i in t["stories"]) + [d["story"] for d in dr]
check("editor answer checked: every story once, at most 4 a thread, an unknown section falls back, drops capped",
      sorted(placed) == list(range(8)) and th[0]["stories"] == [0, 1, 2, 3] and th[0]["section"] == "world"
      and len(dr) == 2 and th[0]["link"] == "one probe", (th, dr))
fth, fdr, frec = _ed.plan(U, {"world": "World"}, "today", call=lambda p, s: 1 / 0)
check("…and a failed editor call: one thread per story, best first, nothing dropped",
      frec["mode"] == "fallback" and [t["stories"] for t in fth] == [[i] for i in range(8)] and not fdr, frec)
th, _ = _ed.normalize({"threads": [{"title": "Hearing", "section": "world", "stories": [1, 2, 3, 4], "link": "",
                                     "same_event": [[1, 3, 3, 9], [2], [4, 5]]}], "dropped": []}, U, {"world": "World"})
check("same_event checked: only the thread's stories, at least two, none twice (3 Dec 2026)",
      th[0]["same_event"] == [[0, 2]], th[0])
SU = [dict(u, leads=[10 * i, 10 * i + 1], ctx=[10 * i + 2 + k for k in range(4)], outlets=f"Outlet{i}")
      for i, u in enumerate(U[:4])]
_real_cos = pipeline._max_cos
_COS = {(0, 1): 0.77, (2, 3): 0.62}
pipeline._max_cos = lambda conn, a, b: _COS.get((a[0] // 10, b[0] // 10), 0.0)
try:
    mu, mth, mrec = pipeline.merge_same_event(None, SU, [
        {"title": "Hearing", "section": "world", "stories": [0, 1], "link": "one hearing", "same_event": [[0, 1]]},
        {"title": "Saga", "section": "world", "stories": [2, 3], "link": "linked", "same_event": [[2, 3]]}], per_story=4)
finally:
    pipeline._max_cos = _real_cos
check("same event, alike leads: one story, both outlets, leads of both, background capped",
      len(mu) == 3 and mth[0]["stories"] == [0] and mu[0]["leads"] == [0, 1, 10, 11]
      and mu[0]["outlets"] == "Outlet0, Outlet1" and len(mu[0]["ctx"]) == 6 and mu[0]["docs"] == [0, 1], (mu[:1], mth))
check("…but leads below MERGE_COS_MIN stay two stories, and the record says why",
      mth[1]["stories"] == [1, 2] and [m["merged"] for m in mrec] == [True, False] and mrec[1]["cos"] == 0.62, mrec)
check("…and the merged story is told it is one event from several outlets",
      "2 outlets on one event" in pipeline._story_outline(mu[0]), pipeline._story_outline(mu[0]))
_W = pipeline._story_words([dict(u, interest="world") for u in U[:3]] + [dict(U[3], interest="ag_policy", docs=[3, 4])],
                           dict(CFG, interests=[dict(i, words=300) if i["id"] == "world" else i for i in CFG["interests"]]))
check("story budgets: a section's words shared across its stories (and the minimum)",
      _W[0] + _W[1] + _W[2] == 300 and _W[3] == pipeline.MIN_STORY_WORDS, _W)
_WN = pipeline._story_words([dict(u, interest="world") for u in U[:3]] + [dict(U[3], interest="ag_policy", docs=[3, 4])],
                            dict(CFG, layout="news", news=dict(CFG["news"], words=1000)))
check("layout: news — news.words shared by every story, across interests (multi-outlet x1.5)",
      abs(sum(_WN.values()) - 1000) <= 2 and _WN[3] == 333 and _WN[0] == 222, _WN)
th, _ = _ed.normalize({"threads": [{"title": "A", "section": "world", "stories": [2, 1], "link": ""}], "dropped": []},
                      [dict(u, interest="ag_policy" if i % 2 else "world") for i, u in enumerate(U)],
                      {"news": "Morning news"}, single="news")
check("…the editor's every thread lands in the one section, its order kept, leftovers too",
      {t["section"] for t in th} == {"news"} and th[0]["stories"] == [1, 0] and len(th) == 7, th[:2])
fth, _, frec = _ed.plan(U, {"news": "Morning news"}, "today", call=lambda p, s: 1 / 0, single="news")
check("…and a failed editor call still gives one section", frec["mode"] == "fallback"
      and {t["section"] for t in fth} == {"news"}, fth[:2])
_PSEEN = []
_ed.plan(U, {"news": "Morning news"}, "today", call=lambda p, s: _PSEEN.append(p) or {"threads": [], "dropped": []},
         single="news")
check("…and its prompt asks for order by importance, not placement",
      'goes in the one section, "news"' in _PSEEN[0] and "Sections:" not in _PSEEN[0], _PSEEN[0][-900:])

ED_SEEN, COMPOSE_SEEN = [], []


def ed_call(prompt, schema):
    ED_SEEN.append(prompt)
    n = len(re.findall(r"^\d+\. \[", prompt, re.M))
    return {"threads": [{"title": "Flood and relief", "section": "world", "stories": [1, 2] if n > 1 else [1],
                         "link": "LINKLINE the relief effort answers the flood"}], "dropped": []}


def comp_call(msgs, model):
    COMPOSE_SEEN.append(json.dumps(msgs, default=str))
    return c_call(msgs, model)


ASSESS_SEEN.clear()
SENT.clear()
cfg3 = dict(CFG, editor=True)
c3 = store.connect(os.path.join(T, "g3.db"))       # a fresh store: the same day's stories, not yet used
st3, info3 = pipeline.run(today=date(2030, 1, 8), cfg=cfg3, calls=dict(CALLS, editor=ed_call, compose=comp_call),
                          http_get=fake_http, yf=FakeYF, clock=lambda: datetime(2030, 1, 8, 5, 46),
                          sleep=lambda s: None, notify=lambda k, t, **x: NOTES.append(t), signal=fake_signal,
                          maker=maker, conn=c3, vpn_down=lambda: False, ingest_fn=lambda *a, **k: True)
c = c3
d3 = json.loads(c.execute("SELECT draft_json FROM drafts WHERE draft_id=?", (info3["draft"],)).fetchone()[0])
secs3 = d3["sections"]
paras3 = [p for sec in secs3 for p in sec["paragraphs"]]
th3 = [t for sec in secs3 for t in sec["threads"]]
check("the editor saw every story with its section; the brief was built", st3 == "sent" and ED_SEEN
      and "[world]" in ED_SEEN[0], (st3, ED_SEEN[:1]))
check("one story, one paragraph — even where the model broke it in two", len(paras3) == len(COMPOSE_SEEN)
      and all(p.get("story") is not None for p in paras3), (len(paras3), len(COMPOSE_SEEN)))
grouped = [t for t in th3 if len(t["paragraphs"]) > 1]
check("the editor's thread holds its stories as consecutive paragraphs; the note follows the last only",
      grouped and all(sec["paragraphs"][grouped[0]["paragraphs"][-1]].get("context") for sec in secs3
                      if grouped[0] in sec["threads"])
      and not any(sec["paragraphs"][k].get("context") for sec in secs3 if grouped[0] in sec["threads"]
                  for k in grouped[0]["paragraphs"][:-1]), th3)
check("one note per thread", info3["md"].count("*Context —") == len(th3), (info3["md"].count("*Context —"), len(th3)))
check("the editor's link line reaches the note writer, never the composer",
      any("LINKLINE" in x for x in ASSESS_SEEN) and not any("LINKLINE" in x for x in COMPOSE_SEEN))
check("the note writer is told today's date and how old its own knowledge is",
      ASSESS_SEEN and "08 January 2030" in ASSESS_SEEN[0] and "mid-2026" in ASSESS_SEEN[0], ASSESS_SEEN[:1])
import gzip  # noqa: E402
raws = [p["raw"] for p in paras3]
rec3 = json.load(gzip.open(os.path.join(store.files_dir(), "compose", raws[0]), "rt")) if raws and raws[0] else {}
check("each story's composer replies are kept for replay", rec3.get("attempts") and rec3.get("claim_ids")
      and rec3["attempts"][0][0]["citations"], rec3)
from skills.grounded import compose as _comp  # noqa: E402
check("…and parse the same from the kept copy", _comp.parse(_comp.from_raw(rec3["attempts"][0]), [
    dict(c.execute("SELECT claim_id, text, cited_text FROM claims WHERE claim_id=?", (x,)).fetchone())
    for x in rec3["claim_ids"]])[0]["text"].split()[:3] == paras3[0]["text"].split()[:3], rec3.get("attempts"))

print("layout: news, end to end")
ED_SEEN.clear(); COMPOSE_SEEN.clear(); SENT.clear()
cfg4 = dict(CFG, editor=True, layout="news")
c4 = store.connect(os.path.join(T, "g4.db"))
st4, info4 = pipeline.run(today=date(2030, 1, 8), cfg=cfg4, calls=dict(CALLS, editor=ed_call, compose=comp_call),
                          http_get=fake_http, yf=FakeYF, clock=lambda: datetime(2030, 1, 8, 5, 46),
                          sleep=lambda s: None, notify=lambda k, t, **x: NOTES.append(t), signal=fake_signal,
                          maker=maker, conn=c4, vpn_down=lambda: False, ingest_fn=lambda *a, **k: True)
d4 = json.loads(c4.execute("SELECT draft_json FROM drafts WHERE draft_id=?", (info4["draft"],)).fetchone()[0])
secs4 = d4["sections"]
paras4 = [p for sec in secs4 for p in sec["paragraphs"]]
recs4 = [json.load(gzip.open(os.path.join(store.files_dir(), "compose", p["raw"]), "rt")) for p in paras4 if p["raw"]]
check("one section, Morning news, holding every story", st4 == "sent" and [s_["id"] for s_ in secs4] == ["news"]
      and secs4[0]["title"] == "Morning news" and info4["md"].count("## Morning news") == 1
      and len(paras4) == len(COMPOSE_SEEN) >= 2, ([s_["id"] for s_ in secs4], len(paras4), len(COMPOSE_SEEN)))
check("…stories from more than one interest, each composed under its own interest's label",
      len({r_["section_id"].split(":")[0] for r_ in recs4}) >= 2
      and all(r_["label"] != "Morning news" for r_ in recs4), [(r_["section_id"], r_["label"]) for r_ in recs4])
check("…in the editor's order: its first thread leads", paras4[0]["thread"] == 0
      and secs4[0]["threads"][0]["title"] == "Flood and relief", secs4[0]["threads"][:1])
heads4 = re.sub(r"^Morning brief [^:]+: ", "", info4["note"]).split(";")[0].split(" · ")
check("the Signal note carries the first stories' headlines, not one",
      len(heads4) == min(4, len(paras4)) and heads4[0] == paras4[0]["first"], (heads4, [p["first"] for p in paras4]))

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
