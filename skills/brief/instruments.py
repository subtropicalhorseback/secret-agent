"""
skills/brief/instruments.py — numbers from APIs to the page by code (I7)
=======================================================================
Weather (NWS), drought (USDM county statistics, cumulative per K4), ENSO
(CPC discussion), USDA mandatory-price-reporting cash reports (the public
LMPR datamart, no key; the main market lines) and futures (yfinance, tagged
as CME data via Yahoo Finance; the second lines). Which reports and contracts, and their labels, are
config (config/brief.yaml), not code. Every value is a
`readings` row; every rendered line is built only from readings rows and
carries its as-of date and source (amendment A3). No model sees any of it.
"""
import html
import json
import re
from datetime import date, datetime

from skills.grounded import persist

NWS = "https://api.weather.gov"
NWS_H = {"User-Agent": "Chip/1.0 (personal morning brief)", "Accept": "application/geo+json"}
USDM = "https://usdmdataservices.unl.edu/api/CountyStatistics/GetDroughtSeverityStatisticsByAreaPercent"
CPC = "https://www.cpc.ncep.noaa.gov/products/analysis_monitoring/enso_advisory/ensodisc.shtml"
LMPR = "https://mpr.datamart.ams.usda.gov/services/v1.1/reports/"


def _doh(host):
    """Resolve through DNS-over-HTTPS (the tailnet resolver fails for some
    USDA hosts — checked 24 Nov 2026)."""
    import requests
    r = requests.get("https://cloudflare-dns.com/dns-query", params={"name": host, "type": "A"},
                     headers={"accept": "application/dns-json"}, timeout=15)
    ips = [a["data"] for a in r.json().get("Answer", []) if a.get("type") == 1]
    return ips[-1] if ips else None


def _get(http_get, url, **kw):
    if http_get:
        return http_get(url, **kw)
    import requests
    try:
        r = requests.get(url, timeout=25, headers=kw.get("headers"), params=kw.get("params"), auth=kw.get("auth"))
        return r.status_code, r.content
    except requests.exceptions.ConnectionError as e:
        if "resolve" not in str(e).lower() and "name or service" not in str(e).lower():
            raise
    import subprocess
    from urllib.parse import urlsplit, urlencode
    host = urlsplit(url).hostname
    ip = _doh(host)
    if not ip:
        raise RuntimeError(f"cannot resolve {host}")
    full = url + (("&" if "?" in url else "?") + urlencode(kw["params"]) if kw.get("params") else "")
    out = subprocess.run(["curl", "-s", "-L", "-m", "60", "-A", "Mozilla/5.0 Chip/1.0", "--resolve",
                          f"{host}:443:{ip}", "-w", "\n%{http_code}", full], capture_output=True, timeout=90)
    body, _, code = out.stdout.rpartition(b"\n")
    return int(code or 0), body


