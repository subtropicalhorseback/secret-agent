"""Books Build 3b (4 Dec 2026): the tax rule table, the MACRS engine and the year's tax depreciation for Acme.

The engine COMPUTES the MACRS percentages (declining balance switching to straight line on what is left,
rounded half up as printed). Every printed rate of IRS Pub 946 (2025) Appendix A Tables A-1 to A-5 (GDS 200%
and 150% DB, half-year and mid-quarter Q1-Q4, 3- to 20-year) and A-8 (straight line, half-year, 2.5 to 50
years) is pinned here: tests/fixtures/pub946_2025_appendix_a.json, parsed by code from the IRS PDF on 4 Dec
2026 (its _source says how). The rows where the printed table differs from the formula are kept as printed
(books_tax.PRINTED), and this test proves that list is exactly the set of differences.

Then the year: three paths (MACRS without the special allowance, 100% special allowance, section 179) and
ADS, the mid-quarter test, the business start (the start-of-business D-item) moving the tax placed-in-service date, a same-year
disposal, a later-year disposal (Pub 946's own worked example), the exclusions, and the start-of-business D-item's answer through
books_decide. Invented books throughout. Standalone, no pytest, no network; every path temp.
"""
import json
import os
import sys
import tempfile
from datetime import date
from decimal import Decimal
from fractions import Fraction

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["CHIP_BOOKS_CONFIG"] = os.path.join(ROOT, "config", "books.example.yaml")
T = tempfile.mkdtemp(prefix="books_tax_")
CFG = os.path.join(T, "receipts.yaml")
open(CFG, "w").write("forward_from:\n  - owner@example.com\nreport_to: owner@example.com\n")
os.environ.update({"CHIP_RECEIPTS_DB": os.path.join(T, "r.db"), "CHIP_RECEIPTS_DIR": os.path.join(T, "out"),
                   "CHIP_RECEIPTS_FILES": os.path.join(T, "files"), "CHIP_RECEIPTS_CONFIG": CFG,
                   "CHIP_GOOGLE_DB": os.path.join(T, "google.db"), "CHIP_TRACE_LOG": os.path.join(T, "trace.log"),
                   "CHIP_HERD_DB": os.path.join(T, "herd.db")})

from skills import books as B  # noqa: E402
from skills import books_tax as TX  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        print(f"        {str(detail)[:900]}")
        FAILS.append(f"{name}: {str(detail)[:400]}")


print("Pub 946 (2025) Appendix A, every printed rate")
FIX = json.load(open(os.path.join(HERE, "fixtures", "pub946_2025_appendix_a.json")))
TABLES = {"A-1": ("HY", None), "A-2": ("MQ", 1), "A-3": ("MQ", 2), "A-4": ("MQ", 3), "A-5": ("MQ", 4)}


def rows():
    for t, (conv, q) in TABLES.items():
        for p, row in FIX[t].items():
            life = int(p)
            yield t, p, life, ("150DB" if life >= 15 else "200DB"), conv, q, row
    for p, row in FIX["A-8"].items():
        yield "A-8", p, Fraction(p), "SL", "HY", None, row


n = bad = 0
differs = set()
for t, p, life, method, conv, q, row in rows():
    want = [Fraction(Decimal(row[str(k)])) for k in range(1, len(row) + 1)]
    n += len(want)
    if TX.macrs_rates(life, method, conv, q) != want:
        bad += 1
        print(f"        {t} {p}-year differs")
    if TX.macrs_rates(life, method, conv, q, printed=False) != want:
        differs.add((method, conv, q, Fraction(life)))
check(f"all {n} printed rates equal the engine's (formula, or the row as printed)", n == 998 and bad == 0, (n, bad))
check("the printed exceptions are exactly the rows where the formula differs (nothing hidden)",
      differs == set(TX.PRINTED), (sorted(differs), sorted(TX.PRINTED)))
check("each printed exception still recovers 100%", all(sum(TX.macrs_rates(k[3], k[0], k[1], k[2])) == 100
                                                         for k in TX.PRINTED))
check("formula rows recover exactly 100%", all(sum(TX.macrs_rates(life, m, cv, q)) == 100
                                                for _, _, life, m, cv, q, _ in rows()))
r7 = TX.macrs_rates(7, "200DB", "HY")
check("7-year half-year: 14.29, 24.49, 17.49, 12.49, 8.93, 8.92, 8.93, 4.46",
      r7 == [Fraction(x) for x in "14.29 24.49 17.49 12.49 8.93 8.92 8.93 4.46".split()], r7)
check("ADS straight line, mid-quarter (formula; Tables A-9 to A-12 not pinned): 5-year Q4 = 2.5% then 20%",
      TX.macrs_rates(5, "SL", "MQ", 4)[:2] == [Fraction("2.5"), Fraction(20)])

