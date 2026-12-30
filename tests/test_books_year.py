"""Books Build 3a (4 Dec 2026): the month end and the year roll. Book depreciation posted by code each month
as a year-to-date true-up (Accrual only), the reporting date moved, 5110 and 1890 checked against the register.
The 2027 book opens from the 2026 closing (on its first post or the 1 Jan job), follows later 2026 changes by
a carry-forward true-up, and is locked on his yes (then only prior-period adjustments go in).

Invented books throughout: every asset, amount and date is made up. Standalone, no pytest, no network;
every path temp. Exits non-zero on failure.
"""
import os
import subprocess
import sys
import tempfile
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["CHIP_BOOKS_CONFIG"] = os.path.join(ROOT, "config", "books.example.yaml")
T = tempfile.mkdtemp(prefix="books_year_")
CFG = os.path.join(T, "receipts.yaml")
open(CFG, "w").write("forward_from:\n  - owner@example.com\nreport_to: owner@example.com\n")
os.environ.update({"CHIP_RECEIPTS_DB": os.path.join(T, "r.db"), "CHIP_RECEIPTS_DIR": os.path.join(T, "out"),
                   "CHIP_RECEIPTS_FILES": os.path.join(T, "files"), "CHIP_RECEIPTS_CONFIG": CFG,
                   "CHIP_GOOGLE_DB": os.path.join(T, "google.db"), "CHIP_TRACE_LOG": os.path.join(T, "trace.log"),
                   "CHIP_HERD_DB": os.path.join(T, "herd.db")})

from skills import books as B  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        print(f"        {str(detail)[:600]}")
        FAILS.append(f"{name}: {str(detail)[:400]}")


c = B.connect()
SRC = "RANCH_Books_2026.xlsx"
for a, n, t in [(1010, "Checks not yet deposited", "Asset"), (1600, "Fencing", "Asset"), (1700, "Equipment", "Asset"),
                (1890, "Accumulated depreciation", "Asset (contra)"), (3010, "Owner contributions", "Equity"),
                (3900, "Accumulated deficit", "Equity"), (5110, "Depreciation", "Expense")]:
    B.add_account(c, a, n, t, "Sch F line 14" if a == 5110 else "", source=SRC)
c.execute("INSERT INTO ledger_inputs (book, key, label, value, kind, pos) VALUES (2026, 'reporting_date', "
          "'Reporting date', '2026-10-31', 'input', 4)")
ASSETS = [  # name, acct, cost (cents), in service, life, disposed
    ("Example tractor", 1700, 840000, "2025-12-10", 7, None),         # $100.00 a month
    ("Example fence", 1600, 180000, "2026-03-05", 15, None),          # $10.00 a month
    ("Example mower", 1700, 120000, "2025-06-15", 5, "2026-12-15"),   # $20.00 a month, sold in December
]
for k, (n, a, cost, ins, life, gone) in enumerate(ASSETS, 1):
    c.execute("INSERT INTO ledger_assets (book, pos, name, acct, cost, in_service, life_years, disposed, status, "
              "source, source_id) VALUES (2026,?,?,?,?,?,?,?,'booked','test',?)", (k, n, a, cost, ins, life, gone, f"A{k}"))


def L(acct, dr=0, cr=0, basis="Both"):
    return {"acct": acct, "debit": dr, "credit": cr, "basis": basis}


B.post(c, 2026, type="Opening", date="2026-01-01", description="Opening", source="test", source_id="J1",
       lines=[L(1700, 960000, basis="Opening"), L(1890, cr=12000, basis="Opening"), L(3010, cr=948000, basis="Opening")])
B.post(c, 2026, type="Purchase", date="2026-03-05", description="Fence", source="test", source_id="J2",
       lines=[L(1600, 180000), L(3010, cr=180000)])
B.post(c, 2026, type="Adjustment", date="2026-10-31", description="Depreciation to 31 Oct (the import's lump)",
       source="test", source_id="J3", lines=[L(5110, 127000, basis="Accrual only"), L(1890, cr=127000,
                                                                                    basis="Accrual only")])
