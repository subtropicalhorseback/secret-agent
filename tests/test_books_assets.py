"""Books Build 3a (4 Dec 2026): the asset verb. books_decide `asset` sets a register row's in-service date,
life, tax class or cost, or disposes of it (sale, trade-in, death, loss). Corrections go to the earliest
unlocked book holding the row (later copies follow); the depreciation they move posts at once (earlier years
as an opening adjustment, this year as a true-up). A disposal posts in the book of its date like the sheep sale:
the asset out at net book value (Accrual only) and the proceeds as a sale. A corrected capital receipt keeps
its register row (and his dates) instead of a second row.

Invented books throughout: every asset, amount and date is made up. Standalone, no pytest, no network;
every path temp. Exits non-zero on failure.
"""
import os
import sys
import tempfile
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["CHIP_BOOKS_CONFIG"] = os.path.join(ROOT, "config", "books.example.yaml")
T = tempfile.mkdtemp(prefix="books_assets_")
CFG = os.path.join(T, "receipts.yaml")
open(CFG, "w").write("forward_from:\n  - owner@example.com\nreport_to: owner@example.com\n")
os.environ.update({"CHIP_RECEIPTS_DB": os.path.join(T, "r.db"), "CHIP_RECEIPTS_DIR": os.path.join(T, "out"),
                   "CHIP_RECEIPTS_FILES": os.path.join(T, "files"), "CHIP_RECEIPTS_CONFIG": CFG,
                   "CHIP_GOOGLE_DB": os.path.join(T, "google.db"), "CHIP_TRACE_LOG": os.path.join(T, "trace.log"),
                   "CHIP_HERD_DB": os.path.join(T, "herd.db")})

import chip_config  # noqa: E402
from skills import books as B  # noqa: E402
from skills import books_statements as S  # noqa: E402
from skills import receipts as R  # noqa: E402
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import books_import as BI  # noqa: E402

FAILS = []
ADMIN = chip_config.ADMIN_PHONE
R.WRITES_OK = lambda: True
B.CLASSIFY = lambda r: {"acct": 1700, "name": "Example saw", "parts": []}


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        print(f"        {str(detail)[:600]}")
        FAILS.append(f"{name}: {str(detail)[:400]}")


def L(acct, dr=0, cr=0, basis="Both"):
    return {"acct": acct, "debit": dr, "credit": cr, "basis": basis}


c = B.connect()
SRC = "RANCH_Books_2026.xlsx"
for a, n, t, sf in [(1010, "Checks not yet deposited", "Asset", ""), (1500, "Breeding cattle", "Asset", ""),
                    (1600, "Fencing", "Asset", ""), (1700, "Equipment", "Asset", ""),
                    (1710, "Vehicles & trailers", "Asset", ""), (1720, "Prepaid service contract", "Asset", ""),
                    (1890, "Accumulated depreciation", "Asset (contra)", ""), (3010, "Owner contributions", "Equity", ""),
                    (3020, "Owner draws", "Equity", ""), (3900, "Accumulated deficit", "Equity", ""),
                    (4010, "Livestock sales", "Revenue", "Sch F line 2 and/or Form 4797 - Acme Tax to split"),
                    (5010, "Feed", "Expense", "Sch F line 16"), (5110, "Depreciation", "Expense", "Sch F line 14"),
                    (6900, "Carrying value of breeding livestock sold", "Expense", "Form 4797 - Acme Tax")]:
    B.add_account(c, a, n, t, sf, source=SRC)
for key, label, value, pos in [("reporting_date", "Reporting date", "2026-11-30", 4),
                               ("life_equipment", "Useful life - equipment", "7", 6),
                               ("life_fencing", "Useful life - fencing", "15", 7)]:
    c.execute("INSERT INTO ledger_inputs (book, key, label, value, kind, pos, source) VALUES (2026,?,?,?,'input',?,?)",
              (key, label, value, pos, SRC))