print("the rule table")
R = TX.RULES
check("every rule names its source", all(v.get("source") for v in R.values()))
check("section 179 for 2026: $2,560,000, reduced above $4,090,000", R["s179"]["value"][2026] == (256_000_000,
                                                                                                409_000_000))
check("100% special allowance for property acquired after 19 Jan 2025", R["bonus"]["value"] == 100
      and R["bonus"]["acquired_after"] == date(2025, 1, 19))
check("mid-quarter over 40%", R["mid_quarter"]["value"] == Fraction(2, 5))
check("mileage 2026: 72.5 cents to 30 Jun, 76 from 1 Jul", [x[2] for x in R["mileage_2026"]["value"]] ==
      [Fraction("72.5"), Fraction(76)] and R["mileage_2026"]["value"][1][0] == date(2026, 7, 1))
check("start-up costs: $5,000, phased out above $50,000, 180 months", R["s195"]["value"] ==
      {"deduct": 500_000, "phaseout": 5_000_000, "months": 180})
check("hobby-loss presumption: 3 of 5 years", R["s183"]["value"] == (3, 5))
check("section 179 property: an agricultural fence yes (Pub 225), a general farm building no",
      TX.CLASSES["fence"][5] is True and TX.CLASSES["farm_building"][5] is False
      and all(TX.CLASSES[k][5] for k in TX.CLASSES if k != "farm_building"))
check("classes: fence 7/10, new farm equipment 5/10, trailer 5/6, farm building 20/25 (150% DB), single-purpose "
      "10/15, breeding cattle 5/7, breeding sheep 5/5",
      [(TX.CLASSES[k][1], TX.CLASSES[k][2]) for k in ("fence", "farm_equipment_new", "trailer", "farm_building",
                                                       "single_purpose", "breeding_cattle", "breeding_goats")]
      == [(7, 10), (5, 10), (5, 6), (20, 25), (10, 15), (5, 7), (5, 5)] and TX.CLASSES["farm_building"][3] == "150DB")

print("classes from the register")
K = lambda acct, name, tc=None: TX.classify({"acct": acct, "name": name, "tax_class": tc})[:2]  # noqa: E731
check("fence is a rule; an energizer is a judgment call", K(1600, "Example woven wire") == ("fence", "rule")
      and K(1600, "Example fence energizer") == ("fence", "judgment"))
check("a trailer is a rule (00.27); a UTV a judgment call", K(1710, "Example stock trailer") == ("trailer", "rule")
      and K(1710, "Example UTV") == ("farm_equipment_new", "judgment"))
check("a coop: single-purpose (judgment); another structure: farm building (judgment)",
      K(1620, "Example coop on skids") == ("single_purpose", "judgment")
      and K(1620, "Example hay shed") == ("farm_building", "judgment"))
check("a class recorded on the row wins", K(1700, "Example tractor", "MACRS 7-year used farm machinery and equipment")
      == ("farm_equipment_used", "recorded"))
check("no verified class for an unknown account", K(1520, "Example flock")[0] is None)

print("the year")
c = B.connect()
SRC = "test"
for a, nm, t in [(1500, "Breeding cattle", "Asset"), (1510, "Breeding sheep", "Asset"), (1600, "Fencing", "Asset"),
                 (1610, "Construction in progress", "Asset"), (1620, "Structures", "Asset"),
                 (1700, "Equipment", "Asset"), (1710, "Vehicles", "Asset"), (1720, "Prepaid contract", "Asset"),
                 (1890, "Accumulated depreciation", "Asset (contra)"), (3010, "Owner contributions", "Equity"),
                 (3900, "Accumulated deficit", "Equity")]:
    B.add_account(c, a, nm, t, "", source=SRC)
REG = []


def reg(name, acct, cost, ins, disposed=None, status="booked", pos=None):
    cur = c.execute("INSERT INTO ledger_assets (book, pos, name, acct, cost, in_service, life_years, disposed, "
                    "status, source, source_id) VALUES (2026,?,?,?,?,?,?,?,?,?,?)",
                    (pos or len(REG) + 1, name, acct, cost, ins, 7 if ins else None, disposed, status, SRC,
                     f"T{len(REG) + 1}"))
    REG.append(cur.lastrowid)
    return cur.lastrowid


