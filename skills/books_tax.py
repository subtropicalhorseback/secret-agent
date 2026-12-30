"""Tax figures for the tax preparer (Build 3b, 4 Dec 2026): the rule table, the MACRS engine, and each asset's
tax depreciation for a year on three paths side by side.

An ESTIMATE FOR the preparer: nothing here is posted. The books keep the owner's GAAP policy (straight line, their lives,
the month after in service); tax depreciation is a view, and the election is the preparer's (shown, not chosen).

RULES and CLASSES are the only places a tax figure lives. Every one carries its primary source
(publication, edition, section) as read from irs.gov at build time, 4 Dec 2026; none is written from memory.
The MACRS percentages are COMPUTED (declining balance switching to straight line on the remaining basis,
each year rounded as the tables print) and tests/test_books_tax.py pins all 998 printed rates of Pub 946
(2025) Appendix A Tables A-1..A-5 and A-8 to them; the 5 printed rows that differ are kept as printed (PRINTED).

The tax placed-in-service date: an asset in use before the business began is placed in service for tax ON
the business-start date (Pub 946 (2025) ch. 1: depreciation begins when property is placed in service "for use
in your trade or business"). One input, `business_start` (a D-item waiting on the preparer), sets it; blank =
1 Jan of the first posted book, labelled as assumed on every page.
"""
import math
import re
from datetime import date
from fractions import Fraction

from skills import books_config

_TAX = books_config.load()["tax"]          # the owner's tax records (config/books.yaml), never code
UTV_WORDS = tuple(_TAX.get("utv_words") or ())
REPAIR_ITEMS = list(_TAX.get("repair_items") or [])
PREPARER = books_config.load()["tax_preparer"]              # the tax preparer, as output names them
PREPARER_SHORT = books_config.load()["tax_preparer_short"]
TXT = books_config.load()["text"]

FETCHED = "read from irs.gov 4 Dec 2026"
P946 = "IRS Pub 946 (2025)"
P225 = "IRS Pub 225 (2026)"