def weather(conn, run_id, loc, http_get=None):
    st, c = _get(http_get, f"{NWS}/points/{loc['lat']},{loc['lon']}", headers=NWS_H)
    if st != 200:
        raise RuntimeError(f"NWS points {st}")
    p = json.loads(c)["properties"]
    st, c = _get(http_get, p["forecast"], headers=NWS_H)
    if st != 200:
        raise RuntimeError(f"NWS forecast {st}")
    periods = json.loads(c)["properties"]["periods"]
    days = {}
    for per in periods:
        d = per["startTime"][:10]
        key = "high" if per.get("isDaytime") else "low"
        days.setdefault(d, {})[key] = per["temperature"]
        days[d].setdefault("text", per.get("shortForecast")) if per.get("isDaytime") else None
    for d, v in list(days.items())[:6]:
        for k in ("high", "low"):
            if k in v:
                persist.reading(conn, f"wx.{k}", d, value=float(v[k]), unit="F", source_id="NWS",
                                source_url=p["forecast"], run_id=run_id)
        if v.get("text"):
            persist.reading(conn, "wx.sky", d, value_text=v["text"], source_id="NWS", source_url=p["forecast"],
                            run_id=run_id)
    if loc.get("precip_station"):
        # A real 24-hour window (29 Nov 2026: limit=24 at 20-minute reports was
        # ~8 hours). Each report's "last hour" overlaps the next, so take the
        # largest per clock hour and add the hours. A station that reports no
        # precipitation at all says null, not 0: that is "none reported", stored
        # so the brief never reprints an old day's figure.
        from datetime import datetime as _dtm, timedelta as _td, timezone as _tz
        start = (_dtm.now(_tz.utc) - _td(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        url = f"{NWS}/stations/{loc['precip_station']}/observations?start={start}"
        st, c = _get(http_get, url, headers=NWS_H)
        if st == 200:
            obs = json.loads(c).get("features") or []
            if obs:
                hours = {}
                for o in obs:
                    pr = o.get("properties") or {}
                    v = (pr.get("precipitationLastHour") or {}).get("value")
                    if v is not None:
                        h = str(pr.get("timestamp", ""))[:13]
                        hours[h] = max(hours.get(h, 0.0), float(v))
                ts = str(obs[0]["properties"]["timestamp"])
                try:                                   # NWS stamps UTC; the brief is local
                    day = _dtm.fromisoformat(ts).astimezone().date().isoformat()
                except ValueError:
                    day = ts[:10]
                src = f"NWS {loc['precip_station']}"
                if hours:
                    persist.reading(conn, "wx.precip_24h", day, value=round(sum(hours.values()) / 25.4, 2),
                                    unit="in", source_id=src, source_url=url, run_id=run_id)
                else:
                    persist.reading(conn, "wx.precip_24h", day, value=None, value_text="none reported",
                                    unit="in", source_id=src, source_url=url, run_id=run_id)
    return list(days)[:6]


def drought(conn, run_id, loc, http_get=None, today=None):
    today = today or date.today()
    from datetime import timedelta
    params = {"aoi": loc["county_fips"], "startdate": f"{today - timedelta(days=35):%m/%d/%Y}",
              "enddate": f"{today:%m/%d/%Y}", "statisticsType": "1"}     # cumulative (K4)
    st, c = _get(http_get, USDM, params=params, headers={"Accept": "application/json"})
    if st != 200:
        raise RuntimeError(f"USDM {st}")
    rows = sorted(json.loads(c), key=lambda r: r["mapDate"])
    if not rows:
        raise RuntimeError("USDM: no rows")
    r = rows[-1]
    for cat in ("d0", "d1", "d2", "d3", "d4"):
        persist.reading(conn, f"drought.{cat}", r["mapDate"][:10], value=float(r[cat]), unit="% of county (cumulative)",
                        source_id="USDM", source_url=USDM, run_id=run_id)


def enso(conn, run_id, http_get=None):
    st, c = _get(http_get, CPC, headers={"User-Agent": "Mozilla/5.0 Chip/1.0"})
    if st != 200:
        raise RuntimeError(f"CPC {st}")
    t = html.unescape(re.sub(r"<[^>]+>", " ", c.decode("utf-8", "replace") if isinstance(c, bytes) else c))
    m = re.search(r"ENSO Alert System Status:\s*(.+?)(?:\n\s*\n|Synopsis)", t, re.S)
    status = " ".join(m.group(1).split()) if m else None
    s = re.search(r"Synopsis:\s*(.+?)(?:\n\s*\n)", t, re.S)
    synopsis = " ".join(s.group(1).split()) if s else None
    d = re.search(r"(\d{1,2} [A-Z][a-z]+ 20\d\d)", t)
    as_of = d.group(1) if d else date.today().isoformat()
    if not status:
        raise RuntimeError("CPC: no status line")
    persist.reading(conn, "enso.status", as_of, value_text=status + (f" — {synopsis}" if synopsis else ""),
                    source_id="CPC", source_url=CPC, run_id=run_id)


def _fut_spec(v):
    return (v, v) if isinstance(v, str) else (v.get("symbol"), v.get("label") or v.get("symbol"))


MONTH_CODES = {"Jan": "F", "Feb": "G", "Mar": "H", "Apr": "J", "May": "K", "Jun": "M",
               "Jul": "N", "Aug": "Q", "Sep": "U", "Oct": "V", "Nov": "X", "Dec": "Z"}
_CODE_MONTH = {v: k for k, v in MONTH_CODES.items()}


_CONTRACT_ROOT = re.compile(r"^([A-Z]+?)([FGHJKMNQUVXZ])(\d{2})$")


def contract_candidates(info):
    """The contracts a continuous '=F' quote could be on, best first: the one
    its short name gives ('Crude Oil Futures,Feb-2027' -> CLG27) and the
    underlying symbol when that already IS a contract. 20 Dec 2026: Yahoo's
    underlyingSymbol changed from the root ('CL.NYM') to the contract itself ('CLG27.NYM',
    on a roll day 'CLZ26.NYM' while the name said Feb-2027), and appending the
    month again made 'CLG27G27.NYM', so every line lost its changes for two weeks."""
    m = re.search(r"\b(" + "|".join(MONTH_CODES) + r")-(\d{4})\b", str(info.get("shortName") or ""))
    root, _, exch = str(info.get("underlyingSymbol") or "").partition(".")
    if not root or not exch:
        return []
    out, base = [], root
    full = _CONTRACT_ROOT.match(root)
    if full:
        base = full.group(1)
    if m:
        out.append(f"{base}{MONTH_CODES[m.group(1)]}{m.group(2)[2:]}.{exch}")
    if full:
        out.append(f"{root}.{exch}")
    return list(dict.fromkeys(out))


def front_contract(ticker):
    """The contract a continuous '=F' symbol is on today (the short name's, else
    the underlying's); None when the quote doesn't say."""
    try:
        info = ticker.info or {}
    except Exception:
        return None
    c = contract_candidates(info)
    return c[0] if c else None


def pick_contract(yf, ticker, cont_hist):
    """(contract, its history) for a continuous symbol, or (None, None). One
    candidate is taken as it stands; when the short name and the underlying
    disagree, the one whose close on the '=F' series' last day equals the '=F'
    close wins, and neither matching means no contract."""
    try:
        cands = contract_candidates(ticker.info or {})
    except Exception:
        return None, None
    got = []
    for c in cands:
        try:
            h = yf.Ticker(c).history(period="3mo")
        except Exception:
            h = None
        if h is not None and len(h):
            got.append((c, h))
    if len(got) <= 1 or len(cands) <= 1:
        return got[0] if got else (None, None)
    if cont_hist is None or not len(cont_hist):
        return got[0]
    day, ref = cont_hist.index[-1].date(), float(cont_hist["Close"].iloc[-1])
    for c, h in got:
        on_day = [float(r["Close"]) for idx, r in h.iterrows() if idx.date() == day]
        if on_day and abs(on_day[-1] - ref) <= max(0.01, abs(ref) * 0.0005):
            return c, h
    return None, None


def contract_month(symbol):
    """'CLG27.NYM' -> "Feb '27"; None for anything else."""
    m = re.match(r"^[A-Z]+([FGHJKMNQUVXZ])(\d{2})\.[A-Z]+$", symbol or "")
    return f"{_CODE_MONTH[m.group(1)]} '{m.group(2)}" if m else None


def futures(conn, run_id, symbols, yf=None):
    """Daily closes for the 7- and 30-day changes. A continuous '=F' series
    jumps when it rolls to the next contract (a continuous series showed a gain
    across the Dec->Mar roll that the contract itself did not have), so each line
    reads the contract the '=F' symbol is on today and fetches THAT contract's
    own history into its own series, futures.<name>:<contract>. When the quote
    doesn't name a contract, the '=F' closes go to futures.<name> and the line
    shows no changes (tables)."""
    if yf is None:
        import yfinance as yf
    for name, v in symbols.items():
        sym, _ = _fut_spec(v)
        t = yf.Ticker(sym)
        try:
            cont = t.history(period="3mo")
        except Exception:
            cont = None
        contract, h = pick_contract(yf, t, cont) if sym.endswith("=F") else (None, None)
        if h is None or len(h) == 0:
            contract, h = None, cont
        if h is None or len(h) == 0:
            continue
        got = contract or sym
        series = f"futures.{name}:{contract}" if contract else f"futures.{name}"
        for idx, row in h.iterrows():
            persist.reading(conn, series, str(idx.date()), value=float(row["Close"]), unit=got,
                            source_id="CME data via Yahoo Finance",
                            source_url=f"https://finance.yahoo.com/quote/{got}", run_id=run_id, mirror=False)


def _expiry(series):
    m = re.search(r":[A-Z]+([FGHJKMNQUVXZ])(\d{2})\.", series)
    return (int(m.group(2)), "FGHJKMNQUVXZ".index(m.group(1))) if m else (-1, -1)


def futures_latest(conn, name):
    """(series, row, month) for a futures line: the contract series with the
    newest close (on the roll day both the old and the new contract closed:
    the later-expiring one, which is where the '=F' symbol went), else the
    plain '=F' series with month None."""
    like = f"futures.{name}:%"
    cands = conn.execute("SELECT * FROM readings WHERE series LIKE ? AND value IS NOT NULL AND as_of = "
                         "(SELECT MAX(as_of) FROM readings WHERE series LIKE ? AND value IS NOT NULL)",
                         (like, like)).fetchall()
    con = max(cands, key=lambda r: _expiry(r["series"])) if cands else None
    plain = persist.latest(conn, f"futures.{name}")
    if con and (not plain or con["as_of"] >= plain["as_of"]):
        return con["series"], con, contract_month(con["series"].split(":", 1)[1])
    return (f"futures.{name}", plain, None) if plain else (None, None, None)


def cash(conn, run_id, spec, http_get=None):
    """One row of a USDA LMPR datamart report (public, no key): the latest
    report date from the Summary section, then the Detail row matching the
    config's filters (e.g. class / selling basis / grade). Value = the row's
    weighted average price."""
    from datetime import datetime as _dt
    from urllib.parse import quote
    rid = spec["report_id"]
    st, c = _get(http_get, f"{LMPR}{rid}", headers={"User-Agent": "Mozilla/5.0 Chip/1.0"})
    if st != 200:
        raise RuntimeError(f"LMPR {st}")
    res = json.loads(c).get("results") or []
    if not res:
        raise RuntimeError("LMPR: empty report")
    dates = sorted({_dt.strptime(r["report_date"], "%m/%d/%Y").date() for r in res if r.get("report_date")},
                   reverse=True)
    latest = dates[0]
    picks = [latest] + [next((d for d in dates if (latest - d).days >= gap), None) for gap in (6, 27)]
    want = {k: str(v).strip().lower() for k, v in (spec.get("filters") or {}).items()}
    got = 0
    for d in [x for x in picks if x]:
        if d != latest and conn.execute("SELECT 1 FROM readings WHERE series=? AND as_of=?",
                                        (f"cash.{spec['name']}", d.isoformat())).fetchone():
            continue                                          # already stored
        url = f"{LMPR}{rid}/{quote(spec.get('section', 'Detail'))}?q=report_date={d:%m/%d/%Y}"
        st, c = _get(http_get, url, headers={"User-Agent": "Mozilla/5.0 Chip/1.0"})
        if st != 200:
            continue
        for row in json.loads(c).get("results") or []:
            if all(str(row.get(k) or "").strip().lower() == v for k, v in want.items()) \
                    and row.get("weighted_avg_price"):
                head = f", {row['head_count']} head" if row.get("head_count") else ""
                persist.reading(conn, f"cash.{spec['name']}", d.isoformat(),
                                value=float(str(row["weighted_avg_price"]).replace(",", "")),
                                value_text=f"${row['weighted_avg_price']}/cwt{head}",
                                unit="USD/cwt", source_id="USDA AMS LMPR", source_url=url, run_id=run_id)
                got += 1
                break
    if not got:
        raise RuntimeError("LMPR: no row matched the filters")


NASS_LIST = "https://esmis.nal.usda.gov/publication/agricultural-prices"
_MONTHS = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                       "September", "October", "November", "December"], 1)}


