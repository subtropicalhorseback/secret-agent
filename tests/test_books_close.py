"""Books Build 3a (4 Dec 2026): the contractor list for Acme and the month-end checklist.

Contractors: payments for services listed by payee (date, method, J-number) from the book's contractor list
(an input kind, carried into the next book); goods aren't listed; a removal and its reversal net out; a payee
is added on his word through books_decide `contractors` (one D, a repeat posts nothing).
Checklist (in the monthly email): depreciation posted and tied, suspense, receipts posted / held, decisions,
ranch hours, and a closed year not yet locked.

Invented books throughout: every payee, amount and date is made up. Standalone, no pytest, no network;
every path temp. Exits non-zero on failure.
"""
import os
import sys
import tempfile
from datetime import date, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["CHIP_BOOKS_CONFIG"] = os.path.join(ROOT, "config", "books.example.yaml")
T = tempfile.mkdtemp(prefix="books_close_")
CFG = os.path.join(T, "receipts.yaml")
open(CFG, "w").write("forward_from:\n  - owner@example.com\nreport_to: owner@example.com\n")
os.environ.update({"CHIP_RECEIPTS_DB": os.path.join(T, "r.db"), "CHIP_RECEIPTS_DIR": os.path.join(T, "out"),
                   "CHIP_RECEIPTS_FILES": os.path.join(T, "files"), "CHIP_RECEIPTS_CONFIG": CFG,
                   "CHIP_GOOGLE_DB": os.path.join(T, "google.db"), "CHIP_TRACE_LOG": os.path.join(T, "trace.log"),
                   "CHIP_HERD_DB": os.path.join(T, "herd.db")})

from skills import books as B  # noqa: E402
from skills import books_statements as S  # noqa: E402
from skills import hours as H  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        print(f"        {str(detail)[:700]}")
        FAILS.append(f"{name}: {str(detail)[:400]}")


def L(acct, dr=0, cr=0, basis="Both"):
    return {"acct": acct, "debit": dr, "credit": cr, "basis": basis}


c = B.connect()
SRC = "RANCH_Books_2026.xlsx"
for a, n, t in [(1010, "Checks not yet deposited", "Asset"), (1600, "Fencing", "Asset"), (1700, "Equipment", "Asset"),
                (1890, "Accumulated depreciation", "Asset (contra)"), (1900, "Suspense", "Asset"),
                (3010, "Owner contributions", "Equity"), (3900, "Accumulated deficit", "Equity"),
                (5010, "Feed", "Expense"), (5050, "Repairs", "Expense"), (5110, "Depreciation", "Expense")]:
    B.add_account(c, a, n, t, "", source=SRC)
c.execute("INSERT INTO ledger_inputs (book, key, label, value, kind, pos) VALUES (2026, 'reporting_date', "
          "'Reporting date', '2026-10-31', 'input', 4)")
c.execute("INSERT INTO ledger_assets (book, pos, name, acct, cost, in_service, life_years, status, source, source_id) "
          "VALUES (2026, 1, 'Example tractor', 1700, 840000, '2025-11-10', 7, 'booked', 'test', 'A1')")
P = lambda sid, d, desc, lines, typ="Purchase", fund="Cash", ref="": B.post(  # noqa: E731
    c, 2026, type=typ, date=d, description=desc, source="test", source_id=sid, lines=lines, funding=fund, ref=ref)
P("J1", "2026-01-01", "Opening", [L(1700, 840000, basis="Opening"), L(1890, cr=10000, basis="Opening"),
                                  L(3010, cr=830000, basis="Opening")], "Opening", "-")