RULES = {
    "macrs": {"source": f"{P946} ch. 4 (Figuring the deduction without the tables; Which Convention Applies?) "
                        f"and Appendix A Tables A-1 to A-5, A-8"},
    "farm_methods": {"value": "200% DB for farm 3-, 5-, 7- and 10-year property placed in service after 2017 "
                              "(150% DB elective); 150% DB for 15- and 20-year property",
                     "source": f"{P225} ch. 7, Which Depreciation Method Applies? (Depreciation Table; Property "
                               f"used in farming business)"},
    "mid_quarter": {"value": Fraction(40, 100),
                    "source": f"{P946} ch. 4, The mid-quarter convention: bases placed in service in the last 3 "
                              f"months over 40% of the year's; leaves out property placed in service and disposed of "
                              f"in the same year; bases after section 179, NOT reduced for the special allowance"},
    "disposal_mq": {"value": {1: Fraction(1, 8), 2: Fraction(3, 8), 3: Fraction(5, 8), 4: Fraction(7, 8)},
                    "source": f"{P946} ch. 4, year of disposition: a full year's depreciation times 12.5%, 37.5%, "
                              f"62.5% or 87.5% by the quarter disposed (mid-quarter); half a year (half-year)"},
    "same_year": {"source": f"{P946} ch. 1, Excepted Property: property placed in service and disposed of in the "
                            f"same year cannot be depreciated"},
    "placed_in_service": {"source": f"{P946} ch. 1, Placed in Service: ready and available for a specific use; "
                                    f"depreciation begins when placed in service for use in your trade or business"},
    "bonus": {"value": 100, "acquired_after": date(2025, 1, 19),
              "source": f"{P946} What's New for 2025 and ch. 3: P.L. 119-21 reinstated the 100% special "
                        f"depreciation allowance for qualified property acquired and placed in service after "
                        f"January 19, 2025, unless you elect out (40% could be elected instead for the first tax "
                        f"year ending after that date)"},
    "bonus_ads": {"source": f"{P225} ch. 7, ADS required for some farmers: farm property used while an election "
                            f"not to apply the uniform capitalization rules is in effect uses ADS (and gets no special "
                            f"allowance)"},
    "s179": {"value": {2026: (256_000_000, 409_000_000)},      # cents: the limit, reduced above this much
             "source": f"{P946} What's New for 2026: section 179 limit $2,560,000, reduced dollar for dollar above "
                       f"$4,090,000 of section 179 property placed in service; limited to taxable income from "
                       f"active trades or businesses (Reg. 1.179-2(c)(6)(iv): wages count)"},
    "s179_property": {"source": f"{P225} ch. 7, Section 179: What Property Qualifies? (tangible personal property incl. "
                                f"breeding livestock; single-purpose agricultural structures) and What Property Does Not "
                                f"Qualify? (land and land improvements; 'agricultural fences used to confine livestock "
                                f"do qualify'); section 1245 property does not include buildings (a barn, a house)"},
    "s195": {"value": {"deduct": 500_000, "phaseout": 5_000_000, "months": 180},
             "source": f"{P225} ch. 8, Business Startup Costs: deduct up to $5,000 in the year the active "
                       f"business begins, reduced by start-up costs over $50,000; the rest over 180 months from the "
                       f"month the active trade or business begins (Form 4562-B)"},
    "s183": {"value": (3, 5),
             "source": f"{P225} ch. 5, Not-for-Profit (Hobby) Farming: presumed for profit with a profit in at least "
                       f"3 of the last 5 tax years including the current year (gross income more than deductions); "
                       f"Form 5213 postpones the determination until 5 years after you first started farming"},
    "mileage_2026": {"value": ((date(2026, 1, 1), date(2026, 6, 30), Fraction(725, 10)),
                               (date(2026, 7, 1), date(2026, 12, 31), Fraction(76))),
                     "source": "IRS Standard mileage rates page (reviewed 28 Jul 2026): business 72.5 cents a mile "
                               "1 Jan-30 Jun 2026 (IR-2025-128), 76 cents 1 Jul-31 Dec 2026 (IR-2026-29)"},
    "immature_livestock": {"source": f"{P225} ch. 7, Immature livestock: depreciation begins when livestock bought "
                                     f"for breeding can be bred; the basis is the initial cost"},
    "chickens": {"source": f"{P225} ch. 4, Chickens, seeds, and young plants: a cash method farmer can deduct hens "
                           f"and chicks bought for commercial egg production, or for raising and resale, when paid, "
                           f"if done consistently"},
}

# Tax classes: (label, GDS years, ADS years, GDS method, source, section 179 property). Farm 10-year property is
# 200% DB (after 2017). Section 179: RULES["s179_property"] (a general farm building is not; an agricultural
# fence confining livestock is, per Pub 225, though Pub 946 lists fences among land improvements).
CLASSES = {
    "fence": ("agricultural fence", 7, 10, "200DB",
              f"{P225} Table 7-1 Fences (agricultural); {P946} Table B-1 class 01.1", True),
    "farm_equipment_new": ("new farm machinery and equipment", 5, 10, "200DB",
                           f"{P225} Table 7-1 note 3: original use starts with you, placed in service after 2017 "
                           f"(not a fence, grain bin or land improvement)", True),
    "farm_equipment_used": ("used farm machinery and equipment", 7, 10, "200DB", f"{P225} Table 7-1", True),
    "trailer": ("trailer (class 00.27)", 5, 6, "200DB", f"{P946} Table B-1 class 00.27 Trailers", True),
    "light_truck": ("truck under 13,000 lb (class 00.241)", 5, 5, "200DB",
                    f"{P225} Table 7-1 Truck (actual weight less than 13,000 lbs.)", True),
    "farm_building": ("farm building", 20, 25, "150DB",
                      f"{P225} Table 7-1 Farm buildings (not single-purpose structures)", False),
    "single_purpose": ("single-purpose livestock structure", 10, 15, "200DB",
                       f"{P225} Table 7-1 and ch. 7: built and used to house, raise and feed one kind of "
                       f"livestock (poultry included) AND to house the equipment for it", True),
    "breeding_cattle": ("breeding cattle", 5, 7, "200DB", f"{P225} Table 7-1 Cattle (dairy or breeding)", True),
    "breeding_goats": ("breeding goats", 5, 5, "200DB", f"{P225} Table 7-1 Goats and sheep (breeding)", True),
}