c.commit()


def last():
    e = c.execute("SELECT * FROM ledger_entries ORDER BY id DESC LIMIT 1").fetchone()
    return e, [(x["acct"], x["debit"], x["credit"], x["basis"]) for x in
               c.execute("SELECT * FROM ledger_lines WHERE entry=? ORDER BY pos", (e["id"],))]


print("dates")
check("month ends: February in a leap year, December, a mid-month date",
      (B.month_end_of(date(2028, 2, 3)), B.month_end_of("2026-12-01"), B.month_end_of(date(2026, 11, 17))) ==
      (date(2028, 2, 29), date(2026, 12, 31), date(2026, 11, 30)))
mower = dict(c.execute("SELECT * FROM ledger_assets WHERE pos=3").fetchone())
dep = B.depreciation(mower, 2026, date(2026, 11, 30))
check("an asset sold after the date is still held then: depreciation runs to the date, not the sale",
      dep["acc_end"] == 34000 and dep["nbv"] == 86000, dep)
half = B.depreciation({"cost": 123420, "in_service": "2026-10-12", "life_years": 10.0, "disposed": None}, 2027,
                      date(2027, 1, 31))
check("an exact half cent rounds up, as the workbook's ROUND does ($1,234.20 over 10 years, 3 months = $30.855)",
      half["acc_end"] == 3086, half)

print("the month end")
check("the books tie to the register at 31 Oct before any month end", not B.depreciation_tie(c, 2026, "2026-10-31"),
      B.depreciation_tie(c, 2026, "2026-10-31"))
n0 = c.execute("SELECT count(*) FROM ledger_entries").fetchone()[0]
r = B.month_end(c, date(2026, 11, 30))
e, lns = last()
check("November: one entry for the month's depreciation ($130.00), Dr 5110 / Cr 1890, Accrual only, dated 30 Nov",
      r["due"] == 13000 and lns == [(5110, 13000, 0, "Accrual only"), (1890, 0, 13000, "Accrual only")]
      and e["date"] == "2026-11-30" and e["source"] == "depreciation" and e["source_id"] == "2026-11", (r, lns))
check("the reporting date moves to 30 Nov and the books tie", B.reporting_date(c, 2026) == date(2026, 11, 30)
      and r["moved"] and not r["problems"], r)
check("the cash (Schedule F) view doesn't see it", B.balances(c, 2026)[5110]["cash"] == 0)
r = B.month_end(c, date(2026, 11, 30))
check("running it again posts nothing", r["due"] == 0 and r["j"] is None
      and c.execute("SELECT count(*) FROM ledger_entries").fetchone()[0] == n0 + 1, r)
r = B.month_end(c, date(2026, 10, 31))
check("closing an earlier month never moves the reporting date back", not r["moved"]
      and B.reporting_date(c, 2026) == date(2026, 11, 30), r)

print("changes correct themselves at the next month end")
c.execute("UPDATE ledger_assets SET in_service='2026-01-05' WHERE pos=2")      # the fence, two months earlier
c.execute("UPDATE ledger_assets SET life_years=14 WHERE pos=1")                # the tractor, a longer life
B.post(c, 2026, type="Sale", date="2026-12-15", description="Mower sold", source="test", source_id="J9",
       lines=[L(1890, 36000), L(1010, 84000), L(1700, cr=120000)])
c.commit()
r = B.month_end(c, date(2026, 12, 31))
e, lns = last()
# tractor: 12 months at $50 = $600 less $1,100 posted = -$500; fence: 11 months = $110 less $80 = +$30;
# mower: to its December sale, 18 months = $360 less $120 before 2026 = $240 for the year, less $220 = +$20
check("December: a longer life, an earlier date and a sale in one true-up (-$450.00), posted the other way round",
      r["due"] == -45000 and lns == [(1890, 45000, 0, "Accrual only"), (5110, 0, 45000, "Accrual only")]
      and not r["problems"], (r, lns))
