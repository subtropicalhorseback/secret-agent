"""Ranch books (4 Dec 2026): Chip's double-entry record, imported once from the admin's workbook
and Ambrook's 2025 export, a workbook generated from it in his layout, periods, and decisions
asked and answered through Chip.

Invented books throughout (a 2026 workbook in his layout, an Ambrook-shaped 2025 export, a herd
book): the account numbers are his chart's structure, every name, amount and vendor is made up.
Standalone, no pytest, no network; every path temp. Exits non-zero on failure.
The LibreOffice recalculation checks run when soffice is installed and are skipped otherwise.
"""
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import date, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests", "fixtures"))
import books_env  # noqa: E402,F401  (the invented books config, before any skills import)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
T = tempfile.mkdtemp(prefix="books_")
CFG = os.path.join(T, "receipts.yaml")
open(CFG, "w").write("forward_from:\n  - owner@example.com\n")


def use(name):
    """Point the receipts DB and folders at one temp set (A: the fixture's maker, B: the import)."""
    os.environ.update({"CHIP_RECEIPTS_DB": os.path.join(T, name, "r.db"),
                       "CHIP_RECEIPTS_DIR": os.path.join(T, name, "out"),
                       "CHIP_RECEIPTS_FILES": os.path.join(T, name, "files")})


os.environ.update({"CHIP_RECEIPTS_CONFIG": CFG, "CHIP_HERD_DB": os.path.join(T, "herd.db"),
                   "CHIP_GOOGLE_DB": os.path.join(T, "google.db"), "CHIP_TRACE_LOG": os.path.join(T, "trace.log")})
use("A")

import openpyxl  # noqa: E402

import books_import as BI  # noqa: E402
import chip_config  # noqa: E402
from skills import books as B  # noqa: E402
from skills import receipts as R  # noqa: E402

FAILS = []
ADMIN = chip_config.ADMIN_PHONE
OTHER = next(p for p in chip_config.USERS_FULL if p != ADMIN)
SOFFICE = shutil.which("soffice")


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        print(f"        {str(detail)[:600]}")
        FAILS.append(f"{name}: {str(detail)[:400]}")


# ─── an invented 2026 workbook, in the shape the importer reads ──────────────
CHART = [(1010, "Bank", "Asset", ""), (1100, "Feed on hand", "Asset", ""), (1500, "Breeding cattle", "Asset", ""),
         (1510, "Breeding sheep", "Asset", ""), (1520, "Laying flock", "Asset", ""), (1600, "Fencing", "Asset", ""),
         (1610, "Buildings", "Asset", ""), (1620, "Structures", "Asset", ""), (1700, "Equipment", "Asset", ""),
         (1890, "Accumulated depreciation", "Asset (contra)", ""), (1900, "Suspense", "Asset", ""),
         (2100, "Card payable", "Liability", ""), (2200, "Accrued", "Liability", ""),
         (3010, "Owner contributions", "Equity", ""), (3020, "Owner draws", "Equity", ""),
         (3900, "Accumulated deficit", "Equity", ""), (4010, "Livestock sales", "Revenue", "Sch F line 2"),
         (5010, "Feed", "Expense", "Sch F line 16"), (5020, "Fertilizer", "Expense", "Sch F line 19"),
         (5030, "Vet", "Expense", "Sch F line 31"), (5040, "Supplies", "Expense", "Sch F line 28"),
         (5050, "Repairs", "Expense", "Sch F line 25"), (5060, "Advertising", "Expense", "Sch F line 32 (other)"),
         (5070, "Other A", "Expense", "Sch F line 32 (other)"), (5080, "Bank charges", "Expense",
                                                                  "Sch F line 32 (other)"),
         (5090, "Office", "Expense", "Sch F line 32 (other)"), (5100, "Car and truck", "Expense", "Sch F line 10"),
         (5110, "Depreciation", "Expense", "Sch F line 14"), (5120, "Custom hire", "Expense", "Sch F line 13"),
         (5140, "Interest", "Expense", "Sch F line 21"), (6900, "Cost of livestock sold", "Expense", "Form 4797")]


def L(acct, dr=0, cr=0, basis="Both"):
    return {"acct": acct, "debit": dr, "credit": cr, "basis": basis}


def E(j, d, type_, desc, funding, lines, ref=""):
    return {"j": j, "date": d, "type": type_, "ref": ref or f"Cat #{j}", "funding": funding, "description": desc,
            "notes": "", "lines": lines}