B.post(c, 2026, type="Opening", date="2026-01-01", description="Opening", source="test", source_id="J1",
       lines=[L(1710, 840000, basis="Opening"), L(1500, 200000, basis="Opening"), L(1720, 120000, basis="Opening"),
              L(3010, cr=1160000, basis="Opening")])
B.post(c, 2026, type="Purchase", date="2026-03-01", description="Fence", source="test", source_id="J2",
       lines=[L(1600, 150000), L(3010, cr=150000)])
B.post(c, 2026, type="Purchase", date="2026-06-01", description="Welder", source="test", source_id="J3",
       lines=[L(1700, 70000), L(3010, cr=70000)])
REG = {}
for k, (n, a, cost, ins, life) in enumerate([("Example stock trailer", 1710, 840000, None, None),
                                             ("Example heifer", 1500, 200000, None, None),
                                             ("Example service contract", 1720, 120000, None, None),
                                             ("Example fence", 1600, 150000, "2026-03-01", 15),
                                             ("Example welder", 1700, 70000, "2026-06-01", 7)], 1):
    cur = c.execute("INSERT INTO ledger_assets (book, pos, name, acct, cost, in_service, life_years, status, source, "
                    "source_id) VALUES (2026,?,?,?,?,?,?,'booked','test',?)", (k, n, a, cost, ins, life, f"A{k}"))
    REG[n.split()[-1]] = cur.lastrowid
c.commit()
B.month_end(c, date(2026, 11, 30))
TODAY = date(2026, 12, 5)


def row(rid):
    return dict(c.execute("SELECT * FROM ledger_assets WHERE id=?", (rid,)).fetchone())


def entry_lines(source_id):
    e = c.execute("SELECT * FROM ledger_entries WHERE source='decision' AND source_id=?", (source_id,)).fetchone()
    return (dict(e) if e else None), ([(x["acct"], x["debit"], x["credit"], x["basis"]) for x in c.execute(
        "SELECT * FROM ledger_lines WHERE entry=? ORDER BY pos", (e["id"],))] if e else [])


def decide_words(answer, asset, entry=None, today=TODAY, topic="Asset change"):
    return B.run("books_decide", {"topic": topic, "answer": answer, "asset": asset, "entry": entry}, sender=ADMIN,
                 today=today)


print("a capital receipt corrected later keeps its register row and his dates")
c.execute("INSERT INTO receipts (mode, n, source, source_id, status, date, vendor, total_cents, card, line, items, "
          "note, created, kind) VALUES ('2026', 1, 'email', 'gmail:saw', 'logged', '2026-10-02', 'Example Saw Shop', "
          "150000, '4242', '14', 'SAW', '', '2026-10-02T10:00:00', 'purchase')")
c.commit()
KEY = "email:gmail:saw"
B.sync_receipts(c, keys={KEY}, today=TODAY)
saw = c.execute("SELECT * FROM ledger_assets WHERE source='receipt'").fetchone()
check("posted with a register row: in service on the receipt date (assumed), marked as the receipt's",
      saw and saw["in_service"] == "2026-10-02" and saw["in_service_by"] == "receipt", saw and dict(saw))
r = decide_words("the saw went into use on the 20th", [{"reg": saw["id"], "in_service": "2026-10-20"}])
check("his in-service date is his (in_service_by = the D-item)", row(saw["id"])["in_service"] == "2026-10-20"
      and row(saw["id"])["in_service_by"].startswith("D") and r.startswith("D"), r)
B.month_end(c, date(2026, 11, 30))
c.execute("UPDATE receipts SET total_cents=140000 WHERE source_id='gmail:saw'")
c.commit()
said, _ = B.sync_receipts(c, keys={KEY}, today=TODAY)
rows = [dict(x) for x in c.execute("SELECT id, status, cost, in_service FROM ledger_assets WHERE source='receipt'")]
check("the total corrected after depreciation started: the same row takes the new cost, his date stays, no second "
      "row, no second confirm D-item, and the books still tie",
      rows == [{"id": saw["id"], "status": "booked", "cost": 140000, "in_service": "2026-10-20"}]
      and c.execute("SELECT count(*) FROM ledger_decisions WHERE source='receipt-capital'").fetchone()[0] == 1
      and not B.depreciation_tie(c, 2026, "2026-11-30"), (rows, said, B.depreciation_tie(c, 2026, "2026-11-30")))

