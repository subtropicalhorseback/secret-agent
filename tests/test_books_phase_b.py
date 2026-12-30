"""Books Phase B (4 Dec 2026): statements for any period (text, PDF, email), every logged receipt
posting itself to the journal (reversed and reposted when it changes), entries from his words with
funding, the loans report, and the books section of the monthly email.

Invented books throughout: account numbers follow his chart's structure; every name, amount, vendor
and card is made up. Standalone, no pytest, no network; every path temp. Exits non-zero on failure.
"""
import asyncio
import base64
import os
import sqlite3
import sys
import tempfile
from datetime import date
from email import message_from_bytes, policy

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["CHIP_BOOKS_CONFIG"] = os.path.join(ROOT, "config", "books.example.yaml")
T = tempfile.mkdtemp(prefix="books_b_")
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

FAILS = []
ADMIN = chip_config.ADMIN_PHONE
TODAY = date(2026, 12, 4)


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        print(f"        {str(detail)[:600]}")
        FAILS.append(f"{name}: {str(detail)[:400]}")


c = B.connect()
SRC = "RANCH_Books_2026.xlsx"
for a, n, t, sf in [(1010, "Checks not yet deposited", "Asset", ""), (1600, "Fencing", "Asset", ""),
                    (1610, "Materials not yet in service", "Asset", ""), (1700, "Equipment", "Asset", ""),
                    (1710, "Vehicles & trailers", "Asset", ""), (1890, "Accumulated depreciation", "Asset (contra)", ""),
                    (2310, "Acme Credit loan - example trailer", "Liability", ""),
                    (3010, "Owner contributions", "Equity", ""), (3020, "Owner draws", "Equity", ""),
                    (3900, "Accumulated deficit", "Equity", ""), (4010, "Livestock sales", "Revenue", "Sch F line 1"),
                    (5010, "Feed", "Expense", "Sch F line 16"), (5040, "Supplies", "Expense", "Sch F line 28"),
                    (5110, "Depreciation", "Expense", "Sch F line 14"), (5140, "Interest", "Expense", "Sch F line 21")]:
    B.add_account(c, a, n, t, sf, source=SRC)
for k, (key, label, value, kind) in enumerate([("life_equipment", "Equipment life", "7", "input"),
                                               ("life_fencing", "Fence life", "15", "input"),
                                               ("reporting_date", "Reporting date", "2026-10-31", "input"),
                                               ("fund1", "Example Visa ...4242", None, "funding")]):
    c.execute("INSERT INTO ledger_inputs (book, key, label, value, kind, pos) VALUES (2026,?,?,?,?,?)",
              (key, label, value, kind, k))


def L(acct, dr=0, cr=0, basis="Both", ent=None):
    return {"acct": acct, "debit": dr * 100, "credit": cr * 100, "basis": basis, "enterprise": ent}


E = [("2026-01-01", "Opening", "", [L(1700, 1000, basis="Opening"), L(3010, cr=1000, basis="Opening")]),
     ("2026-02-01", "Purchase", "-", [L(1710, 5000), L(2310, cr=5000)]),
     ("2026-03-05", "Purchase", "Example Visa ...4242", [L(5010, 200, ent="Freezer beef"), L(3010, cr=200)]),
     ("2026-06-10", "Sale", "", [L(1010, 500), L(4010, cr=500, ent="Cow-calf")]),
     (None, "Purchase", "Cash", [L(1600, 300), L(3010, cr=300)]),
     ("2026-07-01", "Transfer", "Example Visa ...4242", [L(2310, 400), L(5140, 25), L(3010, cr=425)]),
     ("2026-10-31", "Adjustment", "", [L(5110, 50, basis="Accrual only"), L(1890, cr=50, basis="Accrual only")])]
for k, (d, typ, fund, lns) in enumerate(E, 1):
    B.post(c, 2026, type=typ, date=d, funding=fund, description=f"example entry {k}", lines=lns,
           source="test", source_id=str(k))
c.commit()

print("statements for a period")
s = S.build(c, None, "2026-01-01", "2026-11-30", today=TODAY)
st = {x["kind"]: x for x in s["statements"]}
inc = st["pnl"]["rows"]
check("P&L in both views: revenue 500; expenses 275 GAAP (depreciation in) and 225 cash",
      inc["total_revenue"] == (50000, 50000) and inc["total_expense"] == (27500, 22500)
      and inc["net"] == (22500, 27500), inc["net"])