AMS_REPORT = "https://www.ams.usda.gov/mnreports/{report}.pdf"
_DAY = r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)"


def parse_ams_hay(text):
    """USDA AMS direct hay report (pdftotext -layout) -> (report_date, rows).
    rows: {region, product, grade, unit, package, lo, hi, terms}. Pure, so the
    layout can be tested without the network."""
    m = re.search(rf"{_DAY} ([A-Z][a-z]{{2}}) (\d{{1,2}}), (\d{{4}})", text)
    when = datetime.strptime(" ".join(m.groups()), "%b %d %Y").date() if m else None
    rows, region, cls = [], None, None
    lines = text.splitlines()
    for i, raw in enumerate(lines):
        line = raw.strip()
        if not line:
            continue
        nxt = next((l.strip() for l in lines[i + 1:i + 3] if l.strip()), "")
        if nxt.startswith("Hay (") and re.fullmatch(r"[A-Z][A-Za-z ]{2,30}", line):
            region, cls = line, None
            continue
        c = re.match(r"^(.+?) - ([A-Za-z/ ]+?) \(Ask/Per (Bale|Ton)\)", line)
        if c:
            cls = {"product": c.group(1).strip(), "grade": c.group(2).strip(), "unit": c.group(3).lower()}
            continue
        r = re.match(r"^(\S.*?)\s{2,}(\d[\d,]*\.\d{2})(?:-(\d[\d,]*\.\d{2}))?(?:\s{2,}(.*))?$", line)
        if r and cls and region and not line.startswith(("Qty", "Source", "Page")):
            lo = float(r.group(2).replace(",", ""))
            hi = float(r.group(3).replace(",", "")) if r.group(3) else lo
            rows.append(dict(cls, region=region, package=r.group(1).strip(), lo=lo, hi=hi,
                             terms=re.sub(r"\s{2,}", " · ", (r.group(4) or "").strip())))
    return when, rows