fence = reg("Example woven wire fence", 1600, 700000, "2025-08-15")
mower = reg("Example mower (new)", 1700, 500000, "2026-03-10")
trail = reg("Example stock trailer", 1710, 1000000, "2025-11-20")
shed = reg("Example hay shed", 1620, 400000, "2026-11-05")
sheep = reg("Example breeding sheep", 1510, 300000, "2025-09-01", disposed="2026-06-15")
heif = reg("Example heifers", 1500, 600000, None)
cip = reg("Example lumber for a barn", 1610, 150000, None)
pend = c.execute("INSERT INTO ledger_assets (book, pos, name, status, source, source_id) VALUES "
                 "(2026, 100, 'Example tractor', 'pending', ?, 'P1')", (SRC,)).lastrowid
svc = reg("Example service contract", 1720, 90000, None)
c.commit()

v = TX.year_depreciation(c, 2026)
A = {i["reg"]: i for i in v["assets"]}
X = {x["reg"]: x["why"] for x in v["excluded"]}
check("blank business start = 1 Jan 2026, assumed", v["start"] == date(2026, 1, 1) and v["assumed"])
check("in use before the start = placed in service for tax at the start",
      A[fence]["pis"] == date(2026, 1, 1) and A[trail]["pis"] == date(2026, 1, 1) and A[mower]["pis"] == date(2026, 3, 10))
check("half-year: last quarter $4,000 of $26,000 (15.4%)", v["mq"][2026] == {"total": 2600000, "q4": 400000,
                                                                             "mq": False}, v["mq"])
check("(a) GDS: fence 14.29%, mower 20%, trailer 20%, shed 3.750%",
      (A[fence]["a"], A[mower]["a"], A[trail]["a"], A[shed]["a"]) == (100030, 100000, 200000, 15000),
      [(A[k]["a"]) for k in (fence, mower, trail, shed)])
check("(b) the 100% allowance takes the whole basis in the first year", v["totals"]["b"] == 2600000, v["totals"])
check("(c) section 179 on all but the shed (a building is not section 179 property): $22,000",
      v["totals"]["c179"] == 2200000 and A[shed]["c"] != A[shed]["basis"] and A[fence]["c"] == 700000, v["totals"])
check("(c) the bases left after section 179 decide its convention: the shed alone, all last quarter = mid-quarter "
      "Q4, 20-year 0.938%", v["mq_c"][2026] == {"total": 400000, "q4": 400000, "mq": True} and A[shed]["c"] == 3752
      and v["totals"]["c"] == 2203752 and v["totals"]["left_c"] == 400000 - 3752, (v["mq_c"], A[shed]["c"]))
txt = "\n".join(TX.depreciation_lines(c, 2026))
check("the text says why the shed is not expensed and its own convention under (c)",
      "[not section 179 property: a building]" in txt and "Under (c) the 2026 bases left after section 179 ($4,000.00, "
      "last quarter $4,000.00 = 100.0%) make it MID-QUARTER for them." in txt, txt)
check("ADS: fence 10-yr 5%, mower 10-yr 5%, trailer 6-yr 8.33%, shed 25-yr 2%",
      (A[fence]["ads_amt"], A[mower]["ads_amt"], A[trail]["ads_amt"], A[shed]["ads_amt"]) == (35000, 25000, 83300,
                                                                                               8000))
check("(a) leaves the rest for later years", v["totals"]["left_a"] == 2600000 - v["totals"]["a"])
check("sheep placed in service and disposed of in the same year: no depreciation, out of the mid-quarter test",
      sheep not in A and "disposed of in 2026: no depreciation" in X[sheep], X.get(sheep))
check("immature heifers wait until they can be bred", "can be bred" in X[heif])
check("construction in progress, a pending row and a service contract are not depreciated",
      "not placed in service" in X[cip] and "pending" in X[pend] and "not MACRS" in X[svc], X)

print("the mid-quarter convention")
big = reg("Example barn kit", 1620, 3000000, "2026-10-20")
c.commit()
v = TX.year_depreciation(c, 2026)
A = {i["reg"]: i for i in v["assets"]}
check("last quarter over 40% (shed + barn $34,000 of $56,000): mid-quarter for the year",
      v["mq"][2026]["mq"] and v["mq"][2026]["q4"] == 3400000, v["mq"])
check("each asset by its quarter: fence Q1 7-yr 25.00%, mower Q1 5-yr 35.00%, shed Q4 20-yr 0.938%",
      (A[fence]["a"], A[mower]["a"], A[shed]["a"], A[fence]["convention"]) == (175000, 175000, 3752, "MQ Q1"),
      [(A[k]["a"], A[k]["convention"]) for k in (fence, mower, shed)])
c.execute("DELETE FROM ledger_assets WHERE id=?", (big,))
c.commit()

print("the business start (the start-of-business D-item)")
TX.ensure_input(c)
c.commit()
check("the input is blank until answered", B.input_value(c, 2026, "business_start") is None)
d16, _ = B.add_decision(c, topic="Start of the business", question="When did the business begin?", rank=60,
                        status="waiting", source="test", source_id="item16")