ent = st["enterprises"]
beef = next(r for r in ent["rows"] if r["name"] == "Beef group")
check("by enterprise: the Beef group subtotals Freezer beef and Breeding; the rest is untagged",
      beef["net"] == (30000, 30000) and ent["untagged"]["net"] == (-7500, -2500), (beef, ent["untagged"]))
bs = st["balance"]
check("the balance sheet balances and says the undated entry is left out before 31 Dec",
      bs["rows"]["balanced"] and any("no date" in n and "1600 Fencing Dr $300.00" in n for n in bs["notes"]),
      bs["notes"])
cf = st["cash_flow"]
check("cash flows: sources (owner 625, loan 5000, income 500) less uses (operating 225, capital 5000, principal "
      "400) = the change in checks on hand (500), and it ties",
      cf["sources"] == {"Owner contributions": 62500, "Income received": 50000, "Loans received": 500000}
      and cf["uses"] == {"Operating costs": 22500, "Capital purchases and stock": 500000,
                         "Loan principal paid": 40000}
      and cf["change_in_cash"] == 50000 and cf["tie"], (cf["sources"], cf["uses"], cf["change_in_cash"]))
check("the trailer bought on the loan is noted as financed directly", cf["financed"] == 500000
      and any("financed directly" in n for n in cf["notes"]), cf["notes"])
check("opening balances and accrual-only lines are not flows",
      "Owner contributions" in cf["by_funding"] or cf["by_funding"].get("Example Visa ...4242") == 62500, cf["by_funding"])
check("the trial balance balances", st["tb"]["debits"] == st["tb"]["credits"], st["tb"])
whole = S.build(c, ["cash_flow"], "2026-01-01", "2026-12-31", today=TODAY)["statements"][0]
check("the whole year takes the undated entry in, and still ties", whole["tie"]
      and whole["uses"]["Capital purchases and stock"] == 530000, whole["uses"])
t = S.text(s)
check("text: both views, each note once, and where the figures come from",
      "Net $225.00 | $275.00" in t and t.count("no date") == 1 and "From the journal (2026 J1-J7)" in t, t[-400:])
path = S.render_pdf(s)
import pdfplumber  # noqa: E402
with pdfplumber.open(path) as pdf:
    pages = [p.extract_text() or "" for p in pdf.pages]
check("the PDF is kept in receipts/<year>/Statements with one statement a page, footed with its source",
      path.startswith(os.path.join(T, "out", "2026", "Statements")) and len(pages) == 6
      and pages[0].startswith("Profit and loss") and "Prepared by Chip from the journal" in pages[3]
      and "Change in checks on hand (1010)" in pages[3], (path, len(pages)))

print("the statements tools")
R.WRITES_OK = lambda: True
r = B.run("books_statements", {"statements": ["pnl"], "start": "2026-01-01", "end": "2026-06-30"}, sender=ADMIN,
          today=TODAY)
check("text for a period: H1", r.startswith("Profit and loss, 1 Jan 2026 to 30 Jun 2026"), r[:80])
r = B.run("books_statements", {"statements": ["full"], "deliver": "pdf"}, sender=ADMIN, today=TODAY)
check("pdf: a caption and the file (no dates = this year to date)",
      isinstance(r, tuple) and os.path.exists(r[1]) and "2026-01-01 to 2026-12-04" in r[1], r)
SENT = []


async def fake_send(session, path, caption, sender):
    SENT.append((path, caption, sender))
    return True


B.SEND_FILE = fake_send
out = asyncio.run(B.chip_tool("books_statements", {"statements": ["balance"], "as_of": "2026-06-30",
                                                   "deliver": "pdf"}, sender=ADMIN, tier="admin", session=None))
check("chip_tool sends the PDF as a file to him", SENT and SENT[0][2] == ADMIN and SENT[0][0].endswith(
      "RANCH Balance sheet 2026-06-30.pdf") and out.startswith("Sent the statements as a PDF"), (SENT, out))
check("someone else is refused", B.run("books_statements", {"statements": ["pnl"]},
                                       sender=next(p for p in chip_config.USERS_FULL if p != ADMIN)).startswith(
      "The books are the admin's"))
MAIL = []
R.G.gmail_send = lambda raw: MAIL.append(raw)
r = B.run("books_email_statements", {"statements": ["pnl", "balance"], "start": "2026-01-01", "end": "2026-11-30"},
          sender=ADMIN, today=TODAY)