FIRST_YEAR = 2026        # the first posted book: the default business start is its 1 Jan
START_D = _TAX["start_d"]   # the D-item "Start of the business", waiting on the tax preparer


# ─── the MACRS engine ─────────────────────────────────────────────────────────

def _places(life):
    return 3 if Fraction(str(life)) >= 20 else 2      # Pub 946 prints 20-year and longer rows to 3 places


def _round(x, places):
    q = 10 ** places
    return Fraction(math.floor(x * q + Fraction(1, 2)), q)       # half up (x >= 0)


def first_fraction(convention, quarter=None):
    """The part of a year the first year counts: half-year 1/2; mid-quarter Q1 7/8 (10.5 of 12 months) ...
    Q4 1/8."""
    if convention == "HY":
        return Fraction(1, 2)
    if convention == "MQ" and quarter in (1, 2, 3, 4):
        return Fraction(2 * (4 - quarter) + 1, 8)
    raise ValueError(f"convention {convention!r} quarter {quarter!r}")


# Where the printed tables differ from the formula (found 4 Dec 2026 by tests/test_books_tax.py: 5 rows of 998
# rates). The printed row governs: it is what the tables (and the software the preparer uses) apply. A-3 7-year prints
# 17.85 for 17.857 (cut, not rounded); A-2 20-year prints 7.000 for 7.008 while its later years follow 7.008 (the
# last year absorbs it); the three A-8 rows alternate .x2/.x3 one year out of phase on exact ties. The test
# checks this list is exactly the set of differences, so nothing here can hide a formula error.
PRINTED = {
    ("200DB", "MQ", 2, Fraction(7)): "17.85 23.47 16.76 11.97 8.87 8.87 8.87 3.34",
    ("150DB", "MQ", 1, Fraction(20)): "6.563 7.000 6.482 5.996 5.546 5.130 4.746 4.459 4.459 4.459 4.459 4.460 4.459 "
                                      "4.460 4.459 4.460 4.459 4.460 4.459 4.460 0.565",
    ("SL", "HY", None, Fraction(19, 2)): "5.26 10.53 10.53 10.53 10.52 10.53 10.52 10.53 10.52 10.53",
    ("SL", "HY", None, Fraction(33, 2)): "3.03 6.06 6.06 6.06 6.06 6.06 6.06 6.06 6.06 6.06 6.06 6.06 6.06 6.06 6.06 "
                                         "6.06 6.07",
    ("SL", "HY", None, Fraction(53, 2)): "1.887 3.774 3.774 3.774 3.774 3.774 3.773 3.774 3.773 3.774 3.773 3.774 3.773 "
                                         "3.773 3.774 3.773 3.774 3.773 3.774 3.773 3.774 3.773 3.774 3.773 3.774 "
                                         "3.773 3.774",
}


def macrs_rates(life, method="200DB", convention="HY", quarter=None, printed=True):
    """The year-by-year percentages of the unadjusted basis (Fractions, as printed: 2 places, 3 for 20 years
    and longer). Each year: declining balance on what is left, or straight line over what is left of the
    recovery period when that is equal or greater (the switch), rounded half up; the last year takes the rest.
    The tables are this on a basis of 100.00, except the PRINTED rows (printed=False gives the formula alone)."""
    life = Fraction(str(life))
    p = PRINTED.get((method, convention, quarter if convention == "MQ" else None, life)) if printed else None
    if p:
        return [Fraction(x) for x in p.split()]
    places = _places(life)
    rate = {"200DB": 2 / life, "150DB": Fraction(3, 2) / life, "SL": 1 / life}[method]
    first = first_fraction(convention, quarter)
    years = math.ceil(life + first) if (life + first) % 1 else int(life + first)
    years = max(years, 1)
    left, span, out = Fraction(100), life, []
    for n in range(1, years + 1):
        part = first if n == 1 else min(Fraction(1), span)
        if n == years:
            d = left
        else:
            sl = left * part / span
            d = sl if method == "SL" else max(left * rate * part, sl)
            d = min(_round(d, places), left)
        out.append(d)
        left -= d
        span -= part
    return out