print("in service and life")
b0 = B.bridge_2025(c)["residual"]
r = decide_words("in service the day I bought it, 11 Aug 2025", [{"reg": REG["trailer"], "in_service": "2025-08-11"}])
t = row(REG["trailer"])
d1 = int(r.split()[0][1:])
e, lns = entry_lines(f"D{d1}.asset1")
check("his in-service date: the life comes from his policy (7 years), the row says who set it",
      t["in_service"] == "2025-08-11" and t["life_years"] == 7 and t["in_service_by"] == f"D{d1}", (r, t))
check("2025's four months ($400.00) post at once as an opening adjustment: Dr 3900 / Cr 1890, dated 1 Jan",
      e and e["type"] == "Opening" and e["date"] == "2026-01-01"
      and lns == [(3900, 40000, 0, "Opening"), (1890, 0, 40000, "Opening")], (e, lns))
check("2026 through 30 Nov ($1,100.00) is trued up at once, and the books tie",
      not B.depreciation_tie(c, 2026, "2026-11-30") and "depreciation true-up" in r, (r, B.depreciation_tie(c, 2026,
                                                                                                         "2026-11-30")))
check("the 2025 bridge's residual doesn't move (the opening deficit and the register's prior depreciation move "
      "together)", B.bridge_2025(c)["residual"] == b0, (b0, B.bridge_2025(c)["residual"]))
r = decide_words("make it a 10-year life", [{"reg": REG["trailer"], "life_years": 10}])
d2 = int(r.split()[0][1:])
e, lns = entry_lines(f"D{d2}.asset1")
check("a longer life: 2025 comes back by $120.00 (Dr 1890 / Cr 3900) and 2026 is trued up; still ties",
      lns == [(1890, 12000, 0, "Opening"), (3900, 0, 12000, "Opening")] and not B.depreciation_tie(c, 2026, "2026-11-30"),
      (r, lns))
r = decide_words("the service contract started 9 Dec 2025", [{"reg": REG["contract"], "in_service": "2025-12-09"}])
check("no life policy for the account: refused, asking for the life", r.startswith("Not recorded") and "life" in r
      and row(REG["contract"])["in_service"] is None, r)
r = decide_words("tax class", [{"reg": REG["trailer"], "tax_class": "MACRS 5-year trailer (example)"}])
check("a tax class alone: recorded on the row, nothing posted, his dates untouched",
      row(REG["trailer"])["tax_class"] == "MACRS 5-year trailer (example)" and "J" not in r.split("\n")[0]
      and row(REG["trailer"])["in_service_by"] == f"D{d2}", r)
r = decide_words("in service next week", [{"reg": REG["trailer"], "in_service": "2026-12-12"}])
check("a date after today is refused", r.startswith("Not recorded"), r)
r = decide_words("it really cost 8,500", [{"reg": REG["trailer"], "cost": 8500}])
check("a cost change with no entry moving the difference is refused", r.startswith("Not recorded")
      and "$100.00" in r and row(REG["trailer"])["cost"] == 840000, r)
r = decide_words("it really cost 8,500; I paid the extra 100", [{"reg": REG["trailer"], "cost": 8500}],
                 entry={"description": "Trailer cost correction", "type": "Purchase", "funding": "Cash",
                        "lines": [{"acct": 1710, "debit": 100}, {"acct": 3010, "credit": 100}]})