msg = message_from_bytes(base64.urlsafe_b64decode(MAIL[0]), policy=policy.default) if MAIL else None
att = [p for p in msg.iter_attachments()] if msg else []
check("the email goes to his report address only, with the PDF attached",
      r.startswith('Emailed "RANCH books: P&L, Balance sheet, 1 Jan 2026 to 30 Nov 2026"') and msg["To"] ==
      "owner@example.com" and msg["Cc"] is None and len(att) == 1 and att[0].get_content_type() == "application/pdf",
      (r, msg and msg["To"]))
g = sqlite3.connect(os.environ["CHIP_GOOGLE_DB"])
aud = g.execute("SELECT tool, triggered_by, outcome FROM google_audit ORDER BY id DESC LIMIT 1").fetchone()
check("the send is in the Google audit log", aud == ("books_statements", "books_statements", "sent"), aud)
flags = {t["name"]: bool(t.get("write")) for t in B.CHIP_TOOLS}
check("the email tool is a write tool; the statements tool is not",
      flags == {"books_report": False, "books_decide": True, "books_statements": False,
                "books_email_statements": True}, flags)

print("receipts post themselves")
CLASSIFIED = []
B.CLASSIFY = lambda r: CLASSIFIED.append(r["vendor"]) or {"acct": 1700, "name": "Example welder"}