def _cents(basis, pct):
    return int(math.floor(Fraction(int(basis)) * pct / 100 + Fraction(1, 2)))


# ─── classes ─────────────────────────────────────────────────────────────────

def classify(row):
    """(class key or None, 'rule' | 'judgment' | 'recorded', note). A class recorded on the row (the asset
    verb's tax_class, the owner's or the preparer's) wins when code can read it; a judgment call defaults to the likelier
    reading (the slower one when evenly balanced), with the alternative named for the preparer."""
    rec = str(row.get("tax_class") or "").strip()
    if rec:
        low = rec.lower()
        for k, cl in CLASSES.items():
            if k.replace("_", " ") in low or cl[0].lower() in low:
                return k, "recorded", f"class recorded on the register: {rec}"
    name, acct = str(row.get("name") or "").lower(), int(row.get("acct") or 0)
    rec_note = f"; recorded class '{rec}' not read by code" if rec else ""
    if acct == 1600:
        if "energizer" in name:
            return "fence", "judgment", (f"part of the fence (7-year) or new farm equipment (5-year) - {PREPARER_SHORT}"
                                         + rec_note)
        if "clearing" in name:
            return "fence", "rule", ("fence; but initial land clearing is land cost, not depreciable: the split is a "
                                     "later D-item" + rec_note)
        return "fence", "rule", rec_note.lstrip("; ")
    if acct == 1620:
        if "coop" in name:
            return "single_purpose", "judgment", ("single-purpose only if it houses the feeders and waterers too; "
                                                  f"else a farm building (20-year) - {PREPARER_SHORT}" + rec_note)
        return "farm_building", "judgment", ("a single-purpose structure (10-year) needs built-in equipment for the "
                                             f"animals; a portable unit could be equipment - {PREPARER_SHORT}" + rec_note)
    if acct == 1700:
        if "weld" in name:
            return "farm_equipment_new", "judgment", (f"{TXT['tax_weld']} - {PREPARER_SHORT}" + rec_note)
        return "farm_equipment_new", "judgment", f"new (5-year) or used (7-year) - {PREPARER_SHORT}" + rec_note
    if acct == 1710:
        if "trailer" in name:
            return "trailer", "rule", rec_note.lstrip("; ")
        if any(w in name for w in UTV_WORDS):
            return "farm_equipment_new", "judgment", ("a UTV as farm equipment bought new (5-year, ADS 10) or a "
                                                      f"light truck (5-year, ADS 5); used, 7-year - {PREPARER_SHORT}" + rec_note)
        return "light_truck", "judgment", f"vehicle class - {PREPARER_SHORT}" + rec_note
    if acct == 1500:
        return "breeding_cattle", "rule", rec_note.lstrip("; ")
    if acct == 1510:
        return "breeding_goats", "rule", rec_note.lstrip("; ")
    return None, "judgment", f"no class verified for this account - {PREPARER_SHORT}" + rec_note


# ─── the year ────────────────────────────────────────────────────────────────

def _d(s):
    return date.fromisoformat(str(s)[:10]) if s else None


def _q(d):
    return (d.month - 1) // 3 + 1


def business_start(c, book=None):
    """(date, assumed). The input is set by the D-item's answer; blank = 1 Jan of the first posted book."""
    for b in ([int(book)] if book else []) + [FIRST_YEAR]:
        r = c.execute("SELECT value FROM ledger_inputs WHERE book=? AND key='business_start'", (b,)).fetchone()
        if r and r["value"]:
            v = str(r["value"]).strip()
            return date.fromisoformat(v + "-01" if len(v) == 7 else v), False
    return date(FIRST_YEAR, 1, 1), True