def pick_ams_hay(rows, spec):
    """The rows the brief reports: one product/package/unit in the configured
    region (statewide if that region traded none), good-to-premium grades."""
    want = {g.lower() for g in spec.get("grades", ["Premium", "Good/Premium", "Good"])}
    keep = lambda r, reg: ((not spec.get("product") or r["product"].lower() == spec["product"].lower())  # noqa: E731
                           and (not spec.get("package") or r["package"].lower() == spec["package"].lower())
                           and r["unit"] == spec.get("unit", "bale").lower()
                           and r["grade"].lower() in want and (reg is None or r["region"].lower() == reg))
    got = [r for r in rows if keep(r, str(spec.get("region", "")).lower() or None)]
    return (got, spec.get("region")) if got else ([r for r in rows if keep(r, None)], spec.get("state") or "statewide")


def ams_hay(conn, run_id, spec, http_get=None):
    """A state's weekly Direct Hay Report (the report id is in the config;
    www.ams.usda.gov/mnreports, keyless; reachable over the VPN since the DNS relay, 24 Nov). Stores the
    good-to-premium range and its midpoint, dated by the report."""
    import subprocess
    import tempfile
    url = AMS_REPORT.format(report=spec["report"])
    st, pdf = _get(http_get, url, headers={"User-Agent": "Mozilla/5.0 Chip/1.0"})
    if st != 200:
        raise RuntimeError(f"AMS hay report {st}")
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(pdf); f.flush()
        text = subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, timeout=120).stdout.decode()
    when, rows = parse_ams_hay(text)
    if not when:
        raise RuntimeError("AMS hay report: no report date")
    got, where = pick_ams_hay(rows, spec)
    if not got:
        raise RuntimeError("AMS hay report: no matching rows")
    lo, hi = min(r["lo"] for r in got), max(r["hi"] for r in got)
    unit = spec.get("unit", "bale").lower()
    text_v = f"${lo:,.0f}–{hi:,.0f}/{unit}" if hi != lo else f"${lo:,.0f}/{unit}"
    persist.reading(conn, f"hay_weekly.{spec['name']}", when.isoformat(), value=round((lo + hi) / 2, 2),
                    value_text=text_v, unit=f"$/{unit}", source_id=f"USDA AMS {where}", source_url=url,
                    run_id=run_id)