c.commit()
check("a date outside 2025 to today is refused",
      B.decide(c, d16, answer="2024", business_start="2024-06", today=date(2026, 12, 4)).startswith("Not recorded"))
res = B.decide(c, d16, answer="Acme says the business began in October 2026", business_start="2026-10",
               today=date(2026, 12, 4))
check("his answer sets the input", res.startswith(f"D{d16} recorded") and
      B.input_value(c, 2026, "business_start") == "2026-10-01", res)
v = TX.year_depreciation(c, 2026)
A = {i["reg"]: i for i in v["assets"]}
check("a start in October: everything earlier is placed in service then; all last quarter = mid-quarter Q4 "
      "(fence 7-yr 3.57%)",
      not v["assumed"] and A[mower]["pis"] == date(2026, 10, 1) and v["mq"][2026]["mq"]
      and A[fence]["a"] == 24990 and A[fence]["convention"] == "MQ Q4", (A[fence]["a"], A[fence]["convention"]))

print("a business that began earlier: later years and a disposal (Pub 946 ch. 4's example)")
ex = reg("Example 5-year item", 1700, 1000000, "2023-12-02", disposed="2026-04-06")
c.execute("UPDATE ledger_inputs SET value='2023-01-01' WHERE book=2026 AND key='business_start'")
c.commit()
v = TX.year_depreciation(c, 2026)
A = {i["reg"]: i for i in v["assets"]}
check("Pub 946's example: 5-year, mid-quarter Q4 2023, disposed in April: 13.68% x 37.5% = $513",
      A[ex]["a"] == 51300 and A[ex]["year_n"] == 4 and A[ex]["c"] == 0, A[ex])
check("acquired before 20 Jan 2025: no 100% allowance on path (b), regular MACRS instead (the example's own terms)",
      A[ex]["b"] == 51300 and not A[ex]["bonus_ok"], A[ex])
check("2025's mid-quarter test is its own (fence Aug, sheep Sep, trailer Nov: $10,000 of $20,000 last quarter)",
      2025 in v["mq"] and v["mq"][2025]["total"] == 2000000 and v["mq"][2025]["q4"] == 1000000
      and v["mq"][2025]["mq"], v["mq"])
check("sheep placed in service in 2025, disposed June 2026: Q2 of a mid-quarter year 2 = 34.00% x 37.5%",
      A[sheep]["a"] == 38250 and A[sheep]["left_a"] == 0, A.get(sheep))
txt = "\n".join(TX.depreciation_lines(c, 2026))
check("the text: the start, both years' tests, the paths, the earlier-year note",
      f"Business start: 1 Jan 2023 (D{TX.START_D})" in txt and "Placed in service 2025:" in txt and "(a) MACRS GDS" in txt
      and "(b) and (c) took them in their first year" in txt and "Example breeding sheep" in txt, txt)

print("section 179 limit")
c.execute("UPDATE ledger_inputs SET value='2026-01-01' WHERE book=2026 AND key='business_start'")
huge = reg("Example combine", 1700, 410_000_000, "2026-02-01")
c.commit()
v = TX.year_depreciation(c, 2026)
placed = sum(i["basis"] for i in v["assets"] if i["year_n"] == 1 and i["s179"])
check("over $4,090,000 of section 179 property placed in service: the limit falls dollar for dollar",
      v["totals"]["c179"] == 256_000_000 - (placed - 409_000_000) and "capped" in v["s179_note"], (v["totals"], placed))
c.execute("DELETE FROM ledger_assets WHERE id=?", (huge,))
c.commit()

print("books_report tax, and the next book")
out = B.report(c, "tax", 2026)
check("books_report what=tax is the view", out.startswith("2026 tax depreciation - an estimate for Acme Tax")
      and "Not depreciated this year:" in out, out[:300])
B.post(c, 2026, type="Opening", date="2026-01-01", description="Opening", source=SRC, source_id="J1",
       lines=[{"acct": 1600, "debit": 700000, "basis": "Opening"}, {"acct": 3010, "credit": 700000, "basis": "Opening"}],
       funding="-")
B.post(c, 2027, type="Purchase", date="2027-01-05", description="Example wire", source=SRC, source_id="J27",
       lines=[{"acct": 1600, "debit": 10000}, {"acct": 3010, "credit": 10000}], funding="Cash")
c.commit()
check("the business start carries into the next book", B.input_value(c, 2027, "business_start") == "2026-01-01"
      and TX.business_start(c, 2027) == (date(2026, 1, 1), False))

print()
if FAILS:
    print(f"{len(FAILS)} FAILED:")
    for f in FAILS:
        print("  " + f)
    sys.exit(1)
print("all passed")