def ensure_input(c):
    """The business_start input in the first posted book (blank until the D-item is answered)."""
    if not c.execute("SELECT 1 FROM ledger_inputs WHERE book=? AND key='business_start'", (FIRST_YEAR,)).fetchone():
        c.execute("INSERT INTO ledger_inputs (book, key, label, value, note, kind, pos, source) VALUES "
                  "(?, 'business_start', ?, NULL, ?, 'input', 6, 'books_tax')",
                  (FIRST_YEAR, f"Month the ranch business began, for tax (D{START_D}): blank = 1 Jan {FIRST_YEAR} "
                               f"assumed",
                   "Sets the tax placed-in-service date of everything bought before it, the section 195 start, "
                   "and the section 183 years. Code reads it; nothing posts from it."))


def _excluded_reason(row, start, year):
    acct, name = int(row.get("acct") or 0), str(row.get("name") or "")
    if row["status"] == "pending":
        return "pending: not bought or booked yet"
    if acct == 1610:
        return "not placed in service yet (materials for a project not finished)"
    if acct == 1720:
        return TXT["tax_1720"]
    if acct == 1520 and not row.get("in_service"):
        return ("no in-service date; hens and chicks bought for egg production or for raising and resale may be "
                "deducted when paid if done consistently (Pub 225 ch. 4) - a later D-item")
    if acct == 1500 and not row.get("in_service"):
        return "depreciation begins when they can be bred (Pub 225 ch. 7, Immature livestock): give that date"
    for item in REPAIR_ITEMS:      # items the owner called a repair (config/books.yaml tax.repair_items)
        if item["match"] in name.lower() and not row.get("in_service"):
            return item["reason"]
    if not row.get("in_service"):
        return "no in-service date in the books"
    if not row.get("cost"):
        return "no cost in the books"
    return None


def _tests(items, basis_of):
    """The mid-quarter test for each placed-in-service year, on the bases basis_of gives."""
    conv = {}
    for y in sorted({i["pis"].year for i in items}):
        ys = [i for i in items if i["pis"].year == y]
        tot = sum(basis_of(i) for i in ys)
        q4 = sum(basis_of(i) for i in ys if _q(i["pis"]) == 4)
        conv[y] = {"total": tot, "q4": q4, "mq": tot > 0 and Fraction(q4, tot) > RULES["mid_quarter"]["value"]}
    return conv


def _gds_year(i, year, cv):
    """Regular MACRS for `year` under the convention cv decides: (amount, ADS amount, left after it, convention, n)."""
    convention, quarter = ("MQ", _q(i["pis"])) if cv["mq"] else ("HY", None)
    n = year - i["pis"].year + 1
    gds = macrs_rates(i["gds"], i["method"], convention, quarter)
    ads = macrs_rates(i["ads"], "SL", convention, quarter)
    part = Fraction(1)
    if i["disposed"] and i["disposed"].year == year and n > 1:
        part = RULES["disposal_mq"]["value"][_q(i["disposed"])] if cv["mq"] else Fraction(1, 2)
    pct = lambda rs: rs[n - 1] * part if n <= len(rs) else Fraction(0)       # noqa: E731
    amt = _cents(i["basis"], pct(gds))
    before = sum(_cents(i["basis"], x) for x in gds[:n - 1])
    left = 0 if i["disposed"] else i["basis"] - before - amt
    return amt, _cents(i["basis"], pct(ads)), left, convention + (f" Q{quarter}" if quarter else ""), n