def nass_hay(conn, run_id, spec, http_get=None):
    """Monthly prices received for hay in one state (USDA NASS Agricultural
    Prices, public PDF on the National Agricultural Library's ESMIS mirror;
    no key). Stores this month, last month and a year ago for each type."""
    import subprocess
    import tempfile
    st, c = _get(http_get, NASS_LIST, headers={"User-Agent": "Mozilla/5.0 Chip/1.0"})
    if st != 200:
        raise RuntimeError(f"NASS listing {st}")
    m = re.search(r"release-files/[^\"']+?\.pdf", c.decode("utf-8", "replace") if isinstance(c, bytes) else c)
    if not m:
        raise RuntimeError("NASS: no release found")
    url = "https://esmis.nal.usda.gov/sites/default/" + m.group(0)
    st, pdf = _get(http_get, url, headers={"User-Agent": "Mozilla/5.0 Chip/1.0"})
    if st != 200:
        raise RuntimeError(f"NASS pdf {st}")
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(pdf); f.flush()
        text = subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, timeout=120).stdout.decode()
    # The heading also appears in the table of contents, so take the first
    # heading whose state row actually carries the table's nine prices.
    row_re = rf"^\s*{re.escape(spec['state'])}\s*\.+\s*((?:[\d,]+\.\d+\s+){{8}}[\d,]+\.\d+)\s*$"
    head = row = None
    for h in re.finditer(r"Prices Received for Hay by Type[^\n]*?:\s*([A-Z][a-z]+) (\d{4})", text):
        m2 = re.search(row_re, text[h.end():h.end() + 8000], re.M)
        if m2:
            head, row = h, m2
            break
    if not head:
        raise RuntimeError(f"NASS: no hay row for {spec['state']}")
    mon, yr = _MONTHS[head.group(1)], int(head.group(2))
    nums = [float(x.replace(",", "")) for x in row.group(1).split()]
    if len(nums) < 9:
        raise RuntimeError("NASS: unexpected hay row")
    prev = (yr, mon - 1) if mon > 1 else (yr - 1, 12)
    when = [(yr - 1, mon), prev, (yr, mon)]                 # columns: year ago, last month, this month
    for k, kind in enumerate(("all", "alfalfa", "other")):
        for j, (y, mm) in enumerate(when):
            persist.reading(conn, f"hay.{spec['state'].lower().replace(' ', '_')}.{kind}", f"{y}-{mm:02d}-01",
                            value=nums[k * 3 + j], unit="USD/ton", source_id="USDA NASS", source_url=url,
                            run_id=run_id, mirror=False)