check("with the entry: the row's cost follows, 2025's share of the change posts as an opening adjustment; ties",
      row(REG["trailer"])["cost"] == 850000 and not B.depreciation_tie(c, 2026, "2026-11-30") and "J" in r, r)
r2 = decide_words("it really cost 8,500; I paid the extra 100", [{"reg": REG["trailer"], "cost": 8500}],
                  entry={"description": "Trailer cost correction", "type": "Purchase", "funding": "Cash",
                         "lines": [{"acct": 1710, "debit": 100}, {"acct": 3010, "credit": 100}]})
check("the same request twice posts once", r2.startswith("Already recorded"), r2)

print("disposals")
r = decide_words("sold the trailer on the 3rd for 9,000, check", [{"reg": REG["trailer"], "disposed": "2026-12-03",
                                                                   "how": "sale", "proceeds": 9000}])
d3 = int(r.split()[0][1:])
t = row(REG["trailer"])
dep = B.depreciation(t, 2026, date(2026, 12, 3))
e, lns = entry_lines(f"D{d3}.dispose1")
e2, lns2 = entry_lines(f"D{d3}.proceeds1")
nbv = 850000 - dep["acc_end"]
check("the sale: the trailer comes off at net book value (Dr 1890 depreciation through December, Dr 6910 the "
      "rest, Cr 1710 cost, Accrual only), dated the sale",
      e and e["date"] == "2026-12-03" and lns == [(1890, dep["acc_end"], 0, "Accrual only"),
                                                 (6910, nbv, 0, "Accrual only"), (1710, 0, 850000, "Accrual only")]
      and t["disposed"] == "2026-12-03", (r, lns, dep))
check("the proceeds: Dr 1010 / Cr 4810 (a Form 4797 account, made for it), gain or loss said",
      lns2 == [(1010, 900000, 0, "Both"), (4810, 0, 900000, "Both")]
      and B.accounts(c)[4810]["schedf"].startswith("Form 4797") and B.money(900000 - nbv) in r, (r, lns2))
cv = B.cash_view(c, 2026)
inc = B.income_statement(c, 2026)
check("the Schedule F view leaves both out; the GAAP income statement has them",
      all(a not in (4810, 6910) for a, *_ in cv["revenue"]) and all(x[1] != 6910 for x in cv["expense"])
      and any(a == 4810 and g == 900000 for a, _, g, _ in inc["revenue"]), (cv["revenue"], inc["revenue"]))
check("sold after the reporting date (30 Nov): still held at 30 Nov, the books tie",
      not B.depreciation_tie(c, 2026, "2026-11-30") and B.depreciation(t, 2026, date(2026, 11, 30))["nbv"] > 0)
cf = S.build(c, ["cash_flow"], "2026-12-01", "2026-12-31", today=date(2027, 1, 2))["statements"][0]
check("December's cash flows tie, the sale as 'Assets sold'", cf["tie"] and cf["sources"].get("Assets sold") == 900000,
      cf["sources"])
n, probs = BI.prove_workbook(B.write_workbook(c, 2026), os.path.join(T, "proof_nov"))
check(f"the workbook, reporting date 30 Nov with a December sale: LibreOffice = code ({n} formulas)", not probs,
      probs[:5])
r = decide_words("the heifer died on the 4th", [{"reg": REG["heifer"], "disposed": "2026-12-04", "how": "death"}])
d4 = int(r.split()[0][1:])
e, lns = entry_lines(f"D{d4}.dispose1")
check("a death: no depreciation yet, so the whole cost to 6900 (as the sheep sale), no proceeds entry",
      lns == [(6900, 200000, 0, "Accrual only"), (1500, 0, 200000, "Accrual only")]
      and entry_lines(f"D{d4}.proceeds1")[0] is None, (r, lns))
r = decide_words("sold it again", [{"reg": REG["trailer"], "disposed": "2026-12-04", "proceeds": 1}])
check("an asset already disposed of is refused", r.startswith("Not recorded") and "disposed" in r, r)
me = B.month_end(c, date(2026, 12, 31))
check("December's month end: depreciation to the sale month, 1890 for the trailer back to zero; ties",
      not me["problems"] and B.verify(c) == [], me)