P("J2", "2026-05-10", "Example Fence Co - fence work (capitalized)", [L(1600, 300000), L(3010, cr=300000)])
P("J3", "2026-08-02", "Example Fence Co - gate repair", [L(5050, 50000), L(3010, cr=50000)], fund="Card ...1111")
P("J4", "2026-06-01", "Example Fencing Supply - wire", [L(1600, 20000), L(3010, cr=20000)])
P("J5", "2026-07-01", "Example Hay Seller - hay", [L(5010, 40000), L(3010, cr=40000)])
P("J6", None, "Example Hand - day labor", [L(5050, 15000), L(3010, cr=15000)], fund="Not shown")
P("J7", "2026-09-01", "Example Welder - repair", [L(5050, 20000), L(3010, cr=20000)])
P("J8", "2026-09-03", "Example Welder - repair", [L(3010, 20000), L(5050, cr=20000)], ref="Reverses J7")
P("J9", "2026-09-03", "Example Welder - repair (corrected)", [L(5050, 22000), L(3010, cr=22000)])
P("J10", "2026-10-01", "Example Hand - removed from the books (D1)", [L(3010, 15000), L(5050, cr=15000)],
  "Adjustment", "-")
P("J11", "2026-10-02", "Example Hand - back in the books (D2)", [L(5050, 15000), L(3010, cr=15000)], "Adjustment", "-")
P("J12", "2026-11-05", "Unmatched card charge", [L(1900, 4237), L(3010, cr=4237)], fund="Card ...2222")
c.commit()

print("the contractor list")
check("a payee is added to the book's list", B.add_contractor(c, 2026, "Example Fence Co", "fence and gate work", "test")
      == "added Example Fence Co to the 2026 contractor list")
B.add_contractor(c, 2026, "Example Hand", "day labor", "test")
check("the same payee twice is one row", "already" in B.add_contractor(c, 2026, "example fence co", "", "test"))
rows = {r["name"]: r for r in B.contractors(c, 2026)}
fc = rows["Example Fence Co"]
check("services by payee: both payments, by date, with method and J-number",
      fc["total"] == 350000 and [(p["j"], p["date"], p["funding"]) for p in fc["payments"]] ==
      [(2, "2026-05-10", "Cash"), (3, "2026-08-02", "Card ...1111")] and not fc["adjusted"], fc)
check("a payee whose name only starts the same is not counted (Example Fencing Supply)", fc["total"] == 350000)
eh = rows["Example Hand"]
check("an undated payment is listed; its removal and reversal net out", eh["total"] == 15000
      and [p["j"] for p in eh["payments"]] == [6] and not eh["adjusted"], eh)
txt = "\n".join(B.contractors_text(c, 2026))
check("the text for Acme: payee, service, total, each payment; goods not listed",
      "Example Fence Co (fence and gate work): $3,500.00 - 10 May 2026, Cash, J2; 2 Aug 2026, Card ...1111, J3" in txt
      and "Example Hand (day labor): $150.00 - undated, Not shown, J6" in txt and "Hay" not in txt.split("Total")[0]
      and "Total $3,650.00" in txt and "Goods (hay, feed, parts) aren't services" in txt, txt)
check("books_report contractors", B.report(c, "contractors", 2026) == txt)
part = "\n".join(B.contractors_text(c, 2026, "2026-06-01", "2026-12-31"))
check("a period: payments outside it aren't counted", "Example Fence Co (fence and gate work): $500.00" in part, part)

print("added on his word (books_decide contractors)")
words = dict(answer="Example Welder does our welding repairs; put him on the list for Acme", topic="Contractor: welder",
             contractors=[{"name": "Example Welder", "service": "welding repairs"}], today=date(2026, 12, 4))
res = B.record(c, **words)
check("one D recorded, the payee added", res.startswith("D1 recorded") and "added Example Welder" in res, res)
check("the same request again posts nothing", B.record(c, **words).startswith("Already recorded as D1"))
wl = {r["name"]: r for r in B.contractors(c, 2026)}["Example Welder"]
check("a receipt's reversal and its corrected version: the corrected one is the payment",
      wl["total"] == 22000 and [p["j"] for p in wl["payments"]] == [9], wl)
check("a contractor needs a name", B.record(c, answer="x", topic="x", contractors=[{"name": ""}]).startswith(
    "Not recorded"))