O = "Opening"
ENTRIES = [
    E(1, "2026-01-01", "Opening", "Opening balances 1/1/2026", "Prior-period assets",
      [L(1700, 240000, 0, O), L(1510, 40000, 0, O), L(3900, 30000, 0, O), L(1890, 0, 24000, O),
       L(3010, 0, 286000, O)]),
    E(2, "2026-02-10", "Purchase", "Acme Fuel - fuel", "Card ...0001", [L(5100, 12000), L(3010, 0, 12000)]),
    E(3, "2026-03-15", "Purchase", "Example Cattle Co - three heifers", "Checking ...0002",
      [L(1500, 300000), L(3010, 0, 300000)]),
    E(4, "2026-05-20", "Sale", "Example Sale Barn - sheep sale", "Checking ...0002",
      [L(1010, 50000), L(4010, 0, 50000), L(6900, 40000, 0, "Accrual only"), L(1510, 0, 40000, "Accrual only")]),
    E(5, "2026-08-01", "Purchase", "Acme Hardware - fence supplies", "Cash", [L(5040, 8000), L(3010, 0, 8000)]),
    E(6, None, "Purchase", "Example Gate Co - gate repair", "Not shown / method unknown",
      [L(5050, 9000), L(3010, 0, 9000)]),
    E(7, "2026-10-31", "Adjustment", "Depreciation through 10/31/26", "-",
      [L(5110, 40000, 0, "Accrual only"), L(1890, 0, 40000, "Accrual only")]),
    E(8, "2026-09-05", "Purchase", "Mileage deduction (cash view)", "Mileage (cash view only)",
      [L(5100, 5000, 0, "Cash only"), L(3010, 0, 5000, "Cash only")]),
]
FUNDING = ["Card ...0001", "Checking ...0002", "Cash", "Mileage (cash view only)", "Not shown / method unknown",
           "Card ...0003", "Venmo", "Source 8", "Source 9", "Source 10"]
INPUT_VALUES = {"reporting_date": "2026-10-31", "cap_threshold": "1000", "life_equipment": "5",
                "life_fencing": "15", "life_structures": "10", "life_goats": "5", "miles": "100",
                "mileage_rate": "0.5", "mileage_deduction": "50", "amazon_balance_prior": None, "lot_price": "1000",
                "lot_steers": "0", "lot_heifers": "3"}
HERD = [("71", "Female", "Breeding herd", 100000), ("72", "Male", "Breeding herd", 100000),
        ("73", "Female", "Breeding herd", 100000), ("74", "Male", "Personal", None),
        ("75", "Female", "Personal", None), ("76", "Male", "Personal", None), ("77", "Female", "Personal", None)]
WBD = {
    "chart": CHART, "entries": ENTRIES,
    "assets": [{"row": 5, "name": "Example welder", "acct": 1700, "cost": 240000, "in_service": "2025-06-10",
                "life_years": 5.0, "disposed": None, "tax_note": "", "notes": ""}],
    "pending": [{"row": 8, "name": "Example tractor", "notes": "Pending"}],
    "herd": [{"tag": t, "sex": s, "class": k, "arrived": "2026-03-15", "cost": cost, "origin": "Example Cattle Co",
              "notes": ""} for t, s, k, cost in HERD],
    "inputs": [(k, f"Input {k}", v, r) for r, k in BI.INPUT_KEYS.items() for v in [INPUT_VALUES[k]]],
    "policies": ["Items under the threshold are expensed.", "Example policy two."],
    "adjustments": [(k, f"Adjustment {k}", None, "", r) for r, k in BI.ADJ_KEYS.items()],
    "funding": [(f, None, "", r) for r, f in enumerate(FUNDING, 4)],
    "memo": [("Breeding heifers bought in 2026 (capital)", "3000", "", 23), ("Example memo", None, "", 24)],
}

print("the ledger: posting, bases, periods, depreciation")
cA = B.connect()
BI.import_workbook(cA, WBD)
for k, (item, status) in enumerate((("Example open item", "open"), ("Example question for Acme", "waiting")), 1):
    B.add_decision(cA, topic=item, question="Need the statement.", book=2026, status=status, source="fixture",
                   source_id=f"item{k}")
cA.commit()
check("every entry balances; every line is on a chart account", B.verify(cA) == [], B.verify(cA))
try:
    B.post(cA, 2026, type="Purchase", lines=[L(5010, 100), L(3010, 0, 99)], source="t", source_id="x")
    unbalanced = "posted"
except B.Unbalanced as e:
    unbalanced = str(e)
check("an unbalanced entry is refused", unbalanced == "debits $1.00 do not equal credits $0.99", unbalanced)
try:
    B.add_account(cA, 1999, "Example", "Revenue")
    rng = "added"
except ValueError as e:
    rng = str(e)
check("an account number outside its type's range is refused", rng != "added", rng)
before = cA.execute("SELECT count(*) FROM ledger_entries").fetchone()[0]
_, new = B.post(cA, 2026, type="Purchase", lines=[L(5010, 100), L(3010, 0, 100)], source=BI.SRC_WB,
                source_id="J2")
check("posting is idempotent by source: the same source id again adds nothing",
      new is False and cA.execute("SELECT count(*) FROM ledger_entries").fetchone()[0] == before)
inc = B.income_statement(cA, 2026)
check("GAAP net leaves out cash-only lines; the cash view leaves out accrual-only lines and depreciation",
      inc["net"] == (-59000, 16000), inc["net"])