check("5110 for the year = the register's year", B.balances(c, 2026)[5110]["gaap"] ==
      sum(B.depreciation(dict(x), 2026, date(2026, 12, 31))["year"] for x in
          c.execute("SELECT * FROM ledger_assets WHERE book=2026")))

print("a miss is reported, never forced")
B.post(c, 2026, type="Adjustment", date="2026-12-20", description="A stray line", source="test", source_id="J10",
       lines=[L(3010, 500), L(1890, cr=500)])
c.commit()
r = B.month_end(c, date(2026, 12, 31))
check("a stray 1890 line: nothing posted, the tie names 1890", r["due"] == 0 and r["j"] is None
      and len(r["problems"]) == 1 and r["problems"][0].startswith("1890"), r)
check("every entry balances", not B.verify(c), B.verify(c))

print("the script")
out = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "books_month_end.py"), "--month", "2026-12",
                      "--dry-run"], capture_output=True, text=True, cwd=ROOT, env=dict(os.environ), timeout=300)
check("--dry-run works on a copy and says what it found (the planted miss)",
      out.returncode == 0 and "Month end December 2026" in out.stdout and "DOESN'T TIE" in out.stdout
      and c.execute("SELECT count(*) FROM ledger_entries WHERE source='depreciation'").fetchone()[0] == 2,
      (out.returncode, out.stdout[-500:], out.stderr[-500:]))

print("the year roll: the 2027 book opens from the 2026 closing")
from skills import books_statements as S  # noqa: E402
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import books_import as BI  # noqa: E402
import sqlite3  # noqa: E402

B.add_account(c, 4010, "Example beef share sales", "Revenue", "Sch F line 2", source=SRC)
B.add_account(c, 5010, "Feed", "Expense", "Sch F line 16", source=SRC)
B.post(c, 2026, type="Adjustment", date="2026-12-20", description="Reverses the stray line", source="test",
       source_id="J11", lines=[L(1890, 500), L(3010, cr=500)])
B.post(c, 2026, type="Sale", date="2026-12-10", description="Example quarter share", source="test", source_id="J12",
       lines=[L(1010, 30000), {"acct": 4010, "credit": 30000, "basis": "Both", "enterprise": "Freezer beef"}])
for k, (n, a, st) in enumerate([("Example shredder (not in service yet)", None, "pending"),
                                ("Example old trailer", 1700, "replaced")], 4):
    c.execute("INSERT INTO ledger_assets (book, pos, name, acct, status, source, source_id) VALUES (2026,?,?,?,?,'test',?)",
              (k, n, a, st, f"A{k}"))
for tag, cls, cost in (("E1", "Market steer", 150000), ("E2", "Breeding heifer", 200000)):
    c.execute("INSERT INTO ledger_herd (book, tag, sex, class, arrived, cost, origin, notes, source) VALUES "
              "(2026,?,?,?,'2026-04-01',?,'Example Cattle Co','',?)", (tag, cls.split()[1], cls, cost, SRC))
for key, label, value, kind, pos in [
        ("funding1", "Example Visa ...4242", "1234.56", "funding", 1), ("policy1", "Example policy: straight-line.",
                                                                        None, "policy", 0),
        ("cap_threshold", "Capitalization threshold", "1000", "input", 5),
        ("life_equipment", "Useful life - equipment", "7", "input", 6), ("miles", "2026 miles", "100", "input", 10),
        ("memo1", "Example memo for Acme", "12.50", "memo", 23), ("adj_unpaid", "Unpaid bills ($)", "55", "adjustment", 4)]:
    c.execute("INSERT INTO ledger_inputs (book, key, label, value, kind, pos, source) VALUES (2026,?,?,?,?,?,?)",
              (key, label, value, kind, pos, SRC))
c.commit()
check("the 2026 book ties to its register at 31 Dec (stray line reversed)",
      not B.depreciation_tie(c, 2026, "2026-12-31") and B.month_end(c, date(2026, 12, 31))["due"] == 0,
      B.depreciation_tie(c, 2026, "2026-12-31"))
SNAP = os.path.join(T, "snap.db")                  # the books as they stand before anything opens 2027
with sqlite3.connect(SNAP) as d:
    c.backup(d)

