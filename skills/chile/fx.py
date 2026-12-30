"""Peso exchange rate as a reading (spec 7.9, K7). Code fetches it and the
template prints it with its as-of date; no model is involved (I7).

K7 (checked 24 Nov 2026 from the VPN exit): mindicador.cl answers 500 / drops
TLS; open.er-api.com (ExchangeRate-API, no key, daily) works and is pinned.
The Banco Central de Chile API needs a registration only the admin can do —
the authoritative option if he registers."""
import json

SOURCES = [("https://open.er-api.com/v6/latest/USD", "ExchangeRate-API (open.er-api.com)"),
           ("https://mindicador.cl/api/dolar", "Banco Central vía mindicador.cl")]


def _parse(url, content):
    d = json.loads(content)
    if "open.er-api.com" in url:
        if d.get("result") != "success" or "CLP" not in d.get("rates", {}):
            return None
        from email.utils import parsedate_to_datetime
        as_of = parsedate_to_datetime(d["time_last_update_utc"]).date().isoformat()
        return as_of, float(d["rates"]["CLP"])
    serie = d.get("serie") or []
    return (serie[0]["fecha"][:10], float(serie[0]["valor"])) if serie else None


def fetch(conn, run_id=None, http_get=None):
    from skills.grounded import persist
    for url, label in SOURCES:
        try:
            if http_get:
                status, content = http_get(url)
            else:
                import requests
                r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0 Chip/1.0"})
                status, content = r.status_code, r.content
            got = _parse(url, content) if status == 200 else None
        except Exception:
            got = None
        if got:
            persist.reading(conn, "fx.clp_usd", got[0], value=got[1], unit="CLP per USD",
                            source_id=label, source_url=url, run_id=run_id)
            return got
    return None


def line(conn):
    from skills.grounded import persist
    r = persist.latest(conn, "fx.clp_usd")
    if not r:
        return None
    return (f"Tipo de cambio: {r['value']:,.2f} pesos chilenos por dólar estadounidense "
            f"(al {r['as_of']}; {r['source_id']}).")