h1 = B.income_statement(cA, start="2026-01-01", end="2026-06-30")
check("a half-year P&L takes the entries dated in it; an undated entry only in a whole-year period",
      h1["net"] == (-2000, 38000)
      and B.undated_outside(cA, start="2026-01-01", end="2026-06-30") == [(2026, 6, "Example Gate Co - gate repair",
                                                                         9000)]
      and B.undated_outside(cA, start="2026-01-01", end="2026-12-31") == [], h1["net"])
bs = B.balance_sheet(cA, 2026)
check("the balance sheet balances (assets $5,260.00)", bs["balanced"] and bs["total_assets"] == 526000,
      (bs["total_assets"], bs["balanced"]))
mar = {a: v for a, _n, v in B.balance_sheet(cA, 2026, as_of="2026-03-31")["assets"]}
check("as of a date, later entries are not in it", mar.get(1500) == 300000 and not mar.get(1010), mar)
reg = B.register(cA, 2026)
check("depreciation follows the workbook: monthly from the month after in-service, to the reporting date",
      (reg[0]["acc_prior"], reg[0]["acc_end"], reg[0]["year"], reg[0]["nbv"]) == (24000, 64000, 40000, 176000)
      and reg[1]["status"] == "pending", [(a["name"], a.get("acc_end"), a.get("year")) for a in reg])
fu = B.funding(cA, 2026)
check("owner contributions by funding source, listed sources first",
      dict(fu["rows"])["Checking ...0002"] == 300000 and fu["total"] == 334000 and fu["other"] == 0, fu)
txt = B.report(cA, "pnl", 2026, start="2026-01-01", end="2026-06-30")
check("the P&L text names its period and the undated entry it leaves out",
      txt.startswith("Profit and loss, 1 Jan 2026 to 30 Jun 2026, GAAP accrual:") and "Net: -$20.00" in txt
      and "(Not in this period: 2026 J6 Example Gate Co - gate repair ($90.00) has no date.)" in txt
      and "(Cash view net: $380.00.)" in txt, txt)
check("the cash (Schedule F) view by line", "Line 10 Car and truck: $170.00" in B.report(cA, "schedule_f", 2026),
      B.report(cA, "schedule_f", 2026))

print("the generated workbook")
pA = B.write_workbook(cA, 2026)
check("the workbook goes in the year folder", pA == os.path.join(T, "A", "out", "2026", "RANCH_Books_2026.xlsx"), pA)
if SOFFICE:
    n, probs = BI.prove_workbook(pA, os.path.join(T, "proofA"))
    check("LibreOffice recalculates every formula to code's own figure", n > 100 and not probs, (n, probs[:5]))
    import re  # noqa: E402
    import zipfile  # noqa: E402
    bad = os.path.join(T, "planted", "RANCH_Books_2026.xlsx")
    os.makedirs(os.path.dirname(bad))
    with zipfile.ZipFile(pA) as zi, zipfile.ZipFile(bad, "w", zipfile.ZIP_DEFLATED) as zo:
        sheets = sorted(n_ for n_ in zi.namelist() if n_.startswith("xl/worksheets/sheet"))
        target = next(n_ for n_ in sheets if re.search(rb"<f>[^<]*SUMIFS[^<]*</f><v>-?[1-9]", zi.read(n_)))
        for n_ in zi.namelist():
            data = zi.read(n_)
            if n_ == target:      # one cached figure off by $1.00: the proof must see it
                data = re.sub(rb"(<f>[^<]*SUMIFS[^<]*</f><v>)(-?[0-9.]+)",
                              lambda m_: m_.group(1) + str(float(m_.group(2)) + 1).encode(), data, count=1)
            zo.writestr(n_, data)
    n2, probs2 = BI.prove_workbook(bad, os.path.join(T, "proofBad"))
    check("...and a planted wrong figure is caught (the recalculation is real)", len(probs2) == 1, (n2, probs2[:3]))
else:
    print("  SKIP  LibreOffice recalculation (soffice not installed)")

# the workbook's shape: values only (as Excel saved it), open items numbered 1, 2 ...
SRC = os.path.join(T, "syncthing_receipts")
os.makedirs(os.path.join(SRC, "unsorted"))
wb = openpyxl.load_workbook(pA, data_only=True)
ws = wb["Open items"]
for r in range(4, ws.max_row + 1):
    v = ws.cell(r, 1).value
    if isinstance(v, str) and v.startswith("D") and v[1:].isdigit():
        ws.cell(r, 1).value = int(v[1:])
wb.save(os.path.join(SRC, BI.WB_NAME))

# an Ambrook-shaped 2025 export
COLS = ["ID", "Root Transaction ID", "Account", "Date", "Description", "Root Description", "Category Tag", "Amount",
        "Split Amount", "Root Transaction Amount", "Ledger Entry Type", "Enterprise Tag", "Schedule F Box",
        "Customer / Vendor", "Attachments"]