close, net = B.closing(c, 2026)
bs = B.balance_sheet(c, 2026)
check("the closing: every balance-sheet account at its balance, the year's net into 3900, debits = credits",
      sum(close.values()) == 0 and close[3900] == B.balances(c, 2026)[3900]["gaap"] - bs["net"] and net == bs["net"]
      and all(close.get(a, 0) == v for a, _, v in bs["assets"]), (close, net))


def receipt(n, **kw):
    row = dict(mode="2027", n=n, source="email", source_id=f"gmail:y{n}", status="logged", date="2027-01-01",
               vendor="Example Feed Store", total_cents=5000, tax_cents=None, card="4242", line="16", items="FEED",
               note="", why=None, created="2027-01-01T00:30:00", kind="purchase", enterprise=None)
    row.update(kw)
    c.execute(f"INSERT INTO receipts ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    c.commit()
    return f"email:{row['source_id']}"


def entries(book):
    return [tuple(x) for x in c.execute("SELECT j, type, source, funding FROM ledger_entries WHERE book=? ORDER BY j",
                                        (book,))]


k1 = receipt(1)
said, touched = B.sync_receipts(c, keys={k1}, today=date(2027, 1, 1))
check("a 2027 receipt before the 1 Jan job: J1 is the 2026 closing, J2 the receipt with 2026's funding name",
      [x[:3] for x in entries(2027)] == [(1, "Opening", "carry"), (2, "Purchase", "receipt")]
      and entries(2027)[1][3] == "Example Visa ...4242" and 2027 in touched, (entries(2027), said))
check("the opening equals the 2026 closing to the cent, and the 2027 balance sheet balances",
      B._carried(c, 2027) == close and B.balance_sheet(c, 2027)["balanced"], (B._carried(c, 2027), close))
regs = {r["name"]: dict(r) for r in c.execute("SELECT * FROM ledger_assets WHERE book=2027")}
check("the register: what is still held is copied (booked and pending); sold and replaced rows stay behind",
      set(regs) == {"Example tractor", "Example fence", "Example shredder (not in service yet)"}
      and regs["Example tractor"]["life_years"] == 14 and regs["Example shredder (not in service yet)"]["status"] ==
      "pending" and all(r["source"] == "carry" for r in regs.values()), sorted(regs))
ins = {r["key"]: r["value"] for r in B.inputs(c, 2027)}
check("standing inputs carry (policies, funding names, threshold, lives; adjustments and statement figures blank); "
      "memos and miles don't; the reporting date starts at 31 Dec 2026",
      ins == {"funding1": None, "policy1": None, "cap_threshold": "1000", "life_equipment": "7", "adj_unpaid": None,
              "reporting_date": "2026-12-31"}, ins)
check("the herd is copied", [h["tag"] for h in B.herd(c, 2027)] == ["E1", "E2"])
lock = c.execute("SELECT * FROM ledger_decisions WHERE source='year-lock' AND source_id='2026'").fetchone()
check("a D-item waits to lock 2026 until Acme Tax is done", lock and lock["status"] == "waiting", lock and dict(lock))
r = B.month_end(c, date(2027, 1, 31))
check("January's month end: the carried register ties to the carried 1890 ($60.00 for January)",
      r["due"] == 6000 and not r["problems"] and B.reporting_date(c, 2027) == date(2027, 1, 31), r)

print("a later change in 2026 is carried forward")
k2 = receipt(20, mode="2026", source_id="gmail:late", date="2026-12-28", total_cents=2500, created="2027-01-10T09:00:00")
said, touched = B.sync_receipts(c, keys={k2}, today=date(2027, 1, 10))
tu = [x for x in entries(2027) if x[2] == "carry"]
check("a late 2026 receipt: posted in 2026, one true-up in 2027, the opening = the closing again",
      len(tu) == 2 and B._carried(c, 2027) == B.closing(c, 2026)[0] and {2026, 2027} <= touched
      and any("carries forward a change in the 2026 book ($25.00)" in x for x in said), (said, tu))
check("running it again posts nothing", B.carry_forward(c, 2027) == [] and B.year_roll(c, date(2027, 1, 10)) == ([], set()))

c.execute("UPDATE ledger_assets SET in_service='2026-02-05' WHERE book=2026 AND name='Example fence'")   # his answer
c.execute("UPDATE ledger_assets SET tax_note='2027 note' WHERE book=2027 AND name='Example tractor'")   # 2027's own
c.execute("UPDATE ledger_assets SET tax_note='2026 note' WHERE book=2026 AND name='Example tractor'")
c.commit()
said, touched = B.year_roll(c, date(2027, 1, 15))
regs = {r["name"]: dict(r) for r in c.execute("SELECT * FROM ledger_assets WHERE book=2027")}
check("a 2026 row's in-service date changed in January: 2026's depreciation is trued up, the 2027 copy follows, and "
      "the opening follows the closing",
      regs["Example fence"]["in_service"] == "2026-02-05" and not B.depreciation_tie(c, 2026, "2026-12-31")
      and B._carried(c, 2027) == B.closing(c, 2026)[0] and any(x.startswith("2026 depreciation") for x in said), said)
check("a field changed in both books: the 2027 book keeps its own, and says so once",
      regs["Example tractor"]["tax_note"] == "2027 note" and any("changed in both books" in x for x in said)
      and not any("changed in both" in x for x in B.carry_forward(c, 2027)), said)
r = B.month_end(c, date(2027, 1, 31))
check("2027 still ties after the change", not r["problems"], r)

print("an answer in January about 2026")
check("an entry made today for last year's book is dated its 31 Dec",
      (B.day_in_book(2026, date(2027, 1, 20)), B.day_in_book(2027, date(2027, 1, 20))) ==
      (date(2026, 12, 31), date(2027, 1, 20)))
d, _ = B.add_decision(c, topic="Example accrual", question="Book the unpaid vet bill?", book=2026, source="test",
                      source_id="vet", plan={"book": 2026, "entries": [{"description": "Example vet bill, unpaid",
                                                                         "lines": [{"acct": 5010, "debit": 4000},
                                                                                   {"acct": 3010, "credit": 4000}]}]})
c.commit()
B.decide(c, d, answer="yes", accept=True, today=date(2027, 1, 20))
e = c.execute("SELECT * FROM ledger_entries WHERE description='Example vet bill, unpaid'").fetchone()
check("posted in 2026 dated 31 Dec, and 2027's opening follows at once",
      e["book"] == 2026 and e["date"] == "2026-12-31" and B._carried(c, 2027) == B.closing(c, 2026)[0], dict(e))

d, _ = B.add_decision(c, topic="Example policy wording", question="Reword policy 1?", book=2026, source="test",
                      source_id="words", plan={"book": 2026, "input_labels": {"policy1": "Example policy: monthly."}})
c.commit()
B.decide(c, d, answer="yes", accept=True, today=date(2027, 1, 21))
p26 = c.execute("SELECT label, note FROM ledger_inputs WHERE book=2026 AND key='policy1'").fetchone()
p27 = c.execute("SELECT label FROM ledger_inputs WHERE book=2027 AND key='policy1'").fetchone()
check("his yes rewords a 2026 input (the old words kept in its note), and the 2027 copy follows",
      p26["label"] == "Example policy: monthly." and 'was "Example policy: straight-line."' in p26["note"]
      and p27["label"] == "Example policy: monthly.", (dict(p26), dict(p27)))

print("periods across the two books")
cf = S.build(c, ["cash_flow"], "2026-12-01", "2027-01-31", today=date(2027, 2, 1))["statements"][0]
check("a cash-flow period spanning the books ties, and the opening's 1010 isn't counted as a flow (December's "
      "mower sale $840 + share $300; counting the opening would double it)",
      cf["tie"] and cf["change_in_cash"] == 114000, cf)

print("the lock (his yes, once Acme Tax is done)")
r = B.decide(c, lock["d"], answer="Acme Tax is done, lock 2026", accept=True, today=date(2027, 3, 10))
check("his yes locks 2026", "locked the 2026 book" in r and B.locked(c, 2026), r)
try:
    B.post(c, 2026, type="Adjustment", date="2026-12-31", description="late", source="test", source_id="late1",
           lines=[L(5010, 100), L(3010, cr=100)])
    refused = False
except B.BookLocked:
    refused = True
check("a locked book refuses an ordinary entry", refused)
check("the month end leaves a locked book alone", B.month_end(c, date(2026, 12, 31)).get("locked"))
n26 = len(entries(2026))
c.execute("UPDATE receipts SET total_cents=2600 WHERE source_id='gmail:late'")
c.commit()
said, _ = B.sync_receipts(c, today=date(2027, 3, 11))
said2, _ = B.sync_receipts(c, today=date(2027, 3, 12))
dl = c.execute("SELECT count(*) FROM ledger_decisions WHERE source='receipt-locked'").fetchone()[0]
check("a changed 2026 receipt posts nothing into the locked book; one D-item asks (not one a night)",
      len(entries(2026)) == n26 and dl == 1 and any("locked; D" in x for x in said), (said, said2))
B.post(c, 2026, type=B.PRIOR_PERIOD, date="2026-12-31", description="Acme Tax's adjustment", source="test",
       source_id="ppa1", lines=[L(5010, 100), L(3010, cr=100)])
said, _ = B.carry_all(c)
c.commit()
check("a prior-period adjustment goes in, and 2027's opening still follows the closing",
      B._carried(c, 2027) == B.closing(c, 2026)[0] and said, said)
c.execute("UPDATE ledger_herd SET notes='changed after the lock' WHERE book=2026 AND tag='E1'")
B.carry_forward(c, 2027)
check("after the lock, copied rows stop following",
      c.execute("SELECT notes FROM ledger_herd WHERE book=2027 AND tag='E1'").fetchone()[0] == "")
check("every entry balances", not B.verify(c), B.verify(c))
for b in (2026, 2027):
    n, probs = BI.prove_workbook(B.write_workbook(c, b), os.path.join(T, f"proof{b}"))
    check(f"the {b} workbook: LibreOffice's recalculation equals code ({n} formulas)", not probs, probs[:5])

print("the 1 Jan job opens the book when nothing else has")
out = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "books_month_end.py"), "--month", "2026-12",
                      "--dry-run"], capture_output=True, text=True, cwd=ROOT,
                     env=dict(os.environ, CHIP_RECEIPTS_DB=SNAP), timeout=300)