def year_depreciation(c, year=None):
    """Each booked register row's tax depreciation for `year` on three paths: (a) MACRS GDS electing out of
    the special allowance, (b) the 100% special allowance, (c) section 179 on what qualifies, the rest regular
    MACRS (the special allowance elected out); ADS for reference.
    Returns {"year", "start", "assumed", "assets": [...], "excluded": [...], "mq": {...}, "totals": {...}}."""
    year = int(year or FIRST_YEAR)
    start, assumed = business_start(c, year)
    rows = [dict(r) for r in c.execute("SELECT * FROM ledger_assets WHERE book=? AND status IN ('booked','pending') "
                                       "ORDER BY pos, id", (year,))]
    items, excluded = [], []
    for r in rows:
        why = _excluded_reason(r, start, year)
        if why:
            excluded.append({"reg": r["id"], "name": r["name"], "cost": r.get("cost") or 0, "why": why})
            continue
        used = _d(r["in_service"])          # a carried copy follows its source unless changed in its own book
        pis = max(used, start)
        gone = _d(r.get("disposed"))
        if gone and gone.year < year:
            continue
        if pis.year > year:
            excluded.append({"reg": r["id"], "name": r["name"], "cost": r["cost"],
                             "why": f"placed in service for tax {pis:%-d %b %Y}, after {year}"})
            continue
        key, kind, note = classify(r)
        if key is None:
            excluded.append({"reg": r["id"], "name": r["name"], "cost": r["cost"], "why": note})
            continue
        items.append({"reg": r["id"], "name": r["name"], "acct": r["acct"], "basis": int(r["cost"]),
                      "used": used, "pis": pis, "disposed": gone, "cls": key, "kind": kind, "note": note,
                      "label": CLASSES[key][0], "gds": CLASSES[key][1], "ads": CLASSES[key][2],
                      "method": CLASSES[key][3], "s179": CLASSES[key][5], "acquired": used})
    same = [i for i in items if i["disposed"] and i["disposed"].year == i["pis"].year]
    for i in same:
        items.remove(i)
        excluded.append({"reg": i["reg"], "name": i["name"], "cost": i["basis"],
                         "why": f"placed in service for tax and disposed of in {i['pis'].year}: no depreciation "
                                f"(Pub 946 ch. 1); its cost is the basis for the gain or loss (Form 4797) - {PREPARER_SHORT}"})
    # the mid-quarter test for each placed-in-service year: bases NOT reduced for the special allowance (paths a,
    # b, ADS); under (c) the bases left after section 179 decide it (Pub 946 ch. 4), so (c) has its own test
    conv = _tests(items, lambda i: i["basis"])
    conv_c = _tests(items, lambda i: 0 if i["s179"] else i["basis"])
    t = {"a": 0, "b": 0, "c": 0, "c179": 0, "ads": 0, "left_a": 0, "left_c": 0}
    for i in items:
        i["a"], i["ads_amt"], i["left_a"], i["convention"], n = _gds_year(i, year, conv[i["pis"].year])
        i["year_n"] = n
        bonus_ok = i["acquired"] > RULES["bonus"]["acquired_after"]
        i["b"] = (i["basis"] if n == 1 else 0) if bonus_ok else i["a"]     # taken in its first year on this path
        i["bonus_ok"] = bonus_ok
        if i["s179"]:
            i["c"], i["left_c"], i["c179"] = (i["basis"] if n == 1 else 0), 0, (i["basis"] if n == 1 else 0)
        else:                                  # not section 179 property: regular MACRS, its own convention
            i["c"], _x, i["left_c"], i["convention_c"], _n = _gds_year(i, year, conv_c[i["pis"].year])
            i["c179"] = 0
        for k in ("a", "b", "c", "c179", "left_a", "left_c"):
            t[k] += i[k]
        t["ads"] += i["ads_amt"]
    lim, phase = RULES["s179"]["value"].get(year, (None, None))
    s179_note = ""
    if lim is not None:
        placed = sum(i["basis"] for i in items if i["year_n"] == 1 and i["s179"])     # section 179 property only
        cap = max(0, lim - max(0, placed - phase))
        if t["c179"] > cap:
            s179_note = f"over the {year} limit: capped at {_m(cap)}"
            t["c"] -= t["c179"] - cap
            t["c179"] = cap
    excluded.sort(key=lambda x: x["reg"])
    return {"year": year, "start": start, "assumed": assumed, "assets": items, "excluded": excluded,
            "mq": conv, "mq_c": conv_c, "totals": t, "s179_note": s179_note}


# ─── text ────────────────────────────────────────────────────────────────────

def _m(cents):
    return f"${cents / 100:,.2f}"


def _short(name, n=46):
    name = re.sub(r"\s+", " ", str(name)).strip()
    return name if len(name) <= n else name[:n - 1].rstrip(" ,-(") + "…"