def collect(conn, run_id, cfg, http_get=None, yf=None):
    """Run every instrument; returns {name: 'ok' | error text}."""
    loc, ins = cfg.get("location") or {}, cfg.get("instruments") or {}
    out = {}
    jobs = [("weather", lambda: weather(conn, run_id, loc, http_get)),
            ("drought", lambda: drought(conn, run_id, loc, http_get)),
            ("enso", lambda: enso(conn, run_id, http_get)),
            ("futures", lambda: futures(conn, run_id, ins.get("futures") or {}, yf)),
            ] + [(f"cash.{a['name']}", lambda a=a: cash(conn, run_id, a, http_get)) for a in (ins.get("cash") or [])] \
              + [(f"hay.{h['state']}", lambda h=h: nass_hay(conn, run_id, h, http_get)) for h in (ins.get("hay") or [])] \
              + [(f"hay_weekly.{h['name']}", lambda h=h: ams_hay(conn, run_id, h, http_get))
                 for h in (ins.get("hay_weekly") or [])]
    for name, fn in jobs:
        try:
            fn(); out[name] = "ok"
        except Exception as e:
            out[name] = f"{type(e).__name__}: {e}"[:160]
    return out


def _change(conn, series, latest, days):
    """'+1.25 (+0.6%)' against the reading at least `days` before the latest."""
    from datetime import timedelta
    target = (date.fromisoformat(latest["as_of"][:10]) - timedelta(days=days)).isoformat()
    r = conn.execute("SELECT value FROM readings WHERE series=? AND as_of <= ? AND value IS NOT NULL "
                     "ORDER BY as_of DESC LIMIT 1", (series, target)).fetchone()
    if not r or not r["value"] or latest["value"] is None:
        return "—"
    d = latest["value"] - r["value"]
    return f"{d:+,.2f} ({d / r['value'] * 100:+.1f}%)"