print("across the year roll")
said, _ = B.year_roll(c, date(2027, 1, 1))
copy = {x["name"]: dict(x) for x in c.execute("SELECT * FROM ledger_assets WHERE book=2027")}
check("2027 opens; the disposed trailer and heifer stay behind", "Example welder" in copy
      and "Example stock trailer" not in copy and "Example heifer" not in copy, sorted(copy))
r = decide_words("traded the welder in on 10 Feb for 300 off the new one",
                 [{"reg": REG["welder"], "disposed": "2027-02-10", "how": "trade-in", "proceeds": 300,
                   "proceeds_acct": 1700}], today=date(2027, 2, 15))
d5 = int(r.split()[0][1:])
e2, lns2 = entry_lines(f"D{d5}.proceeds1")
check("a 2027 disposal of a 2026 row lands on the 2027 copy; the 2026 row is untouched; the trade-in allowance "
      "goes to the new asset's account",
      row(copy["Example welder"]["id"])["disposed"] == "2027-02-10" and row(REG["welder"])["disposed"] is None
      and e2 and e2["book"] == 2027 and lns2[0][:3] == (1700, 30000, 0), (r, lns2))
B.carry_all(c)
check("and a later carry-forward doesn't undo it (the 2027 copy's own date stays)",
      row(copy["Example welder"]["id"])["disposed"] == "2027-02-10")
r = decide_words("the fence went in a month later than I said", [{"reg": copy["Example fence"]["id"],
                                                                  "in_service": "2026-04-01"}], today=date(2027, 1, 20))
check("a correction named by the 2027 copy is made on the 2026 row (still open), and the copy follows; both tie",
      row(REG["fence"])["in_service"] == "2026-04-01" and row(copy["Example fence"]["id"])["in_service"] == "2026-04-01"
      and not B.depreciation_tie(c, 2026, "2026-12-31") and B._carried(c, 2027) == B.closing(c, 2026)[0], r)
c.execute("SAVEPOINT t")
B.lock_book(c, 2026, "test")
c.execute("RELEASE t")
c.commit()
r = decide_words("the fence life is 20", [{"reg": REG["fence"], "life_years": 20}], today=date(2027, 3, 20))
check("with 2026 locked, a correction goes to the 2027 copy and 2026 stays as filed",
      row(copy["Example fence"]["id"])["life_years"] == 20 and row(REG["fence"])["life_years"] == 15, r)
r = decide_words("trailer in service a week later", [{"reg": REG["trailer"], "in_service": "2025-08-18"}],
                 today=date(2027, 3, 20))
check("a row held only in a locked book can't be corrected", r.startswith("Not recorded") and "locked" in r, r)
check("every entry balances", not B.verify(c), B.verify(c))
B.month_end(c, date(2027, 2, 28))
n, probs = BI.prove_workbook(B.write_workbook(c, 2027), os.path.join(T, "proof27"))
check(f"the 2027 workbook: LibreOffice = code ({n} formulas)", not probs, probs[:5])

print("a life with no in-service date says so")
cur = c.execute("INSERT INTO ledger_assets (book, pos, name, acct, cost, status, source, source_id) VALUES "
                "(2027, 950, 'Example prepaid contract', 1720, 120000, 'booked', 'test', 'X1')")
c.commit()
r = B.record(c, answer="spread it over 5 years", topic="Example contract", today=date(2027, 3, 20),
             asset=[{"reg": cur.lastrowid, "life_years": 5}])
check("the life is set and the reply says nothing depreciates until an in-service date is given",
      "life_years blank -> 5" in r and "no in-service date yet" in r, r)

print()
if FAILS:
    print("FAILED:")
    for f in FAILS:
        print("  " + f)
    sys.exit(1)
print("all checks passed")