def depreciation_lines(c, year=None):
    v = year_depreciation(c, year)
    y, t = v["year"], v["totals"]
    out = [f"{y} tax depreciation - an estimate for {PREPARER} (code, from the register; nothing posted; the "
           f"election is {PREPARER_SHORT}'s, shown not chosen)"]
    if v["assumed"]:
        out.append(f"Business start: {v['start']:%-d %b %Y} ASSUMED ({TXT['tax_start_why']}D{START_D} "
                   f"waits on {PREPARER_SHORT}). Everything in use before it is placed in service for tax that day"
                   f"{TXT['tax_start_src']}.")
    else:
        out.append(f"Business start: {v['start']:%-d %b %Y} (D{START_D}). Anything in use before it is placed in "
                   f"service for tax that day.")
    for py, cv in sorted(v["mq"].items()):
        share = f"{cv['q4'] * 100 / cv['total']:.1f}%" if cv["total"] else "0%"
        out.append(f"Placed in service {py}: {_m(cv['total'])}, last quarter {_m(cv['q4'])} = {share}: "
                   + ("MID-QUARTER convention (over 40%)." if cv["mq"] else "half-year convention (not over 40%)."))
    for py, cv in sorted(v["mq_c"].items()):
        if cv["total"] and cv["mq"] != v["mq"][py]["mq"]:
            out.append(f"  Under (c) the {py} bases left after section 179 ({_m(cv['total'])}, last quarter "
                       f"{_m(cv['q4'])} = {cv['q4'] * 100 / cv['total']:.1f}%) make it "
                       + ("MID-QUARTER for them." if cv["mq"] else "half-year for them."))
    out += ["Paths for the year:",
            f"  (a) MACRS GDS, electing out of the special allowance: {_m(t['a'])}; left for later years "
            f"{_m(t['left_a'])}",
            f"  (b) 100% special allowance (the default unless {PREPARER_SHORT} elects out): {_m(t['b'])}",
            f"  (c) Section 179 on what qualifies {_m(t['c179'])}, the rest regular MACRS (allowance elected out) "
            f"{_m(t['c'] - t['c179'])}: {_m(t['c'])}; left for later years {_m(t['left_c'])}. Section 179 is limited "
            f"to taxable income from active trades or businesses, wages included"
            f"{'; ' + v['s179_note'] if v['s179_note'] else ''}",
            f"  ADS, straight line (reference): {_m(t['ads'])}"]
    if any(i["year_n"] > 1 for i in v["assets"]):
        out.append("  Rows placed in service before this year: (b) and (c) took them in their first year; what the "
                   f"earlier return claimed decides it - {PREPARER_SHORT}.")
    out.append("Per asset (basis; class; placed in service; a / b / c / ADS):")
    for i in v["assets"]:
        b = _m(i["b"])
        when = f"{i['pis']:%-d %b %Y}" + (f" (in use {i['used']:%-d %b %Y})" if i["used"] < i["pis"] else "")
        out.append(f"  reg {i['reg']} {_short(i['name'])}: {_m(i['basis'])}; {i['gds']}-yr {i['label']}"
                   f" ({i['convention']}{', year ' + str(i['year_n']) if i['year_n'] > 1 else ''}); {when}; "
                   f"{_m(i['a'])} / {b} / {_m(i['c'])} / {_m(i['ads_amt'])}"
                   + ("" if i["s179"] else " [not section 179 property: a building]")
                   + ("" if i["bonus_ok"] else f" [acquired before 20 Jan 2025: no 100% allowance here - {PREPARER_SHORT}]")
                   + (f" [{i['kind']}: {i['note']}]" if i["note"] else ""))
    if v["excluded"]:
        out.append("Not depreciated this year:")
        for x in v["excluded"]:
            out.append(f"  reg {x['reg']} {_short(x['name'])}{' ' + _m(x['cost']) if x['cost'] else ''}: {x['why']}")
    out.append("Sources: Pub 946 (2025) ch. 1, 3, 4 and Appendix A; Pub 225 (2026) ch. 7 (Table 7-1, section 179 "
               f"property); {FETCHED}. The percentages are computed by formula and checked against every printed "
               f"rate: 993 match the formula; the 5 that differ are used as printed.")
    return out