print("the month-end checklist")
B.month_end(c, date(2026, 11, 30))
c.execute("INSERT INTO receipts (mode, n, source, source_id, status, kind, created) VALUES "
          "('2026', 1, 'photo', 'a1', 'logged', 'purchase', '2026-11-20T10:00')")
c.execute("INSERT INTO receipts (mode, n, source, source_id, status, kind, why, created) VALUES "
          "('2026', 2, 'photo', 'a2', 'held', 'purchase', 'a loan statement', '2026-11-21T10:00')")
B.add_decision(c, topic="Example question", question="?", rank=5, source="test", source_id="q1")
c.commit()
H.log(H.connect(), "Pat", "fencing", 3, "2026-11-12", now=datetime(2026, 12, 1, 7, 0))
H.start(H.connect(), "Pat", "feeding", now=datetime(2026, 12, 1, 8, 0))
cl = B.checklist(c, 2026, 11)
txt = "\n".join(f"{'done' if ok else 'to do'}: {t}" for ok, t in cl)
check("depreciation posted through the month end and tied", "done: Depreciation posted through 30 Nov 2026; 5110 and "
      "1890 tie to the register" in txt, txt)
check("suspense holds $42.37", "to do: Suspense (1900) holds $42.37 not yet resolved" in txt, txt)
check("a logged receipt with no entry, and a held one", "to do: 1 logged receipt not posted to the books yet" in txt
      and "to do: 1 receipt held for you" in txt, txt)
check("decisions: one to ask, one waiting", "to do: Open decisions: 1 to ask you" in txt, txt)
check("ranch hours for the month, with the open session", "Ranch hours logged in November 2026: 3 h by 1 person; "
      "1 session still open" in txt, txt)
check("no year-lock line while 2027 isn't open", "not locked" not in txt, txt)
cl = B.checklist(c, 2026, 12)
check("December before its month end: depreciation not posted yet", any(not ok and "only through 30 Nov 2026" in t
                                                                         for ok, t in cl), cl)

print("into the next year")
B.post(c, 2027, type="Purchase", date="2027-01-03", description="Example Fence Co - new gate", source="test",
       source_id="J2027-1", lines=[L(1600, 60000), L(3010, cr=60000)], funding="Cash")
c.commit()
k27 = c.execute("SELECT label, note, kind FROM ledger_inputs WHERE book=2027 AND kind='contractor' ORDER BY pos").fetchall()
check("the contractor list carries into the new book, services included",
      [tuple(r) for r in k27] == [("Example Fence Co", "fence and gate work", "contractor"),
                                  ("Example Hand", "day labor", "contractor"),
                                  ("Example Welder", "welding repairs", "contractor")], [tuple(r) for r in k27])
check("2027's payments are 2027's", {r["name"]: r["total"] for r in B.contractors(c, 2027)}["Example Fence Co"] == 60000)
lock_d = c.execute("SELECT d FROM ledger_decisions WHERE source='year-lock' AND source_id='2026'").fetchone()["d"]
cl27 = "\n".join(t for ok, t in B.checklist(c, 2027, 1))
cl26 = "\n".join(t for ok, t in B.checklist(c, 2026, 12))
check("a closed year waits for his lock: named with its D in both books' checklists",
      f"The 2026 book is not locked yet (D{lock_d}, waiting on Acme)" in cl27
      and f"The 2026 book is not locked yet (D{lock_d}, waiting on Acme)" in cl26, (cl27, cl26))

print("in the monthly email")
m = S.month_summary(c, 2026, 11)
body = "\n".join(S.summary_lines(m, "November 2026"))
check("the books section ends with the checklist", "Month-end checklist:" in body
      and "- [to do] Suspense (1900) holds $42.37" in body and "- [done] Depreciation posted" in body, body)

print()
if FAILS:
    print(f"{len(FAILS)} FAILED:")
    for f in FAILS:
        print("  " + f)
    sys.exit(1)
print("all passed")