def receipt(n, **kw):
    row = dict(mode="2026", n=n, source="email", source_id=f"gmail:ex{n}", status="logged", date="2026-11-20",
               vendor="Example Feed Store", total_cents=12345, tax_cents=None, card="4242", line="16", items="FEED 50LB",
               note="", why=None, created="2026-11-20T10:00:00", kind="purchase", enterprise=None)
    row.update(kw)
    c.execute(f"INSERT INTO receipts ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    c.commit()
    return f"email:gmail:ex{n}"


def jcount(book=2026):
    return c.execute("SELECT count(*) FROM ledger_entries WHERE book=?", (book,)).fetchone()[0]


def last_lines(book=2026):
    e = c.execute("SELECT * FROM ledger_entries WHERE book=? ORDER BY j DESC LIMIT 1", (book,)).fetchone()
    return e, [tuple(x) for x in c.execute("SELECT acct, debit, credit FROM ledger_lines WHERE entry=? ORDER BY pos",
                                           (e["id"],))]


k1 = receipt(1)
n0 = jcount()
said, touched = B.sync_receipts(c, keys={k1}, today=TODAY)
e, lns = last_lines()
check("a logged receipt posts: Dr feed, Cr owner contributions, funding = his listed card",
      jcount() == n0 + 1 and lns == [(5010, 12345, 0), (3010, 0, 12345)] and e["funding"] == "Example Visa ...4242"
      and e["receipt"] == "2026 #1" and said and "in the books as 2026 J" in said[0], (lns, e and e["funding"], said))
B.sync_receipts(c, today=TODAY)
check("syncing again posts nothing", jcount() == n0 + 1)
c.execute("UPDATE receipts SET total_cents=13000 WHERE n=1 AND mode='2026'")
c.commit()
said, _ = B.sync_receipts(c, keys={k1}, today=TODAY)
rev = c.execute("SELECT * FROM ledger_entries WHERE book=2026 ORDER BY j DESC LIMIT 1 OFFSET 1").fetchone()
e, lns = last_lines()
check("a changed total: the old entry is reversed (same date) and the new one posted",
      jcount() == n0 + 3 and rev["description"].startswith("Reverses J") and rev["date"] == "2026-11-20"
      and lns == [(5010, 13000, 0), (3010, 0, 13000)], (said, rev and rev["description"], lns))
c.execute("UPDATE receipts SET status='void' WHERE n=1 AND mode='2026'")
c.commit()
B.sync_receipts(c, keys={k1}, today=TODAY)
net = c.execute("SELECT sum(l.debit - l.credit) FROM ledger_lines l JOIN ledger_entries e ON e.id=l.entry WHERE "
                "e.receipt='2026 #1' AND l.acct=5010").fetchone()[0]
check("a void reverses it: nothing of the receipt is left in feed", jcount() == n0 + 4 and net == 0, (jcount(), net))
k2 = receipt(2, vendor="Example Welding Supply", total_cents=250000, line="14", items="WELDER 1")
said, _ = B.sync_receipts(c, keys={k2}, today=TODAY)
reg = c.execute("SELECT * FROM ledger_assets WHERE source='receipt'").fetchone()
d = c.execute("SELECT * FROM ledger_decisions WHERE source='receipt-capital'").fetchone()
check("a capital receipt: classified once, debited to the asset account, a register row (in service on the receipt "
      "date, the policy life) and a D-item to confirm",
      CLASSIFIED == ["Example Welding Supply"] and last_lines()[1][0] == (1700, 250000, 0) and reg
      and reg["acct"] == 1700 and reg["life_years"] == 7 and reg["in_service"] == "2026-11-20" and d
      and d["status"] == "open" and "D" in said[0], (said, reg and dict(reg)))
B.sync_receipts(c, today=TODAY)
check("the classification is remembered (no second model call)", CLASSIFIED == ["Example Welding Supply"])
c.execute("UPDATE receipts SET total_cents=240000 WHERE n=2 AND mode='2026'")
c.commit()
B.sync_receipts(c, keys={k2}, today=TODAY)
regs = [dict(x) for x in c.execute("SELECT id, status, cost FROM ledger_assets WHERE source='receipt' ORDER BY id")]
check("a corrected capital receipt (same account): its register row stays and takes the new cost, no second row",
      [(x["id"], x["status"], x["cost"]) for x in regs] == [(regs[0]["id"], "booked", 240000)], regs)
k3 = receipt(3, vendor="Example Odd Shop", total_cents=4000, line="32")
B.sync_receipts(c, keys={k3}, today=TODAY)
check("an 'other' receipt goes to 5160 Other expenses (made for it) with a D-item to classify",
      last_lines()[1][0] == (5160, 4000, 0) and B.accounts(c)[5160]["schedf"] == "Sch F line 32"
      and c.execute("SELECT 1 FROM ledger_decisions WHERE source='receipt-other'").fetchone(), last_lines()[1])
k4 = receipt(4, vendor="Example Feed Store", total_cents=6000, enterprise="Eggs", date="2026-12-01")
B.sync_receipts(c, keys={k4}, today=TODAY)
ln = c.execute("SELECT enterprise, enterprise_by FROM ledger_lines WHERE entry=(SELECT max(id) FROM ledger_entries) "
               "AND debit > 0").fetchone()
check("the reading's enterprise is on the posted line, marked as Chip's", tuple(ln) == ("Eggs", "chip"), tuple(ln))
n25 = jcount(2025)
receipt(1, mode="2025", source_id="gmail:old1", date="2025-12-20")
B.sync_receipts(c, today=TODAY)
check("a receipt in the 2025 book (Ambrook's record) isn't posted; a D-item asks",
      jcount(2025) == n25 and c.execute("SELECT 1 FROM ledger_decisions WHERE source='receipt-early-book'").fetchone())
c.execute("UPDATE receipts SET mode='2027', n=1 WHERE mode='2026' AND n=4")
c.commit()
said, touched = B.sync_receipts(c, keys={k4}, today=TODAY)
j27 = [tuple(x) for x in c.execute("SELECT j, type, source FROM ledger_entries WHERE book=2027 ORDER BY j")]
check("a receipt moved to another book: reversed in the old book, posted in the new (the 2027 book opens first: "
      "J1 the 2026 closing, J2 the receipt, J3 carries the 2026 reversal forward)",
      2026 in touched and 2027 in touched and [x[1:] for x in j27] == [("Opening", "carry"), ("Purchase", "receipt"),
                                                                      ("Opening", "carry")]
      and any("moved to the 2027 book" in x for x in said) and any("2027 J3 carries forward" in x for x in said)
      and not B.carry_forward(c, 2027), (said, touched, j27))
receipt(5, vendor="Northwind Credit", total_cents=30000, line="21b", status="held", why="not a receipt")
receipt(6, vendor="Acme Credit Bank", total_cents=45000, line="21b", status="held", why="not a receipt")
B.sync_receipts(c, today=TODAY)
ds = {r["source_id"]: r["status"] for r in c.execute("SELECT * FROM ledger_decisions WHERE source='receipt-loan'")}
check("a held loan statement opens a D-item; one for a loan not in the books waits",
      ds == {"email:gmail:ex5": "waiting", "email:gmail:ex6": "open"}, ds)
receipt(9, vendor="Northwind Credit", total_cents=31000, line="21b", status="held", why="a loan statement (D9)")
B.sync_receipts(c, today=TODAY)
check("a held statement whose reason names a D-item opens no second one",
      not c.execute("SELECT 1 FROM ledger_decisions WHERE source_id='email:gmail:ex9'").fetchone())
B.add_account(c, 2320, "Northwind loan - example tractor", "Liability", "", source=SRC)
B.sync_receipts(c, today=TODAY)
st5 = c.execute("SELECT status FROM ledger_decisions WHERE source_id='email:gmail:ex5'").fetchone()[0]
check("a waiting loan D-item opens once its lender's loan account is in the books", st5 == "open", st5)
legacy = B.post(c, 2026, type="Purchase", date="2026-11-21", funding="Card ...1111", description="x",
                lines=[L(5040, 10), L(3010, cr=10)], source="receipt", source_id="2026 #7", receipt="2026 #7")[0]
c.commit()
receipt(7, total_cents=1000, line="28", card="1111", date="2026-11-21")
n1 = jcount()
B.sync_receipts(c, today=TODAY)
check("a receipt posted before the link table is linked, not posted again", jcount() == n1 and c.execute(
      "SELECT 1 FROM ledger_receipt_posts WHERE entry=?", (legacy,)).fetchone(), jcount() - n1)
check("every entry still balances", not B.verify(c), B.verify(c))

print("receipts' own path posts too")
cfg = R.load_config()
tail = R._refresh(c, cfg, "2026", [8]) if receipt(8, total_cents=777, date="2026-11-25") else ""
check("_refresh posts the receipt and says so in the reply tail", "in the books as 2026 J" in tail, tail)

def boom(*a, **k):
    raise RuntimeError("model down")


B.CLASSIFY = boom
k10 = receipt(10, vendor="Example Saw Shop", total_cents=150000, line="14", items="SAW 1", date="2026-11-26")
B.sync_receipts(c, keys={k10}, today=TODAY)
check("a capital receipt the model can't read goes to 1610 (materials not in service) for him to correct",
      last_lines()[1][0] == (1610, 150000, 0), last_lines()[1])
print("cattle: beef to 1200 (inventory), breeding to 1500, a mixed receipt split per animal")
B.add_account(c, 1500, "Livestock - breeding herd (cattle)", "Asset", "", source=SRC)
B.CLASSIFY = lambda r: {"acct": 1200, "name": "Steer calf - Example Cattle Co", "parts": []}
k20 = receipt(20, vendor="Example Cattle Co", total_cents=190000, line="14", items="1 STEER CALF", date="2026-11-27",
              card=None)
said, _ = B.sync_receipts(c, keys={k20}, today=TODAY)
e, lns = last_lines()
nreg = c.execute("SELECT count(*) FROM ledger_assets WHERE source='receipt' AND source_id LIKE 'email:gmail:ex20 %'"
                 ).fetchone()[0]
ent = c.execute("SELECT enterprise FROM ledger_lines WHERE entry=? AND acct=1200", (e["id"],)).fetchone()
d20 = c.execute("SELECT question FROM ledger_decisions WHERE source='receipt-capital' AND source_id LIKE "
                "'email:gmail:ex20 %'").fetchone()
check("a steer calf: Dr 1200 livestock held for sale (made if missing), Freezer beef, no register row, a D-item "
      "that says it isn't depreciated",
      lns == [(1200, 190000, 0), (3010, 0, 190000)] and nreg == 0 and ent and ent[0] == "Freezer beef"
      and B.accounts(c)[1200]["type"] == "Asset" and d20 and "not depreciated" in d20[0], (lns, nreg, said))
B.CLASSIFY = lambda r: {"acct": 1500, "name": "Heifer - Example Cattle Co", "parts": []}
k21 = receipt(21, vendor="Example Cattle Co", total_cents=210000, line="14", items="1 HEIFER", date="2026-11-27")
B.sync_receipts(c, keys={k21}, today=TODAY)
reg21 = c.execute("SELECT * FROM ledger_assets WHERE source_id LIKE 'email:gmail:ex21 %'").fetchall()
check("a heifer: Dr 1500 breeding cattle and one register row, not depreciated yet",
      last_lines()[1][0] == (1500, 210000, 0) and len(reg21) == 1 and reg21[0]["life_years"] is None, last_lines()[1])
B.CLASSIFY = lambda r: {"acct": 1500, "name": "Two bulls - Example Cattle Co", "parts": [
    {"acct": 1200, "cents": 180000, "name": "Bull calf X9 (to be castrated) - Example Cattle Co"},
    {"acct": 1500, "cents": 230000, "name": "Herd bull X10 - Example Cattle Co"}]}
k22 = receipt(22, vendor="Example Cattle Co", total_cents=410000, line="14", items="2 BULLS", date="2026-11-27")
n22 = jcount()
said, _ = B.sync_receipts(c, keys={k22}, today=TODAY)
e, lns = last_lines()
reg22 = c.execute("SELECT * FROM ledger_assets WHERE source_id LIKE 'email:gmail:ex22 %'").fetchall()
ents = dict(c.execute("SELECT acct, enterprise FROM ledger_lines WHERE entry=? AND debit > 0", (e["id"],)).fetchall())
check("a mixed receipt: one entry, a debit per account (1200 Freezer beef, 1500 Breeding), one register row for the "
      "breeding bull only, the totals tie",
      jcount() == n22 + 1 and sorted(lns) == [(1200, 180000, 0), (1500, 230000, 0), (3010, 0, 410000)]
      and len(reg22) == 1 and reg22[0]["acct"] == 1500 and reg22[0]["cost"] == 230000
      and ents == {1200: "Freezer beef", 1500: "Cow-calf"}, (lns, [dict(x) for x in reg22], ents, said))
B.sync_receipts(c, today=TODAY)
check("syncing the cattle receipts again posts nothing", jcount() == n22 + 1)
c.execute("UPDATE receipts SET asset_parts=? WHERE mode='2026' AND n=22",
          ('[{"acct": 1200, "cents": 100, "name": "x"}, {"acct": 1500, "cents": 100, "name": "y"}]',))
c.commit()
B.sync_receipts(c, keys={k22}, today=TODAY)
check("a split that doesn't add up to the total isn't used: the whole receipt goes to the main account",
      last_lines()[1][:1] == [(1500, 410000, 0)], last_lines()[1])
c.execute("UPDATE receipts SET status='void' WHERE mode='2026' AND n=2")
c.commit()
B.sync_receipts(c, today=TODAY)
left = c.execute("SELECT status FROM ledger_assets WHERE source_id LIKE 'email:gmail:ex22 %' ORDER BY id DESC"
                 ).fetchone()
check("voiding receipt #2 leaves #22's register row alone (the key match needs the space)",
      left and left["status"] == "booked", left and dict(left))
check("every entry still balances", not B.verify(c), B.verify(c))
from skills import llm  # noqa: E402
from skills.herd import store as H  # noqa: E402
hc = H.connect()
H.add_animal(hc, {"tag": "X9", "species": "cattle", "sex": "bull",
                  "notes": "Still intact; the vet visit is booked."}, source="test")
hc.commit()
hc.close()
SEEN = []
real_cj, B.CLASSIFY = llm.claude_json, None
llm.claude_json = lambda msgs, schema, **k: SEEN.append((msgs[0]["content"], schema)) or {
    "acct": 1500, "name": "Two bulls", "parts": [{"acct": 1200, "amount": 1800.5, "name": "Bull calf X9"},
                                                 {"acct": 1500, "amount": 2299.5, "name": "Herd bull X10"},
                                                 {"acct": 4010, "amount": 1, "name": "not an asset account"}]}
got = B.classify_capital(c.execute("SELECT * FROM receipts WHERE mode='2026' AND n=22").fetchone())
llm.claude_json = real_cj
check("the classifier is shown the herd book's plans, has 1200 to choose, and its parts come back in cents "
      "(an account outside the list dropped)",
      SEEN and "vet visit is booked" in SEEN[0][0] and 1200 in SEEN[0][1]["properties"]["acct"]["enum"]
      and got["parts"] == [{"acct": 1200, "cents": 180050, "name": "Bull calf X9"},
                           {"acct": 1500, "cents": 229950, "name": "Herd bull X10"}], got)

real_sync, B.sync_receipts = B.sync_receipts, boom
tail = R._refresh(c, cfg, "2026", [11]) if receipt(11, total_cents=555, date="2026-11-27") else ""
row = c.execute("SELECT status FROM receipts WHERE mode='2026' AND n=11").fetchone()
check("when the books fail, the receipt stays logged, the workbook is still written, and the reply says it "
      "wasn't posted", row["status"] == "logged" and "not posted to the books" in tail
      and os.path.exists(os.path.join(T, "out", "2026", "RANCH_Books_2026.xlsx")), tail)
B.sync_receipts = real_sync
B.sync_receipts(c, today=TODAY)
check("the next sync posts it", c.execute("SELECT 1 FROM ledger_receipt_posts WHERE receipt_key='email:gmail:ex11'")
      .fetchone())

print("entries from his words carry funding and type")
r = B.run("books_decide", {"topic": "Hay paid in cash", "answer": "I paid 300 cash for hay on the 2nd",
                           "entry": {"date": "2026-12-02", "description": "Hay, cash", "type": "Purchase",
                                     "funding": "Cash", "lines": [{"acct": 5010, "debit": 300},
                                                                  {"acct": 3010, "credit": 300}]}},
          sender=ADMIN, today=TODAY)
e = c.execute("SELECT * FROM ledger_entries WHERE description='Hay, cash'").fetchone()
check("posted with its funding and type", r.startswith("D") and e and e["funding"] == "Cash" and e["type"] == "Purchase",
      r)

d5 = c.execute("SELECT d FROM ledger_decisions WHERE source_id='email:gmail:ex5'").fetchone()[0]
pay = {"d": d5, "answer": "paid it: 250 principal and 50 interest, on the Visa",
       "entry": {"date": "2026-11-28", "description": "Northwind loan payment", "type": "Transfer",
                 "funding": "Example Visa ...4242", "lines": [{"acct": 2320, "debit": 250}, {"acct": 5140, "debit": 50},
                                                               {"acct": 3010, "credit": 300}]}}
n1 = jcount()
r = B.run("books_decide", pay, sender=ADMIN, today=TODAY)
lns = [tuple(x) for x in c.execute("SELECT acct, debit, credit FROM ledger_lines WHERE entry=(SELECT id FROM "
                                   "ledger_entries WHERE description='Northwind loan payment') ORDER BY pos")]
why = c.execute("SELECT status, why FROM receipts WHERE source_id='gmail:ex5'").fetchone()
check("his answer to a loan statement's D-item posts the payment: principal to the loan, interest to 5140",
      r.startswith(f"D{d5} recorded") and jcount() == n1 + 1 and lns == [(2320, 25000, 0), (5140, 5000, 0),
                                                                          (3010, 0, 30000)], (r, lns))
check("the statement stays held and says where its payment went",
      tuple(why) == ("held", f"a loan statement: the payment is in the books by D{d5}"), tuple(why))
r = B.run("books_decide", pay, sender=ADMIN, today=TODAY)
check("the same answer again posts nothing", r.startswith(f"D{d5} is already answered") and jcount() == n1 + 1, r)
B.sync_receipts(c, today=TODAY)
check("and the sync doesn't open another D-item for it",
      c.execute("SELECT count(*) FROM ledger_decisions WHERE source_id='email:gmail:ex5'").fetchone()[0] == 1)
r = B.run("books_decide", {"topic": "Beef share sale", "answer": "sold a quarter share to a neighbour for 900, check",
                           "entry": {"date": "2026-11-29", "description": "Quarter beef share", "type": "Sale",
                                     "funding": "Check", "lines": [{"acct": 1010, "debit": 900},
                                                                   {"acct": 4010, "credit": 900,
                                                                    "enterprise": "Freezer beef"}]}},
          sender=ADMIN, today=TODAY)
ln = c.execute("SELECT l.enterprise FROM ledger_lines l JOIN ledger_entries e ON e.id=l.entry WHERE "
               "e.description='Quarter beef share' AND l.acct=4010").fetchone()
check("a sale from his words: income to 4010 on its enterprise, the check to 1010",
      r.startswith("D") and ln and ln[0] == "Freezer beef", r)
r = B.run("books_decide", {"topic": "Owner draw", "answer": "I kept 100 of the share money",
                           "entry": {"date": "2026-11-30", "description": "Owner draw from share money",
                                     "type": "Transfer", "lines": [{"acct": 3020, "debit": 100},
                                                                   {"acct": 1010, "credit": 100}]}},
          sender=ADMIN, today=TODAY)
check("an owner draw from his words: Dr 3020, Cr 1010", r.startswith("D") and c.execute(
      "SELECT 1 FROM ledger_entries WHERE description='Owner draw from share money'").fetchone(), r)
check("every entry still balances", not B.verify(c), B.verify(c))

said, _ = B.sync_receipts(c, today=TODAY)
check("a full sync with nothing changed says nothing (the nightly digest stays quiet)", said == [], said)
cf0 = S.build(c, ["cash_flow"], "2026-01-01", "2026-11-30", today=TODAY)["statements"][0]
dl, _ = B.add_decision(c, topic="Example 2025 loan costs", question="In the opening?", book=2026,
                       source=B.LOAN_COSTS_D[0], source_id=B.LOAN_COSTS_D[1],
                       plan={"book": 2026, "entries": [{"date": "2026-01-01", "type": "Opening", "basis": "Opening",
                                                        "funding": "Prior-period assets",
                                                        "description": "Example loan interest", "lines": [
                                                            {"acct": 3900, "debit": 51234},
                                                            {"acct": 3010, "credit": 51234}]}]})
c.commit()
r = B.run("books_decide", {"d": dl, "answer": "only 300 of it was interest",
                           "entry": {"date": "2026-12-04", "description": "2025 loan interest, his figure",
                                     "type": "Adjustment", "lines": [{"acct": 3900, "debit": 300},
                                                                     {"acct": 3010, "credit": 300}]}},
          sender=ADMIN, today=TODAY)
e = c.execute("SELECT * FROM ledger_entries WHERE description='2025 loan interest, his figure'").fetchone()
bases = {x[0] for x in c.execute("SELECT basis FROM ledger_lines WHERE entry=?", (e["id"],))} if e else set()
cf1 = S.build(c, ["cash_flow"], "2026-01-01", "2026-11-30", today=TODAY)["statements"][0]
check("his own figure for an opening D-item posts as an opening adjustment (type, basis and date from the D-item); "
      "the bridge counts it and the year's cash flows don't move",
      e and e["type"] == "Opening" and e["date"] == "2026-01-01" and bases == {"Opening"}
      and B.bridge_2025(c)["loan_open"] == 30000 and cf1["sources"] == cf0["sources"] and cf1["tie"],
      (r, e and dict(e), bases))

print("loans")
t = B.report(c, "loans", 2026, today=TODAY)
check("each loan's balance, principal and interest", "2320 Northwind loan - example tractor: balance -$250.00; principal paid $250.00, interest $50.00" in t
      and "2310 Acme Credit loan - example trailer: balance $4,600.00; "
      "principal paid $400.00, interest $25.00 in 2026; last payment 2026-07-01" in t, t)

print("a loan kept out of the books")
dk, _ = B.add_decision(c, topic="Example notes as equity", question="Keep the loan?", book=2026, source="t",
                       source_id="keep-out", plan={"book": 2026, "entries": [{
                           "date": "2026-01-01", "type": "Adjustment", "basis": "Opening", "funding": "Owner personally",
                           "description": "Example loan treated as his personal debt", "lines": [
                               {"acct": 2310, "debit": 460000}, {"acct": 3010, "credit": 460000}]}]})
B.decide(c, dk, answer="count it as money put in", accept=True, today=TODAY)
B.post(c, 2025, type="Purchase", date="2025-08-01", funding="-", description="example 2025 loan (Ambrook's book)",
       lines=[L(1710, 5000), L(2310, cr=5000)], source="test", source_id="2025 loan")   # each book stands alone
c.commit()
f0 = B.funding(c, 2026)
receipt(12, vendor="Acme Credit Bank", total_cents=45000, line="21b", status="held", why="not a receipt")
B.sync_receipts(c, today=TODAY)
why = c.execute("SELECT why FROM receipts WHERE mode='2026' AND n=12").fetchone()[0]
check("a statement from a lender whose loan was taken out of the books opens no D-item and says why",
      why == f"a loan statement; that loan is kept out of the books (D{dk})" and not c.execute(
          "SELECT 1 FROM ledger_decisions WHERE source_id='email:gmail:ex12'").fetchone(), why)
check("the opening reclass isn't a 2026 contribution in the funding tie-out",
      "Owner personally" not in f0["unlisted"] and all(f != "Owner personally" for f, _ in f0["rows"]), f0)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import books_import as BI  # noqa: E402
nP, probsP = BI.prove_workbook(B.write_workbook(c, 2026), os.path.join(T, "proofReclass"))
check("the workbook's funding tie-out formulas leave the opening reclass out too (LibreOffice recalculation = code)",
      nP > 0 and not probsP, probsP[:3])

print("the monthly email's books section")
f = R.report_facts(2026, 11, cfg)
subject, body = R.report_text(f)
check("from the journal: the month and the year to date in both views, open decisions",
      f.get("books") and "The books (from the journal; GAAP accrual | cash view):" in body and "- Year to date:" in body
      and "Month-end checklist:" in body and "Open decisions:" in body, body[-900:])
MAIL.clear()
R.send_report(2026, 11)
msg = message_from_bytes(base64.urlsafe_b64decode(MAIL[0]), policy=policy.default)
att = [p.get_filename() for p in msg.iter_attachments()]
check("the report email attaches the year-to-date statements", any(a and a.endswith(".pdf") for a in att), att)

if FAILS:
    print("\nFAILED:")
    for x in FAILS:
        print("  " + x)
    sys.exit(1)
print("\nall checks passed")