D25 = lambda m, d: datetime(2025, m, d)  # noqa: E731
AMB = [("a1", "a1", "Cash on Hand", D25(3, 5), "hay", "hay", "Hay", -400, None, -400, "Expense", "Pigs", 16,
        "Example Hay Barn", None),
       ("a2", "a2", "Cash on Hand", D25(4, 10), "vet and supplies", "vet and supplies", None, -150, None, -150,
        "Expense", None, None, "Example Vet Clinic", None),
       ("a2", "a2", "Cash on Hand", D25(4, 10), "vet", "vet and supplies", "Veterinary", -150, -100, -150, "Expense",
        "Pigs", 31, "Example Vet Clinic", None),
       ("a2", "a2", "Cash on Hand", D25(4, 10), "wire", "vet and supplies", "Farm Supplies", -150, -50, -150,
        "Expense", "Pigs", 28, "Example Vet Clinic", None),
       ("a3", "a3", "Cash on Hand", D25(5, 1), "draw", "draw", "Owner's Draw", -20, None, -20, "Expense", None, None,
        "", None),
       ("a4", "a4", "Cash on Hand", D25(6, 1), "belt", "belt", "Product Sales", 60, None, 60, "Income",
        "Woodworking", None, "Example Buyer", None),
       ("a5", "a5", "Owner Equity", D25(1, 2), "funding", "funding", "Equity Transfer", 1000, None, 1000, "Transfer",
        None, None, "", None),
       ("a6", "a6", "Cash on Hand", D25(7, 1), "move", "move", "Asset Transfer", -300, None, -300, "Transfer", None,
        None, "", None),
       ("a7", "a6", "Owner Equity", D25(7, 1), "move", "move", "Asset Transfer", 300, None, -300, "Transfer", None,
        None, "", None)]


def xlsx(name, rows):
    w = openpyxl.Workbook()
    for r in rows:
        w.active.append(list(r))
    w.save(os.path.join(SRC, name))


xlsx(BI.AMBROOK["tx"], [COLS] + AMB)
xlsx(BI.AMBROOK["pl"], [["Account"] + [None] * 11, ["Net Income"] + [None] * 10 + [-510.0]])
xlsx(BI.AMBROOK["sf"], [["Box 16: Feed"], ["hay", None, 400.0], ["Total", None, 400.0],
                        ["Box 31: Veterinary"], ["vet", None, 100.0], ["Total", None, 100.0],
                        ["Box 28: Supplies"], ["wire", None, 50.0], ["Total", None, 50.0]])
for k, fn in enumerate(("10Feb26 Acme Fuel.pdf", "02Aug26 Acme Hardware.pdf", "05Mar26 Example Seller.pdf")):
    open(os.path.join(SRC, "unsorted", fn), "wb").write(b"%PDF-1.4 invented " + bytes([65 + k]))
from skills.herd import store as H  # noqa: E402
hc = H.connect()
for tag, sex in (("71", "female"), ("72", "female"), ("73", "female"), ("74", "male"), ("75", "female"),
                 ("76", "male"), ("78", "female")):
    hc.execute("INSERT INTO animals (tag, name, species, sex, created_at, updated_at) VALUES (?,?,?,?,?,?)",
               (tag, "", "cattle", sex, "2026-03-15T00:00:00", "2026-03-15T00:00:00"))
hc.commit()
hc.close()

print("the import")
use("B")
cB = B.connect()
for n, st, d, vendor, cents, line, card, note in (
        (1, "logged", "2026-02-10", "Acme Fuel", 12000, "10", "0001", ""),
        (2, "logged", "2026-11-20", "Example Hay Barn", 30000, "16", None, "paid cash for ten bales"),
        (3, "held", None, None, None, None, None, "")):
    cB.execute("INSERT INTO receipts (mode, n, source, source_id, status, date, vendor, total_cents, line, card, note, "
               "created) VALUES ('2026',?,?,?,?,?,?,?,?,?,?,?)",
               (n, "photo", f"sha256:b{n}", st, d, vendor, cents, line, card, note, "2026-11-20T00:00:00"))
cB.commit()
cB.close()
TODAY = date(2026, 12, 4)
c, matched, rep = BI.run(SRC, True, TODAY, os.path.join(T, "run1"))
text = "\n".join(rep)
check("the 2026 workbook re-imports and reconciles to the cent",
      "2026 workbook: 8 entries posted (8 in the file)" in text and "ALL MATCH to the cent" in text, text)
check("Ambrook's rows are stored and its 2025 book reproduces the export (net, boxes, transfers)",
      "Ambrook 2025: 9 rows stored (1 equity, 1 parent, 5 pl, 2 transfer); 5 entries posted" in text
      and "2025 checks: 6 (all pass)" in text, text)
check("2025 is Ambrook's record as kept: net -$490.00, plus the $20.00 draw = Ambrook's -$510.00",
      B.income_statement(c, 2025)["net"][0] == -49000 and B.balances(c, 2025)[1990]["gaap"] == 0)
check("a receipt already in the journal (date, vendor, amount) is not posted again; a new one is, paid cash",
      "skipped #1 already in the journal as J2" in text and "#2 Example Hay Barn $300.00 -> 5010, Cash" in text, text)