check("--month 2026-12 --dry-run: December closed, then the 2027 book opened (on a copy)",
      out.returncode == 0 and "Month end December 2026" in out.stdout and "the 2027 book opened" in out.stdout,
      (out.returncode, out.stdout[-600:], out.stderr[-600:]))
c2 = B.connect(SNAP)
check("the dry run left the copy as it was", not B.book_opened(c2, 2027))
c2.execute("INSERT INTO ledger_assets (book, pos, name, acct, cost, in_service, life_years, status, source, source_id) "
           "VALUES (2026, 9, 'Example welder', 1700, 120000, '2026-06-01', 10, 'booked', 'test', 'A9')")
c2.commit()
said, touched = B.year_roll(c2, date(2027, 1, 1))
e2 = [tuple(x) for x in c2.execute("SELECT j, type, source FROM ledger_entries WHERE book=2027 ORDER BY j")]
check("on 1 Jan: December's depreciation posts in 2026 first, then 2027 opens with J1 = that closing (no true-up)",
      any("2026 depreciation through 31 Dec: $60.00" in x for x in said) and any("the 2027 book opened" in x for x in said)
      and e2 == [(1, "Opening", "carry")] and B._carried(c2, 2027) == B.closing(c2, 2026)[0], (said, e2))
check("and again the next night: nothing", B.year_roll(c2, date(2027, 1, 2)) == ([], set()))
c2.close()

print()
if FAILS:
    print("FAILED:")
    for f in FAILS:
        print("  " + f)
    sys.exit(1)
print("all checks passed")