def tables(conn, today=None, cfg=None):
    """The instrument block, built only from readings rows (I7, A3): weather
    rows, condition lines, and market rows with the latest value and its
    7- and 30-day change. Every row names its series, as-of date and source."""
    from datetime import timedelta
    today = today or date.today()
    ins = (cfg or {}).get("instruments") or {}

    def latest(series):
        return persist.latest(conn, series)
    weather = []
    for h in conn.execute("SELECT as_of, value, source_url FROM readings WHERE series='wx.high' AND as_of >= ? "
                          "ORDER BY as_of LIMIT 6", (today.isoformat(),)).fetchall():
        lo = conn.execute("SELECT value FROM readings WHERE series='wx.low' AND as_of=?", (h["as_of"],)).fetchone()
        sky = conn.execute("SELECT value_text FROM readings WHERE series='wx.sky' AND as_of=?", (h["as_of"],)).fetchone()
        d = date.fromisoformat(h["as_of"])
        weather.append({"day": f"{d:%a %d}", "high": f"{h['value']:.0f}°F", "low": f"{lo['value']:.0f}°F" if lo else "—",
                        "sky": sky["value_text"] if sky else "", "series": "wx.high", "as_of": h["as_of"],
                        "source_url": h["source_url"]})
    conditions = []
    p = latest("wx.precip_24h")
    if p:
        if (today - date.fromisoformat(str(p["as_of"])[:10])).days > 2:
            text = f"Rain: no report from {p['source_id']} since {p['as_of']}"
        elif p["value"] is None:
            text = f"Rain, last 24 hours: {p['value_text'] or 'none reported'} ({p['source_id']}, {p['as_of']})"
        else:
            text = f"Rain, last 24 hours: {p['value']:.2f} in ({p['source_id']}, {p['as_of']})"
        conditions.append({"text": text, "series": "wx.precip_24h", "as_of": p["as_of"],
                           "source_url": p["source_url"]})
    d1, d0 = latest("drought.d1"), latest("drought.d0")
    if d1 and d0:
        conditions.append({"text": f"Drought: {d0['value']:.0f}% of the county abnormally dry or worse, "
                                   f"{d1['value']:.0f}% in moderate drought or worse (USDM, {d1['as_of']})",
                           "series": "drought.d1", "as_of": d1["as_of"], "source_url": d1["source_url"]})
    e = latest("enso.status")
    if e:
        conditions.append({"text": f"ENSO: {e['value_text'][:240]} (CPC, {e['as_of']})",
                           "series": "enso.status", "as_of": e["as_of"], "source_url": e["source_url"]})
    markets = []
    for a in ins.get("cash") or []:                      # main market lines first
        series = f"cash.{a['name']}"
        r = latest(series)
        if r:
            markets.append({"label": a.get("label", a["name"]), "latest": f"${r['value']:,.2f}/cwt",
                            "d7": _change(conn, series, r, 6), "d30": _change(conn, series, r, 27),
                            "as_of_text": f"weekly · {date.fromisoformat(r['as_of']):%b %d}", "source": "USDA AMS",
                            "series": series, "as_of": r["as_of"], "source_url": r["source_url"]})
    for name, v in (ins.get("futures") or {}).items():   # then futures, every line dated
        label = _fut_spec(v)[1]
        unit = v.get("unit", "") if isinstance(v, dict) else ""
        series, r, month = futures_latest(conn, name)
        if r:
            if month:                                     # one contract: its own changes, named
                label = re.sub(r"\s*\(front month\)\s*$", "", label) + f" ({month})"
            markets.append({"label": label, "latest": f"{r['value']:,.2f}{(' ' + unit) if unit else ''}",
                            # the continuous series jumps at a roll: no changes unless one contract
                            "d7": _change(conn, series, r, 7) if month else "—",
                            "d30": _change(conn, series, r, 30) if month else "—",
                            "as_of_text": f"{date.fromisoformat(r['as_of']):%b %d}", "source": "CME via Yahoo Finance",
                            "series": series, "as_of": r["as_of"], "source_url": r["source_url"]})
    weekly_fresh = False
    for h in ins.get("hay_weekly") or []:
        series = f"hay_weekly.{h['name']}"
        r = latest(series)
        if r and (today - date.fromisoformat(r["as_of"][:10])).days <= 30:
            weekly_fresh = True
            where = (r["source_id"] or "").replace("USDA AMS ", "") or h.get("region", "statewide")
            markets.append({"label": f"{h.get('label', 'Hay')} ({where})", "latest": r["value_text"],
                            "d7": _change(conn, series, r, 6), "d30": _change(conn, series, r, 27),
                            "as_of_text": f"{date.fromisoformat(r['as_of']):%b %d} (weekly report)",
                            "source": "USDA AMS", "series": series, "as_of": r["as_of"],
                            "source_url": r["source_url"]})
    # The monthly NASS rows stand in only while the weekly report is missing.
    for h in ([] if weekly_fresh else (ins.get("hay") or [])):
        for kind in h.get("kinds", ["other", "all"]):
            series = f"hay.{h['state'].lower().replace(' ', '_')}.{kind}"
            r = latest(series)
            if r:
                label = (h.get("labels") or {}).get(kind, f"Hay, {kind} ({h['state']})")
                markets.append({"label": label, "latest": f"${r['value']:,.0f}/ton", "d7": "—",
                                "d30": _change(conn, series, r, 25),
                                "as_of_text": f"{date.fromisoformat(r['as_of']):%b %Y} (monthly)", "source": "USDA NASS",
                                "series": series, "as_of": r["as_of"], "source_url": r["source_url"]})
    return {"weather": weather, "conditions": conditions, "markets": markets}


def lines(conn, today=None, cfg=None):
    """Flat list of every instrument row (draft record, tests): text, series, as_of, source_url."""
    t = tables(conn, today, cfg)
    out = [dict(w, text=f"{w['day']}: high {w['high']}, low {w['low']}, {w['sky']} [NWS]") for w in t["weather"]]
    out += t["conditions"]
    out += [dict(m, text=f"{m['label']}: {m['latest']} (7-day {m['d7']}, 30-day {m['d30']}; {m['as_of_text']}) "
                         f"[{m['source']}]") for m in t["markets"]]
    return out