ent = c.execute("SELECT * FROM ledger_entries WHERE receipt='2026 #2'").fetchone()
check("the receipt's entry points back to the receipt", ent is not None and ent["book"] == 2026 and ent["j"] == 9,
      dict(ent) if ent else None)
docs = {m[0]: m[6] for m in matched}
check("receipt files match entries by the date and vendor in their names; the rest are listed",
      docs == {"10Feb26 Acme Fuel.pdf": "date + vendor", "02Aug26 Acme Hardware.pdf": "vendor, 1 day(s) apart",
               "05Mar26 Example Seller.pdf": "no entry"}, docs)
check("the herd register is checked against the herd book (read-only)",
      "#72: the books say Male, the herd book says female" in text and "#77 is in the books' herd register but not"
      in text and "#78 (female) is in the herd book but not in the books" in text, text)
ds = {d["source_id"]: d for d in B.decisions(c)}
check("decisions: his open items keep their numbers, then the findings",
      ds["item1"]["d"] == 1 and ds["item2"]["d"] == 2 and "finding1" in ds and "unmatched-pdfs" in ds
      and "herd:#72" in ds and ds["record"]["status"] == "answered", sorted(ds))
check("debits equal credits in both books", B.verify(c) == [], B.verify(c))
n_ent = c.execute("SELECT count(*) FROM ledger_entries").fetchone()[0]
n_dec = len(B.decisions(c))
n_rows = c.execute("SELECT count(*) FROM ledger_source_rows").fetchone()[0]
c.close()
c, matched, rep = BI.run(SRC, True, TODAY, os.path.join(T, "run2"))
text = "\n".join(rep)
check("a second run of the same files adds nothing",
      c.execute("SELECT count(*) FROM ledger_entries").fetchone()[0] == n_ent and len(B.decisions(c)) == n_dec
      and c.execute("SELECT count(*) FROM ledger_source_rows").fetchone()[0] == n_rows
      and "already imported (same file)" in text and "0 entries posted to the 2025 book" in text, text)
c.close()
wb = openpyxl.load_workbook(os.path.join(SRC, BI.WB_NAME))
wb["Basis & inputs"]["A19"] = "Edited after the import"
wb.save(os.path.join(SRC, BI.WB_NAME + ".edited"))
os.replace(os.path.join(SRC, BI.WB_NAME), os.path.join(T, "orig.xlsx"))
os.replace(os.path.join(SRC, BI.WB_NAME + ".edited"), os.path.join(SRC, BI.WB_NAME))
try:
    BI.run(SRC, True, TODAY, os.path.join(T, "run3"))
    changed = "imported"
except SystemExit as e:
    changed = str(e)
os.replace(os.path.join(T, "orig.xlsx"), os.path.join(SRC, BI.WB_NAME))
check("his workbook edited after the import is not imported again; the books are the record",
      "changed since it was imported" in changed, changed)

print("decisions through Chip")
c = B.connect()
d_new, _ = B.add_decision(c, topic="Example capital call", question="Expense or capitalize the example post driver?",
                          proposal="Expense it.", book=2026, rank=0, source="t", source_id="post-driver",
                          plan={"book": 2026, "entries": [{"date": "2026-11-30", "type": "Adjustment",
                                                           "description": "Example post driver expensed",
                                                           "lines": [{"acct": 5040, "debit": 1000},
                                                                     {"acct": 3010, "credit": 1000}]}]})
c.commit()
nxt = B.ask_batch(c, 3)
check("the next batch is the three most pressing, and they are marked asked",
      [x["d"] for x in nxt][0] == d_new and len(nxt) == 3
      and all(B.decisions(c)[x["d"] - 1]["status"] == "asked" for x in nxt), [(x["d"], x["rank"]) for x in nxt])
r = B.decide(c, d_new, answer="", accept=True)
check("no answer in his words, nothing recorded", r.startswith("Not recorded: give his answer"), r)
r = B.decide(c, d_new, answer="yes, expense it", accept=True, today=TODAY)
e = c.execute("SELECT * FROM ledger_entries WHERE decision=?", (d_new,)).fetchone()
check("'yes' carries out code's own proposal as a new dated entry naming the D-number",
      r.startswith(f"D{d_new} recorded: posted J") and e is not None and e["ref"] == f"D{d_new}"
      and e["date"] == "2026-11-30", r)
check("an answered decision stays answered", B.decide(c, d_new, answer="no", accept=True).startswith(
    f"D{d_new} is already answered"))
d2 = ds["item1"]["d"]
r = B.decide(c, d2, answer="it was $25 of wire", entry={"date": "2026-06-01", "description": "Example wire",
                                                         "lines": [{"acct": 5040, "debit": 25},
                                                                   {"acct": 3010, "credit": 24}]})
check("an entry from his words that doesn't balance is refused, and the decision stays open",
      r.startswith("Not recorded: debits $25.00 do not equal credits $24.00")
      and c.execute("SELECT status FROM ledger_decisions WHERE d=?", (d2,)).fetchone()[0] in ("open", "asked"), r)
r = B.decide(c, d2, answer="it was $25 of wire", entry={"date": "2026-06-01", "description": "Example wire",
                                                         "lines": [{"acct": 5040, "debit": 25},
                                                                   {"acct": 3010, "credit": 25}]})
check("...a balanced one posts", r.startswith(f"D{d2} recorded: posted J") and "($25.00)" in r, r)
b0 = B.bridge_2025(c)
c.execute("UPDATE ledger_inputs SET note='his own note' WHERE book=2026 AND key='memo23'")
d_adj, _ = B.add_decision(c, topic="Example 2025 cost missed", question="Add it?", book=2026, source="t", source_id="adj",
                          plan={"book": 2026, "inputs": {"memo23": "3100"},
                                "entries": [{"date": "2026-01-01", "type": "Opening", "basis": "Opening",
                                             "description": "Example 2025 cost", "lines": [
                                                 {"acct": 3900, "debit": 1234}, {"acct": 3010, "credit": 1234}]}]})
r = B.decide(c, d_adj, answer="yes", accept=True, today=TODAY)
memo = c.execute("SELECT value, note FROM ledger_inputs WHERE book=2026 AND key='memo23'").fetchone()
b1 = B.bridge_2025(c)
check("an opening adjustment from a decision moves the bridge; a changed input keeps his note and says what it was",
      b1["opex"] - b0["opex"] == 1234 and b1["residual"] == b0["residual"] - 1234
      and tuple(memo) == ("3100", f"his own note (D{d_adj}: was 3000)"), (r, b0["opex"], b1["opex"], tuple(memo)))
d_loan, _ = B.add_decision(c, topic="Example loan costs", question="In the opening?", book=2026,
                           source=B.LOAN_COSTS_D[0], source_id=B.LOAN_COSTS_D[1],
                           plan={"book": 2026, "entries": [{"date": "2026-01-01", "type": "Opening", "basis": "Opening",
                                                            "description": "Example loan interest", "lines": [
                                                                {"acct": 3900, "debit": 500},
                                                                {"acct": 3010, "credit": 500}]}]})
B.decide(c, d_loan, answer="yes", accept=True, today=TODAY)
b2 = B.bridge_2025(c)
lines = dict(B.bridge_lines(b2))
check("the 2025 loan interest taken into the opening by its D-item has its own bridge line; opex and the residual "
      "don't move", b2["opex"] == b1["opex"] and b2["residual"] == b1["residual"] and b2["loan_open"] == 500
      and lines.get(f"    of the interest and fee, in the opening deficit by D{d_loan}") == 500, (b2["opex"], lines))
r = B.decide(c, ds["item2"]["d"], answer="asking Acme in February", status="waiting")
check("waiting on Acme is recorded as waiting", r.startswith(f"D{ds['item2']['d']} waiting"), r)
c.execute("INSERT INTO ledger_assets (book, pos, name, status, notes, source, source_id) "
          "VALUES (2026, 104, 'Example trailer (financed)', 'replaced', 'Pending; replaced by D9', 't', 'Ax')")
r = B.report(c, "assets", 2026, today=TODAY)
check("the asset register reads a row a decision replaced", "Example trailer (financed): replaced; Pending; replaced by D9" in r, r)
check("the asset register names each row's register number for Chip to quote",
      all(f"reg {x['id']} " in r for x in B.register(c, 2026)), r)

print("new accounts, asset swaps and entries without a D-item")
def newd(key):
    return B.add_decision(c, topic=f"Example {key}", question="?", book=2026, source="t", source_id=key)[0]
d3 = newd("lambs")
r = B.decide(c, d3, answer="the lambs are for sale, put them in their own account",
             accounts=[{"acct": 1210, "name": "Example market lambs", "type": "Asset"}],
             entry={"date": "2026-06-01", "description": "Example lambs to inventory",
                    "lines": [{"acct": 1210, "debit": 500}, {"acct": 3020, "credit": 500}]}, today=TODAY)
check("an answer can add a NEW account and post to it in one entry",
      r.startswith(f"D{d3} recorded: added account 1210 Example market lambs; posted J"), r)
d4 = newd("rename")
r = B.decide(c, d4, answer="call it something else", today=TODAY,
             accounts=[{"acct": 1210, "name": "Example sheep", "type": "Asset"}],
             entry={"date": "2026-06-02", "description": "x", "lines": [{"acct": 1210, "debit": 1},
                                                                       {"acct": 3010, "credit": 1}]})
check("an existing account is never renamed (or retyped), and nothing posts",
      r.startswith("Not recorded: account 1210 is already Example market lambs (Asset)")
      and c.execute("SELECT name FROM ledger_accounts WHERE acct=1210").fetchone()[0] == "Example market lambs", r)
check("there is no way to delete an account", not any("DELETE FROM ledger_accounts" in x
      for x in [open(B.__file__).read()]))
reg = {x["name"]: x for x in B.register(c, 2026)}
tractor, welder = reg["Example tractor"], reg["Example welder"]
d5 = newd("tractor")
r = B.decide(c, d5, answer="the tractor came, $300, paid myself", today=TODAY,
             assets=[{"name": "Example tractor 50hp", "acct": 1700, "cost": 300}],
             register=[{"reg": tractor["id"], "status": "replaced", "note": "bought"}],
             entry={"date": "2026-11-01", "description": "Example tractor bought",
                    "lines": [{"acct": 1700, "debit": 300}, {"acct": 3010, "credit": 300}]})
reg2 = {x["name"]: x for x in B.register(c, 2026)}
check("an asset swap: the pending row is replaced and the new one is on the register at cost, in one entry",
      r.startswith(f"D{d5} recorded: posted J") and reg2["Example tractor"]["status"] == "replaced"
      and reg2["Example tractor 50hp"]["status"] == "booked" and reg2["Example tractor 50hp"]["cost"] == 30000, r)
d6 = newd("welder")
r = B.decide(c, d6, answer="the welder is gone", today=TODAY, register=[{"reg": welder["id"], "status": "removed"}],
             entry={"date": "2026-11-02", "description": "x", "lines": [{"acct": 3010, "debit": 2400},
                                                                       {"acct": 1700, "credit": 2400}]})
check("a row with depreciation can't leave the register this way (a disposal needs its depreciation too)",
      "has depreciation" in r and reg2["Example welder"]["status"] == "booked", r)
r = B.decide(c, d6, answer="the new tractor was a mistake", today=TODAY,
             register=[{"reg": reg2["Example tractor 50hp"]["id"], "status": "removed"}],
             entry={"date": "2026-11-03", "description": "x", "lines": [{"acct": 5040, "debit": 300},
                                                                       {"acct": 3010, "credit": 300}]})
check("a booked row leaves only if its cost leaves its account in the same entry", "must credit 1700" in r, r)
r = B.decide(c, d6, answer="x", today=TODAY, assets=[{"name": "Example trailer", "acct": 1710, "cost": 900}],
             entry={"date": "2026-11-03", "description": "x", "lines": [{"acct": 5040, "debit": 900},
                                                                       {"acct": 3010, "credit": 900}]})
check("a new register row needs this entry's debit on its account", "must debit 1710" in r, r)
n0 = c.execute("SELECT count(*) FROM ledger_decisions").fetchone()[0]
ask = dict(answer="I paid $40 cash for a hay ring", topic="Hay ring", today=TODAY,
           entry={"date": "2026-11-20", "description": "Example hay ring, cash",
                  "lines": [{"acct": 5040, "debit": 40}, {"acct": 3010, "credit": 40}]})
r1, r2 = B.record(c, **ask), B.record(c, **ask)
dn = int(r1.split()[0][1:])
check("a journal entry he asks for outside a D-item gets its own D-number; the same request twice posts once",
      r1.startswith(f"D{dn} recorded: posted J") and r2.startswith(f"Already recorded as D{dn}")
      and c.execute("SELECT count(*) FROM ledger_entries WHERE decision=?", (dn,)).fetchone()[0] == 1
      and c.execute("SELECT answer, origin FROM ledger_decisions WHERE d=?", (dn,)).fetchone()[:]
      == ("I paid $40 cash for a hay ring", "his message"), (r1, r2))
r = B.record(c, answer="x", topic="bad", entry={"date": "2026-11-21", "description": "y",
                                               "lines": [{"acct": 5040, "debit": 5}, {"acct": 3010, "credit": 4}]})
check("a refused entry leaves no empty D-item behind", r.startswith("Not recorded")
      and c.execute("SELECT count(*) FROM ledger_decisions").fetchone()[0] == n0 + 1, r)
c.commit()
if SOFFICE:
    pS = B.write_workbook(c, 2026, path=os.path.join(T, "swap.xlsx"))
    nS, probsS = BI.prove_workbook(pS, os.path.join(T, "proofSwap"))
    check("after the new account and the swap, every formula still recalculates to code's figure",
          nS > 100 and not probsS, (nS, probsS[:3]))
check("still balanced after the decisions", B.verify(c) == [], B.verify(c))
c.close()

print("Chip's tools")
check("another household member's phone is refused", B.run("books_report", {"what": "pnl"}, sender=OTHER)
      .startswith("The books are the admin's"))
r = B.run("books_report", {"what": "pnl", "start": "2026-01-01", "end": "2026-06-30"}, sender=ADMIN, today=TODAY)
check("books_report takes a period (H1) and says which", r.startswith("Profit and loss, 1 Jan 2026 to 30 Jun 2026"), r)
r = B.run("books_report", {"what": "pnl", "start": "2025-01-01", "end": "2025-06-30"}, sender=ADMIN, today=TODAY)
check("a 2025 period comes from the earlier record and says so",
      "Net: -$490.00" in r and B.TXT["note_2025"].strip() in r, r)
r = B.run("books_report", {"what": "pnl", "start": "2026-13-01"}, sender=ADMIN, today=TODAY)
check("a bad date is refused with the format", "YYYY-MM-DD" in r, r)
R.WRITES_OK = lambda: False
r = B.run("books_decide", {"d": 3, "answer": "yes", "accept": True}, sender=ADMIN, today=TODAY)
check("books_decide needs his own untainted Signal turn", r.startswith("Not recorded: the books only change"), r)
R.WRITES_OK = lambda: True
r = B.run("books_decide", {"answer": "I bought a $12 halter", "topic": "Halter",
                           "entry": {"date": "2026-11-22", "description": "Example halter",
                                     "lines": [{"acct": 5040, "debit": 12}, {"acct": 3010, "credit": 12}]}},
          sender=ADMIN, today=TODAY)
check("Chip's tool takes a journal entry with no D-number and says which D it made", re.match(r"D\d+ recorded: posted J", r), r)
d3 = ds["finding2"]["d"]
r = B.run("books_decide", {"d": d3, "answer": "keep it as the workbook has it", "accept": True}, sender=ADMIN,
          today=TODAY)
check("a decision through the tool is recorded, the workbook rewritten, and the next ones listed",
      r.startswith(f"D{d3} recorded: kept as proposed") and "Still open (ask these next, as numbered):" in r
      and os.path.exists(os.path.join(T, "B", "out", "2026", "RANCH_Books_2026.xlsx")), r)
flags = {t["name"]: bool(t.get("write")) for t in B.CHIP_TOOLS}
check("books_decide and books_email_statements are write tools; books_report and books_statements are not",
      flags == {"books_report": False, "books_decide": True, "books_statements": False,
                "books_email_statements": True}, flags)

print("the script")
before = {p: open(os.path.join(SRC, p), "rb").read() for p in os.listdir(SRC) if p.endswith(".xlsx")}
use("C")
env = dict(os.environ)
args = [sys.executable, os.path.join(ROOT, "scripts", "books_import.py"), "--dry-run", "--today", "2026-12-04"]
env["CHIP_RECEIPTS_DIR"] = SRC
os.makedirs(os.path.join(T, "C"), exist_ok=True)
cp = subprocess.run(args + ([] if SOFFICE else ["--no-proof"]), capture_output=True, text=True, env=env,
                    timeout=600)
after = {p: open(os.path.join(SRC, p), "rb").read() for p in os.listdir(SRC) if p.endswith(".xlsx")}
check("--dry-run reconciles, proves both workbooks, and changes nothing in the receipts folder",
      cp.returncode == 0 and "ALL MATCH to the cent" in cp.stdout and "DRY RUN: nothing in syncthing changed" in cp.stdout
      and (not SOFFICE or cp.stdout.count("all equal code") == 2) and before == after
      and sorted(os.listdir(os.path.join(SRC, "unsorted"))) == sorted(docs)
      and not os.path.exists(os.path.join(T, "C", "r.db")),
      (cp.returncode, cp.stdout[-1500:], cp.stderr[-1500:]))
RUN = os.path.join(T, "run_src")
shutil.copytree(SRC, RUN)
env.update(CHIP_RECEIPTS_DIR=RUN, CHIP_RECEIPTS_DB=os.path.join(T, "D", "r.db"))
os.makedirs(os.path.join(T, "D"))
s_ = sqlite3.connect(env["CHIP_RECEIPTS_DB"])
s_.executescript(R._SCHEMA)
s_.close()
cp = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "books_import.py"), "--run", "--today",
                     "2026-12-04", "--no-proof"], capture_output=True, text=True, env=env, timeout=600)
left = sorted(os.listdir(RUN))
check("--run backs up the database, files the matched PDFs by year and month (the rest stay in unsorted/), and "
      "moves the inputs to _imported/ under a dated name (all inside the receipts folder)",
      cp.returncode == 0 and "Database backed up to" in cp.stdout
      and os.path.exists(os.path.join(RUN, "2026", "02 February", "10Feb26 Acme Fuel.pdf"))
      and os.path.exists(os.path.join(RUN, "_imported", "RANCH_Books_2026 (as imported 2026-12-04).xlsx"))
      and all(os.path.exists(os.path.join(RUN, "_imported", v)) for v in BI.AMBROOK.values())
      and os.path.exists(os.path.join(RUN, "2026", "08 August", "02Aug26 Acme Hardware.pdf"))
      and os.listdir(os.path.join(RUN, "unsorted")) == ["05Mar26 Example Seller.pdf"]
      and os.path.exists(os.path.join(RUN, "2026", "RANCH_Books_2026.xlsx"))
      and any(f.startswith("r.db.bak_") for f in os.listdir(os.path.join(T, "D"))),
      (cp.returncode, cp.stdout[-1200:], cp.stderr[-1200:], left))
check("a later run finds the workbook under its dated name in _imported/",
      BI.find_input(RUN, BI.WB_NAME, BI.WB_KEPT) == os.path.join(RUN, "_imported",
                                                                  "RANCH_Books_2026 (as imported 2026-12-04).xlsx"))

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
