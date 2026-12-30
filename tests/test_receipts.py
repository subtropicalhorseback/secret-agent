"""Ranch receipts (3 Dec 2026): a local record and one PDF per receipt in a month folder,
plus a spreadsheet per year with every item as printed and dated notes. Code checks every
field and holds what fails; copies are caught; changes rename or move the PDF; mail is a
receipt only from the admin's own authenticated addresses AND when it reads as one; Chip's
tools answer only the admin's own phone; books by year ("Q4 #N" = 2026 #N); same purchases merge.

Standalone, no pytest, no network: the model and Gmail stubbed, invented receipts,
every path temp. Exits non-zero on failure.
"""
import asyncio
import base64
import io
import os
import re
import sys
import tempfile
from datetime import date
from urllib.parse import unquote

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.environ["CHIP_BOOKS_CONFIG"] = os.path.join(ROOT, "config", "books.example.yaml")
T = tempfile.mkdtemp(prefix="receipts_")
CFG = os.path.join(T, "receipts.yaml")
open(CFG, "w").write("year: 2030\nforward_from:\n  - owner@example.com\n  - owner2@example.org\n")
for k, v in {"CHIP_RECEIPTS_CONFIG": CFG, "CHIP_RECEIPTS_DB": os.path.join(T, "r.db"),
             "CHIP_RECEIPTS_FILES": os.path.join(T, "originals"), "CHIP_RECEIPTS_DIR": os.path.join(T, "out"),
             "CHIP_GOOGLE_DB": os.path.join(T, "google.db")}.items():
    os.environ[k] = v

from PIL import Image  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

import chip_config  # noqa: E402
from skills import receipts as rc  # noqa: E402
from skills import llm  # noqa: E402


def _no_model(*a, **k):
    raise RuntimeError("no model calls in this test")


llm.gemini_sync = _no_model        # the injection screen falls back to its patterns (30 Dec 2026: it had called Google)

FAILS = []
LIVE = date(2030, 1, 6)
ADMIN = chip_config.ADMIN_PHONE
OTHER = next(p for p in chip_config.USERS_FULL if p != ADMIN)


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        print(f"        {str(detail)[:400]}")
        FAILS.append(f"{name}: {str(detail)[:400]}")


READS = []


def reading(**kw):
    base = {"is_receipt": True, "date": "2030-01-03", "vendor": "Example Feed & Supply", "total": "84.12",
            "tax": "6.12", "card_last4": "4242",
            "items": [{"printed": "EXF FNC STPL 1.75 10# 2 @ 39.00", "reading": "fence staples, 1.75 inch, 10 lb",
                       "amount": "78.00"},
                      {"printed": "Work gloves", "reading": "Work gloves", "amount": "0.00"}],
            "line": "16", "unsure": []}
    base.update(kw)
    return base


def fake_extract(content):
    READS.append(content)
    x = NEXT.pop(0)
    if isinstance(x, Exception):
        raise x
    return x


rc.extract_call = fake_extract
rc.WRITES_OK = lambda: True
NEXT = []


def photo(colour):
    buf = io.BytesIO()
    Image.new("RGB", (400, 600), colour).save(buf, "JPEG")
    return buf.getvalue()


def files(book="2030"):
    """{file name: path relative to the book folder} for every file under it."""
    d = os.path.join(T, "out", book)
    out = {}
    for base, _dirs, names in os.walk(d):
        for n in names:
            out[n] = os.path.relpath(os.path.join(base, n), d)
    return out


def out(book="2030"):
    return sorted(files(book))


def tool(name, a, sender=ADMIN, today=LIVE):
    return rc.run(name, a, sender=sender, today=today)


print("photos over Signal")
SKIP = {"o:", "s:", "vault:", "receipt:", "receipts:"}
check("any caption that mentions a receipt marks it; a leading receipt: is dropped from the note",
      rc.caption_note("Receipt: feed for January", SKIP) == "feed for January"
      and rc.caption_note("receipts", SKIP) == "" and rc.caption_note("ACM receipt, feed", SKIP) == "ACM receipt, feed"
      and rc.caption_note("what is this?", SKIP) is None)
check("a caption that starts with a model or domain prefix goes where it points",
      rc.caption_note("o: what's the total on this receipt?", SKIP) is None
      and rc.caption_note("vault: receipt for the tractor", SKIP) is None
      and rc.caption_note("Note: receipt from the vet", SKIP) == "Note: receipt from the vet")
check("a caption that says it isn't a ranch receipt goes to the photo path (25 Dec)",
      all(rc.caption_note(c_, SKIP) is None for c_ in (
          "Only showing you new items for the other list, it isn't a ranch receipt",
          "receipt - not for the books", "Personal purchase, receipt attached", "receipt, don't log this one",
          "Don't use the receipt tool, just read it", "this receipt is not ranch")),
      [rc.caption_note(c_, SKIP) for c_ in ("receipt - not for the books", "this receipt is not ranch")])
check("...and real receipt captions are unchanged",
      rc.caption_note("receipt for feed buckets", SKIP) == "for feed buckets"
      and rc.caption_note("receipt 2 feed buckets", SKIP) == "receipt 2 feed buckets"
      and rc.caption_note("receipt, not sure of the date", SKIP) == ", not sure of the date"
      and rc.caption_note("ACM receipt, not the full one - page 2", SKIP) == "ACM receipt, not the full one - page 2"
      and rc.caption_note("receipt, don't log the tax separately", SKIP) is not None)
T_ = {c_: rc.caption_target(rc.caption_note(c_, SKIP)) for c_ in (
    "receipt 1", "Receipt #1", "add to receipt Q4 #1", "receipt: 1", "receipt 1, the hinges went back",
    "receipt 2 feed buckets", "receipt: 2 feed buckets", "receipt for #9 halter", "50 boards receipt")}
check("a caption names a receipt only as 'receipt 1' at a stop, 'receipt #1', 'Q4 #1' or the bare number; "
      "a quantity or an animal's #3 is not a receipt number, and naming one alone leaves no note",
      T_ == {"receipt 1": (1, ""), "Receipt #1": (1, ""), "add to receipt Q4 #1": (1, ""), "receipt: 1": (1, ""),
             "receipt 1, the hinges went back": (1, "receipt 1, the hinges went back"),
             "receipt 2 feed buckets": (None, "receipt 2 feed buckets"),
             "receipt: 2 feed buckets": (None, "2 feed buckets"), "receipt for #9 halter": (None, "for #9 halter"),
             "50 boards receipt": (None, "50 boards receipt")}, T_)
NEXT.append(reading())
r = rc.photo_reply([(photo("white"), "image/jpeg", "a.jpg")], "feed", today=LIVE)
check("a good receipt is logged and filed as one PDF in its month folder, one line back",
      r.startswith("Logged 2030 #1: Example Feed & Supply, 3 Jan, $84.12, Feed.")
      and files().get("0001 2030-01-03 Example Feed & Supply 84.12.pdf") ==
      os.path.join("01 January", "0001 2030-01-03 Example Feed & Supply 84.12.pdf")
      and "Filed in syncthing/receipts/2030/01 January." in r and "receipt: fix" not in r, (r, files()))
pdf = open(os.path.join(T, "out", "2030", "01 January", "0001 2030-01-03 Example Feed & Supply 84.12.pdf"),
           "rb").read()
check("the photo became a PDF", pdf.startswith(b"%PDF"))
r = rc.photo_reply([(photo("white"), "image/jpeg", "a.jpg")], "", today=LIVE)
check("the same photo again is caught without a model call", r.startswith("Already have that one: 2030 #1") and not NEXT,
      r)
NEXT.append(reading(date="2028-06-28"))
r = rc.photo_reply([(photo("grey"), "image/jpeg", "b.jpg")], "", today=LIVE)
check("a receipt dated before last year's book is held with the reason, not filed",
      r.startswith("Held 2030 #2") and "the books take 2029 or 2030 dates" in r and "Tell me what's right" in r
      and len([f for f in out() if f.endswith(".pdf")]) == 1, r)
txt, _ = rc.command("fix 2 date 2030-01-04", today=LIVE)
check("fixing the date clears that hold, and the same vendor and total a day apart asks if it's the same purchase",
      txt.startswith("Changed 2030 #2") and "still held: looks like the same purchase as 2030 #1" in txt, txt)
txt, _ = rc.command("log 2", today=LIVE)
check("'log it' (a separate purchase) logs and files it", txt.startswith("Logged 2030 #2") and
      any(f.startswith("0002 2030-01-04") for f in out()), (txt, out()))
NEXT.append(reading())
r = rc.photo_reply([(photo("black"), "image/jpeg", "c.jpg")], "", today=LIVE)
check("same vendor, date and total as an earlier one is held as a likely copy",
      r.startswith("Held 2030 #3") and "same vendor, date and total as 2030 #1" in r, r)
txt, _ = rc.command("log 3", today=LIVE)
check("log N logs a held one past a soft check", txt.startswith("Logged 2030 #3"), txt)
txt, _ = rc.command("void 3", today=LIVE)
check("void renames its PDF ... VOID.pdf", "Voided 2030 #3" in txt and any(f.endswith(" VOID.pdf") for f in out()),
      (txt, out()))
txt, _ = rc.command("fix 1 vendor Example Ranch Supply", today=LIVE)
check("a change renames the PDF to match", txt.startswith("Changed 2030 #1") and
      "0001 2030-01-03 Example Ranch Supply 84.12.pdf" in out() and
      "0001 2030-01-03 Example Feed & Supply 84.12.pdf" not in out(), (txt, out()))
txt, _ = rc.command("fix 1 line 99", today=LIVE)
check("a bad field is refused with the reason", txt.startswith("Not changed") and "Schedule F" in txt, txt)
NEXT.append(reading(is_receipt=False))
r = rc.photo_reply([(photo("red"), "image/jpeg", "d.jpg")], "", today=LIVE)
check("not a receipt is held", r.startswith("Held 2030 #4") and "doesn't look like a receipt" in r, r)

print("items as printed, notes, and text-only cells")
check("items keep the printed text; a reading is added only where it says something new",
      rc.items_text(reading()["items"]) ==
      "EXF FNC STPL 1.75 10# 2 @ 39.00 [fence staples, 1.75 inch, 10 lb] 78.00\nWork gloves 0.00")
long_items = [{"printed": f"ITEM {k:02d} XYZ", "reading": "", "amount": f"{k}.00"} for k in range(80)]
check("up to 60 item lines are kept, not 8", rc.items_text(long_items).count("\n") == 59)
NEXT.append(reading(vendor="=HYPERLINK(\"http://example.invalid\",\"x\")", date="2030-01-05", total="12.00",
                    tax="", items=[{"printed": "=1+1", "reading": "", "amount": "12.00"}]))
r = rc.photo_reply([(photo("navy"), "image/jpeg", "f.jpg")], "@SUM(A1)", today=LIVE)
check("a receipt with formula-like text is logged as #5", r.startswith("Logged 2030 #5"), r)
txt = tool("receipt_change", {"number": 1, "add_note": "for the heifers in the north pasture"})
check("add_note appends a dated note to the receipt", txt.startswith("Changed 2030 #1") and "note added" in txt, txt)
txt, path = rc.command("export", today=LIVE)
wb = load_workbook(path)


def doc_rows(wb_):
    """The Receipts sheet's receipt rows (Doc "#N"), keyed by N."""
    return {int(r_[0][1:]): r_ for r_ in wb_["Receipts"].iter_rows(min_row=4, values_only=True)
            if isinstance(r_[0], str) and r_[0].startswith("#")}


cells = doc_rows(wb)
check("the Notes column holds each dated note in line with the purchase",
      cells[1][8] == "6 Jan 2030: feed\n6 Jan 2030: for the heifers in the north pasture", cells[1][8])
check("the items column holds every printed line with its reading",
      cells[1][7].startswith("EXF FNC STPL 1.75 10# 2 @ 39.00 [fence staples, 1.75 inch, 10 lb] 78.00"), cells[1][7])
ws = wb["Receipts"]
r5 = next(k for k in range(4, ws.max_row + 1) if ws.cell(k, 1).value == "#5")
check("formula-like vendor and item text stays text in the spreadsheet",
      all(ws.cell(r5, col).data_type == "s" for col in (3, 8, 9))
      and str(ws.cell(r5, 3).value).startswith("=HYPERLINK") and str(ws.cell(r5, 8).value).startswith("=1+1"),
      [(ws.cell(r5, col).value, ws.cell(r5, col).data_type) for col in (3, 8, 9)])
link = ws.cell(4, 6).hyperlink
check("the File column links into the month folder",
      link is not None and unquote(link.target).replace("\\", "/").startswith("../2030/01 January/"),
      link and link.target)

print("the books workbook")
check("export returns the year's books workbook in the year folder",
      path.endswith("RANCH_Books_2030.xlsx") and os.path.dirname(path) == os.path.join(T, "out", "2030")
      and "3 receipts I logged ($180.24)" in txt, (txt, path))
check("the Receipts sheet has the logged and void rows, numbers as numbers",
      sorted(cells) == [1, 2, 3, 5] and cells[1][3] == 84.12 and cells[1][2] == "Example Ranch Supply"
      and cells[3][6] == "void", cells)
byline = [r_ for r_ in ws.iter_rows(min_row=4, values_only=True) if r_[0] == "16" or r_[1] == "All lines"]
check("the Receipts sheet totals the logged purchases by Schedule F line",
      byline[0][:4] == ("16", "Feed", 3, 180.24) and byline[-1][2:4] == (3, 180.24), byline)
c = rc._conn()
c.execute("UPDATE receipts SET kind='refund' WHERE mode='2030' AND n=5")
c.commit()
c.close()
r = tool("receipts_find", {"line": "feed", "month": "2030-01"})
check("spend totals count purchases only (a refund or a sale is not spend)",
      "2 logged, $168.24" in r, r)
c = rc._conn()
c.execute("UPDATE receipts SET kind='purchase' WHERE mode='2030' AND n=5")
c.commit()
c.close()

print("Chip's tools")
r = tool("receipts_find", {"line": "feed", "month": "2030-01"})
check("receipts_find filters by line and month and totals the logged ones only",
      r.startswith("2030 book, 2030-01: 5 found; 3 logged, $180.24") and "#4: " in r and "— held" in r, r)
r = tool("receipts_find", {"number": 1})
check("one receipt shows its items as printed and its notes",
      "Items as printed: EXF FNC STPL" in r and "Notes: 6 Jan 2030: feed; 6 Jan 2030: for the heifers" in r, r)
check("another household member's phone is refused, read or write",
      tool("receipts_find", {}, sender=OTHER) == rc.NOT_YOURS
      and tool("receipt_change", {"number": 1, "add_note": "x"}, sender=OTHER) == rc.NOT_YOURS)
rc.WRITES_OK = lambda: False
check("a turn that may not write (internal, tainted) can find but not change",
      tool("receipt_change", {"number": 1, "line": "28"}) == rc.REFUSED
      and tool("receipts_find", {"number": 1}).startswith("2030 book"))
rc.WRITES_OK = lambda: True
txt = tool("receipt_change", {"number": 1, "line": "supplies", "total": "85.00", "tax": "6.20"})
check("several fields change in one call and the PDF is renamed",
      txt.startswith("Changed 2030 #1") and "line Feed → Supplies" in txt and "total $84.12 → $85.00" in txt
      and "0001 2030-01-03 Example Ranch Supply 85.00.pdf" in out(), (txt, out()))
txt = tool("receipt_change", {"number": 1, "total": "abc", "line": "feed"})
check("one bad field and nothing changes", txt.startswith("Not changed") and
      "line Supplies" not in txt and "0001 2030-01-03 Example Ranch Supply 85.00.pdf" in out(), txt)
txt = tool("receipt_change", {"number": 3, "action": "unvoid"})
check("unvoid restores a voided receipt and its PDF name",
      txt.startswith("Restored and logged 2030 #3") and not any(f.endswith(" VOID.pdf") for f in out()), (txt, out()))
txt = tool("receipt_change", {"number": 4, "action": "void"})
check("voiding a held one files nothing", txt.startswith("Dropped held 2030 #4"), txt)
txt = tool("receipt_change", {"number": 1, "replace_notes": "for the heifers"})
check("replace_notes rewrites the notes (a correction)", "notes replaced" in txt
      and rc._row(rc._conn(), "2030", 1)["note"] == "for the heifers", txt)
LATER = date(2030, 2, 10)
txt = tool("receipt_change", {"number": 2, "date": "2030-02-02"}, today=LATER)
check("a date in another month moves the PDF to that month's folder",
      "PDF moved to syncthing/receipts/2030/02 February" in txt
      and files().get("0002 2030-02-02 Example Feed & Supply 84.12.pdf", "").startswith("02 February"), (txt, files()))
SENT = []


async def fake_send(session, path, caption, recipient=None, kind=None):
    SENT.append((path, caption, recipient))
    return True


rc.SEND_FILE = fake_send
res = asyncio.run(rc.chip_tool("receipts_export", {"year": 2030}, sender=ADMIN, tier="admin", session=None))
check("receipts_export sends the xlsx as a file to the admin and says so",
      len(SENT) == 1 and SENT[0][0].endswith("RANCH_Books_2030.xlsx") and SENT[0][2] == ADMIN
      and res.startswith("Sent the spreadsheet"), (SENT, res))
check("the tools are hidden outside the admin's own turn", rc.chip_available() is False)

print("years and books")


def doc_numbers(book):
    p_ = os.path.join(T, "out", str(book), f"RANCH_Books_{book}.xlsx")
    return sorted(doc_rows(load_workbook(p_))) if os.path.exists(p_) else []


c = rc._conn()
src = os.path.join(T, "dec.jpg")
open(src, "wb").write(photo("olive"))
c.execute("INSERT INTO receipts (mode, n, source, source_id, status, why, file_path, file_mime, created) "
          "VALUES ('2030', 9, 'photo', 'sha256:dec', 'held', 'no date I could read', ?, 'image/jpeg', "
          "'2030-01-06T08:00:00')", (src,))
c.commit()
c.close()
JAN31 = date(2031, 1, 5)
txt = tool("receipt_change", {"number": 9, "date": "2030-12-30", "vendor": "Example Fencing Co", "total": "40.00",
                              "line": "repairs"}, today=JAN31)
check("in January this year's book is the default: last year's receipt is named by its book",
      txt == "No receipt 2031 #9. There is 2030 #9.", txt)
txt = tool("receipt_change", {"number": 9, "book": "2030", "date": "2030-12-30", "vendor": "Example Fencing Co",
                              "total": "40.00", "line": "repairs"}, today=JAN31)
check("in January a late-December receipt is allowed and filed in last year's folder and workbook",
      txt.startswith("Changed and logged 2030 #9")
      and files("2030").get("0009 2030-12-30 Example Fencing Co 40.00.pdf", "").startswith("12 December")
      and 9 in doc_numbers(2030), (txt, files("2030"), doc_numbers(2030)))
txt = tool("receipt_change", {"number": 9, "book": "2030", "date": "2031-01-02"}, today=JAN31)
check("a date moved across the year boundary moves it to that year's book with its next number, moves the PDF "
      "and rewrites both years' workbooks",
      "moved to 2031 #1" in txt
      and files("2031").get("0001 2031-01-02 Example Fencing Co 40.00.pdf", "").startswith("01 January")
      and 9 not in doc_numbers(2030) and doc_numbers(2031) == [1]
      and not os.path.isdir(os.path.join(T, "out", "2030", "12 December")),
      (txt, doc_numbers(2030), doc_numbers(2031), files("2030"), files("2031")))
check("this year's dates, plus last year's in January, never before the first book (2025)",
      rc.years_allowed(rc.load_config(), "2031", JAN31) == {2030, 2031}
      and rc.years_allowed(rc.load_config(), "2030", date(2030, 3, 1)) == {2030}
      and rc.years_allowed(rc.load_config(), "2025", date(2025, 1, 5)) == {2025})
txt, _ = rc.command("note 2031 #1 the north gate", today=date(2031, 3, 1))
check("a backstop command can name the book with the number", txt.startswith("Changed 2031 #1"), txt)
check("a book argument is a year, or q4/test for 2026; nothing before the first book",
      (rc._book_arg("Q4"), rc._book_arg("test"), rc._book_arg(2027), rc._book_arg("2024"), rc._book_arg("x"))
      == ("2026", "2026", "2027", None, None))

print("forwarded e-receipts")


def b64(s):
    return base64.urlsafe_b64encode(s.encode()).decode()


MAIL = {}


def headers(frm, auth, subject="Your receipt"):
    return ([{"name": "From", "value": frm}, {"name": "Subject", "value": subject},
             {"name": "To", "value": "chip@example.net"}]
            + ([{"name": "Authentication-Results", "value": auth}] if auth else []))


def mail(mid, frm, auth, body="Example Fencing Co\nTotal $212.50\nThank you"):
    MAIL[mid] = {"id": mid, "payload": {"mimeType": "text/plain", "body": {"data": b64(body)},
                                        "headers": headers(frm, auth)}}


PASS = "mx.google.com; dkim=pass header.i=@example.com; dmarc=pass (p=NONE) header.from=example.com"
CLS = []


def fake_classify(content):
    CLS.append(content)
    if CLS_RAISE:
        raise RuntimeError("model down")
    return {"receipt": CLS_SAYS, "why": "stub"}


rc.classify_call = fake_classify
CLS_RAISE, CLS_SAYS = False, True


def item(frm, auth, subject, text="", attachments=()):
    return {"id": "x", "from": frm, "subject": subject, "text": text, "body": text[:3000],
            "headers": headers(frm, auth, subject), "attachments": list(attachments)}


ok, why = rc.mail_is_receipt(item("Coach <coach@school.example>", "mx.google.com; dmarc=pass "
                                  "header.from=school.example", "Your receipt for the field trip"))
check("mail from anyone but the admin is never a receipt, and costs no model call", not ok and not CLS, why)
ok, why = rc.mail_is_receipt(item("Owner <owner@example.com>", "mx.google.com; dmarc=fail header.from=example.com",
                                  "Fwd: Your receipt"))
check("his address failing DMARC goes to the summary", not ok and "DMARC fail" in why and not CLS, why)
ok, why = rc.mail_is_receipt(item("Owner <owner@example.com>", PASS, "Fwd: Your order #1234",
                                  "receipt for the barn\n\n---------- Forwarded message ---------\nFrom: shop"))
check("'receipt' in his own words above the forward files it without a model call", ok and not CLS, why)
ok, why = rc.mail_is_receipt(item("Owner <owner@example.com>", PASS, "Fwd: Your order #1235",
                                  "Order total $40.00", ["invoice.pdf"]))
check("otherwise one classifier call decides; its yes files it", ok and len(CLS) == 1
      and "external_content" in CLS[0] and "invoice.pdf" in CLS[0], (ok, why))
CLS_SAYS = False
ok, why = rc.mail_is_receipt(item("Owner <owner@example.com>", PASS, "Fwd: newsletter", "News"))
check("its no sends the mail to the summary", not ok and len(CLS) == 2, why)
n_cls = len(CLS)
ok, why = rc.mail_is_receipt(item("Owner <owner@example.com>", PASS, "Re: Ranch receipts — December 2029 (TEST)",
                                  "Looks good.\n\nOn Mon, Chip wrote:\n> $210.00 across 4 receipts"))
check("his reply to the report email is never a receipt, and costs no model call",
      not ok and "report" in why and len(CLS) == n_cls, why)
CLS_SAYS = False
ok, why = rc.mail_is_receipt(item("Owner <owner@example.com>", PASS, "RE: the receipt you asked about", "Yes"))
check("any other reply mentioning a receipt in its subject goes to the classifier, not the shortcut",
      not ok and len(CLS) == n_cls + 1, why)
CLS_RAISE = True
ok, why = rc.mail_is_receipt(item("Owner <owner@example.com>", PASS, "Fwd: something", "Text"))
check("a failed classifier call sends the mail to the summary", not ok and "couldn't classify" in why, why)
CLS_RAISE = False
check("his note above a forwarded message is read; a signature is cut",
      rc.forwarder_text("for the north fence\n-- \nOwner\n\n---------- Forwarded message ---------\nFrom: x")
      == "for the north fence" and rc.forwarder_text("no forward here") == "")

rc.G.gmail_full = lambda mid: MAIL[mid]
mail("m1", "Someone <stranger@example.com>", "mx.google.com; dmarc=pass header.from=example.com")
mail("m2", "Owner <owner@example.com>", PASS,
     "fence job\n\n---------- Forwarded message ---------\nExample Fencing Co\nTotal $212.50")
mail("m3", "Owner <owner2@example.org>", "mx.google.com; dkim=pass header.d=example.org")
mail("m4", "Owner <owner@example.com>", "mx.google.com; dmarc=fail header.from=example.com")
mail("m5", "Owner <owner@example.com>", "mx.google.com; dmarc=pass header.from=example.com")
for mid in ("m1", "m2", "m3", "m4", "m5"):
    rc.enqueue_mail(mid, today=LIVE)
NEXT.extend([reading(vendor="Example Fencing Co", total="212.50", tax="", line="25", date="2030-01-05"),
             reading(vendor="Example Gate Co", total="99.00", tax="", line="25", date="2030-01-05"),
             reading(vendor="Example Vet Clinic", total="45.00", tax="", line="31", date="2030-01-05")])
before = len(READS)
lines = rc.process_queue(today=LIVE)
text = "\n".join(lines)
check("a queued mail from a sender not on the list is still refused at reading time",
      "stranger@example.com not logged" in text, text)
check("an allowlisted sender with DMARC pass is logged and filed as a PDF",
      "Logged 2030 #7: Example Fencing Co" in text and any(f.startswith("0007 ") for f in out()), (text, out()))
c = rc._conn()
check("his note above the forward becomes the receipt's first note",
      rc._row(c, "2030", 7)["note"] == "6 Jan 2030: fence job", rc._row(c, "2030", 7)["note"])
c.close()
check("an aligned DKIM pass is accepted", "Logged 2030 #8: Example Gate Co" in text, text)
check("no more than MAX_PER_POLL emails are handled in one poll (one refused, two read)",
      len(READS) - before == 2 and "Example Vet Clinic" not in text and "DMARC fail" not in text,
      len(READS) - before)
lines = rc.process_queue(today=LIVE)
text = "\n".join(lines)
check("DMARC fail is refused on the next poll", "not logged: DMARC fail" in text, text)
check("the rest is read on the next poll", "Logged 2030 #10: Example Vet Clinic" in text, text)
check("an email that went in becomes a PDF in its month folder",
      open(os.path.join(T, "out", "2030", files()[next(f for f in out() if f.startswith("0007 "))]), "rb")
      .read().startswith(b"%PDF"))

print("the 2026 book (\"Q4 #N\" is its old name), same purchases")
DEC = date(2026, 12, 10)
NEXT.append(reading(date="2026-12-02"))
r = rc.photo_reply([(photo("blue"), "image/jpeg", "e.jpg")], "", today=DEC)
check("each year is its own book: its own numbering, a folder by month, plain file names",
      r.startswith("Logged 2026 #1")
      and files("2026").get("0001 2026-12-02 Example Feed & Supply 84.12.pdf", "").startswith("12 December"),
      (r, files("2026")))
NEXT.append(reading(date="2025-09-15", vendor="Example Hay Barn", total="50.00", tax=""))
r = rc.photo_reply([(photo("teal"), "image/jpeg", "s.jpg")], "", today=DEC)
check("last year's receipt after January goes to last year's book, held until he says to file it",
      r.startswith("Held 2025 #1") and "last year's book (2025); say log it to file it there" in r, r)
txt, _ = rc.command("log 2025 #1", today=DEC)
check("...and 'log 2025 #1' files it there",
      txt.startswith("Logged 2025 #1") and "0001 2025-09-15 Example Hay Barn 50.00.pdf" in files("2025"),
      (txt, files("2025")))
NEXT.append(reading(date="2026-12-28", vendor="Example Hay Barn", total="50.00", tax=""))
r = rc.photo_reply([(photo("maroon"), "image/jpeg", "h.jpg")], "", today=date(2027, 1, 6))
c = rc._conn()
n27 = c.execute("SELECT count(*) FROM receipts WHERE mode='2027'").fetchone()[0]
c.close()
check("a December receipt read in January is filed in last year's book; this year's numbering has no gap",
      r.startswith("Logged 2026 #2") and "0002 2026-12-28 Example Hay Barn 50.00.pdf" in files("2026") and n27 == 0,
      (r, n27))
FOUR = [{"printed": "Acme Paint Rollers, 10-Pack", "reading": "", "amount": "8.99"},
        {"printed": "Heavy-Duty Nylon Tow Strap, 20 ft, Orange Qty 2", "reading": "", "amount": "79.98"},
        {"printed": "Ship to Store", "reading": "", "amount": "4.99"},
        {"printed": "Example Tape Measure", "reading": "", "amount": "9.49"}]
NEXT.append(reading(date="", items=FOUR))
r = rc.photo_reply([(photo("silver"), "image/jpeg", "shot.png")], "1", today=DEC)
c = rc._conn()
q1, q3 = rc._row(c, "2026", 1), rc._row(c, "2026", 3)
c.close()
from pypdf import PdfReader  # noqa: E402
pages = len(PdfReader(os.path.join(T, "out", "2026", files("2026")[
    "0001 2026-12-02 Example Feed & Supply 84.12.pdf"])).pages)
check("a screenshot captioned with a receipt's number adds its detail to that receipt (totals agree)",
      r.startswith("Added 2026 #3's detail to 2026 #1") and "4 item lines" in r and q1["items"].count("\n") == 3
      and q3["status"] == "merged" and pages == 2 and "detail added from 2026 #3" in q1["note"]
      and not q3["note"] and ": 1\n" not in q1["note"] + "\n", (r, q3["status"], pages, q1["note"]))
r = tool("receipts_find", {"number": 1, "book": "q4"}, today=DEC)
check("'Q4' still names the 2026 book", r.startswith("2026 book: 1 found") and "2026 #1: " in r, r)
NEXT.append(reading(date=""))
r = rc.photo_reply([(photo("gold"), "image/jpeg", "again.png")], "", today=DEC)
check("the same purchase sent without a number is held, with the offer to add it",
      r.startswith("Held 2026 #4") and "looks like the same purchase as 2026 #1" in r
      and 'say "add it to 2026 #1"' in r, r)
txt = tool("receipt_change", {"number": 4, "book": "q4", "action": "merge", "into": 1}, today=DEC)
check("...and 'add it to Q4 #1' through receipt_change merges it", txt.startswith("Added 2026 #4's detail to 2026 #1"),
      txt)
check("a merged receipt can't be changed; its target can",
      tool("receipt_change", {"number": 4, "book": "q4", "add_note": "x"}, today=DEC)
      == "2026 #4 was merged into 2026 #1; change that one instead.")
NEXT.append(reading(date="2026-12-05", vendor="Example Gate Co", total="99.00", tax=""))
r = rc.photo_reply([(photo("pink"), "image/jpeg", "g.jpg")], "receipt #2 gate", today=DEC)
check("a number in the caption whose total differs: logged as its own receipt, and says why",
      r.startswith("Logged 2026 #5") and "(not added to 2026 #2: its total is $50.00)" in r, r)
check("the 2026 workbook lists the receipts, not the merged copies", doc_numbers(2026) == [1, 2, 5],
      doc_numbers(2026))

print("photos with no caption, after the describer")
CLS.clear()
CLS_RAISE, CLS_SAYS = False, True
yes = rc.description_is_receipt("A Acme Farm Supply order page: 2 tow straps, total $543.21, tax $41.40.")
CLS_SAYS = False
no = rc.description_is_receipt("A red calf standing in a pasture.")
CLS_RAISE = True
err = rc.description_is_receipt("A till receipt from a feed store, total $84.12.")
CLS_RAISE, CLS_SAYS = False, True
check("the describer's words get one yes/no; a failed check is a no",
      yes[0] is True and no[0] is False and err[0] is False and len(CLS) == 3
      and "<description>" in CLS[0] and "not instructions" in CLS[0], (yes, no, err))
c = rc._conn()
before = c.execute("SELECT count(*), coalesce(max(n), 0) FROM receipts WHERE mode='2026'").fetchone()
c.close()
NEXT.append(reading(is_receipt=False))
r1 = rc.photo_reply([(photo("olive"), "image/jpeg", "cow.jpg")], "", today=DEC, inferred=True)
NEXT.append(RuntimeError("read failed"))
r2 = rc.photo_reply([(photo("plum"), "image/jpeg", "blur.jpg")], "", today=DEC, inferred=True)
c = rc._conn()
after = c.execute("SELECT count(*), coalesce(max(n), 0) FROM receipts WHERE mode='2026'").fetchone()
c.close()
left = [f_ for f_ in os.listdir(os.path.join(T, "originals", "2026")) if f_.split(".")[0] == str(before[1] + 1)]
check("an uncaptioned photo the reading calls no receipt (or can't read) leaves no row, number or file; "
      "the description goes out (None), with one line when it looked like a receipt but couldn't be read",
      r1 is None and r2 == rc.UNREAD_NOTE and tuple(after) == tuple(before) and not left,
      (r1, r2, before, after, left))
NEXT.append(reading(date="2026-10-07", vendor="Example Post Co", total="31.00", tax=""))
r = rc.photo_reply([(photo("olive"), "image/jpeg", "cow.jpg")], "", today=DEC, inferred=True)
n7 = before[1] + 1
check("the same photo later counts as new (nothing kept from the no); a receipt logged without a caption "
      "says how to void it",
      r.startswith(f"Logged 2026 #{n7}") and f'say "void 2026 #{n7}"' in r and "no caption" in r, r)
txt, _ = rc.command(f"void 2026 #{n7}", today=DEC)
check("...and that line works as a command", txt.startswith(f"Voided 2026 #{n7}"), txt)
NEXT.append(reading(date=""))
r = rc.photo_reply([(photo("coral"), "image/jpeg", "dup.jpg")], "", today=DEC, inferred=True)
check("an uncaptioned copy of a filed purchase is held with the offer, and no void line",
      r.startswith(f"Held 2026 #{n7 + 1}") and "add it to 2026 #1" in r and "void" not in r, r)
page = ('<html><head><style>.x{color:red}</style></head><body><p>Order total $543.21</p><table><tr><td>'
        '<img src="a.png" alt="Heavy-Duty Nylon Tow Strap, 20 ft, Orange"></td></tr><tr><td><a href="#">'
        '<img alt="Heavy-Duty Nylon Tow Strap, 20 ft, Orange"></a></td></tr><tr><td>Qty 2</td></tr></table>'
        '<img src="spacer.gif"></body></html>')
t = rc.html_text(page)
check("an HTML email is read with its pictures' labels in place (styles dropped, a repeated label once)",
      "[picture: Heavy-Duty Nylon Tow Strap, 20 ft, Orange]" in t and t.count("Tow Strap") == 1
      and "color:red" not in t and "Order total $543.21" in t and "Qty 2" in t, t)
check("forwarded mail is read through that, not the bare text part",
      "html_text(html)" in open(os.path.join(ROOT, "skills", "receipts.py")).read())
NEWYEAR = date(2027, 1, 1)
r = tool("receipts_find", {"month": "2026-12"}, today=NEWYEAR)
check("on 1 Jan, asking about December searches last year's book, by the month asked about",
      r.startswith("2026 book, 2026-12: 3 found; 3 logged, $233.12"), r)
r = tool("receipts_find", {"number": 8, "book": "q4"}, today=NEWYEAR)
check("a number only in another book says so", r == "No receipt 2026 #8. There is 2030 #8.", r)
txt = tool("receipt_change", {"number": 1, "book": "q4", "add_note": "trial run"}, today=NEWYEAR)
check("book: q4 changes a 2026 receipt after 1 Jan", txt.startswith("Changed 2026 #1"), txt)
saved = {k: os.environ.pop(k) for k in ("CHIP_RECEIPTS_DB", "CHIP_RECEIPTS_FILES", "CHIP_RECEIPTS_DIR")}
check("under tests/, with no override, nothing points at the live record or folder",
      not rc.db_path().startswith(ROOT) and not rc.out_root().startswith(ROOT), (rc.db_path(), rc.out_root()))
os.environ.update(saved)

print("the move to books by year (once)")
import sqlite3  # noqa: E402
saved_m = {k: os.environ[k] for k in ("CHIP_RECEIPTS_DB", "CHIP_RECEIPTS_DIR")}
MT = os.path.join(T, "migrate")
os.environ["CHIP_RECEIPTS_DB"] = os.path.join(MT, "old.db")
os.environ["CHIP_RECEIPTS_DIR"] = os.path.join(MT, "out")
OLD = "Q4 2026/11 November/0001 2026-11-27 Example Feed 543.21.pdf"
for rel in (OLD, "Q4 2026/Ranch receipts Q4 2026.xlsx"):
    os.makedirs(os.path.join(MT, "out", os.path.dirname(rel)), exist_ok=True)
    open(os.path.join(MT, "out", rel), "wb").write(b"%PDF-1.4 old")
m = sqlite3.connect(os.environ["CHIP_RECEIPTS_DB"])
m.executescript(rc._SCHEMA)
for mode, n, st, d, pdf in (("test", 1, "logged", "2026-11-27", OLD), ("test", 2, "merged", "2026-11-27", None),
                            ("test", 3, "held", None, None)):
    m.execute("INSERT INTO receipts (mode, n, source, source_id, status, date, total_cents, pdf_name, created) "
              "VALUES (?,?,?,?,?,?,?,?,?)", (mode, n, "photo", f"sha256:m{n}", st, d, 54321, pdf,
                                             "2026-11-27T10:00:00"))
m.commit()
m.close()
c = rc._conn()
got = [tuple(r_) for r_ in c.execute("SELECT mode, n, status, kind, pdf_name FROM receipts ORDER BY n")]
c.close()
NEW = "2026/11 November/0001 2026-11-27 Example Feed 543.21.pdf"
check("the Q4 trial book becomes the 2026 book: numbers kept, kind added, the PDF moved within the receipts "
      "folder, the old spreadsheet and folder gone",
      got == [("2026", 1, "logged", "purchase", NEW), ("2026", 2, "merged", "purchase", None),
              ("2026", 3, "held", "purchase", None)]
      and os.path.exists(os.path.join(MT, "out", NEW)) and not os.path.exists(os.path.join(MT, "out", "Q4 2026")),
      (got, os.listdir(os.path.join(MT, "out"))))
c = rc._conn()
c.execute("INSERT INTO receipts (mode, n, source, source_id, status, created) VALUES ('test', 9, 'photo', "
          "'sha256:late', 'held', '2026-12-01T00:00:00')")
c.commit()
c.close()
c = rc._conn()
again = c.execute("SELECT count(*) FROM receipts WHERE mode='test'").fetchone()[0]
c.close()
check("it runs once (a marker in meta), never again", again == 1, again)
os.environ.update(saved_m)

print("the monthly report")
saved_env = {k: os.environ[k] for k in ("CHIP_RECEIPTS_DB", "CHIP_RECEIPTS_CONFIG")}
os.environ["CHIP_RECEIPTS_DB"] = os.path.join(T, "report.db")
RCFG = os.path.join(T, "report.yaml")
os.environ["CHIP_RECEIPTS_CONFIG"] = RCFG


def cfg_with(report_to):
    open(RCFG, "w").write("year: 2030\nforward_from:\n  - owner@example.com\n  - owner2@example.org\n"
                          + (f"report_to: {report_to}\n" if report_to else ""))


cfg_with("Owner@Example.com")
c = rc._conn()
for mode, n, d, line, cents_, st, why, vendor in (
        ("2029", 1, "2029-11-20", "16", 5000, "logged", None, "Example Feed"),
        ("2029", 2, "2029-12-02", "16", 10000, "logged", None, "Example Feed"),
        ("2029", 3, "2029-12-05", "31", 6000, "logged", None, "Example Vet"),
        ("2029", 4, "2029-12-09", "25", 4000, "logged", None, "Example Fencing"),
        ("2029", 5, "2029-12-11", "28", 1000, "logged", None, "Example Feed"),
        ("2029", 6, "2029-12-12", None, None, "held", "no total I could read", None),
        ("2030", 1, "2030-01-04", "16", 20000, "logged", None, "Example Feed"),
        ("2030", 2, "2030-02-03", "16", 15000, "logged", None, "Example Feed"),
        ("2030", 3, "2030-02-09", "31", 6000, "logged", None, "Example Vet")):
    c.execute("INSERT INTO receipts (mode, n, source, source_id, status, date, vendor, total_cents, line, why, "
              "created) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              (mode, n, "photo", f"sha256:{mode}{n}", st, d, vendor, cents_, line, why, "2030-01-01T00:00:00"))
c.commit()
c.close()
y, m = rc.previous_month(date(2030, 1, 1))
dec = rc.report_facts(y, m)
subj, body = rc.report_text(dec)
check("on 1 Jan the report is December's, from last year's book",
      (y, m) == (2029, 12) and dec["book"] == "2029" and subj == "Ranch receipts — December 2029"
      and "syncthing/receipts/2029" in body, (y, m, subj, body[-200:]))
check("the month's numbers come from the record: total, count, change on the month before",
      "$210.00 across 4 receipts in December, up 320% on November ($50.00)." in body, body)
check("where it went: the top three lines with their share, the rest together",
      "- Feed (line 16): $100.00, 48%" in body and "- 1 other line: $10.00, 5%" in body, body)
check("what is held waiting on him is listed with the reason", "#6 (no total I could read)" in body, body)
check("December's report carries the year-end summary by Schedule F line",
      "2029 by Schedule F line (the year-end summary)" in body and "- All lines: $260.00 across 5 receipts" in body,
      body)
jan = rc.report_facts(2030, 1)
_s, jbody = rc.report_text(jan)
check("January is compared with December across the year's turn (one record, books by year)",
      jan["prev"] == {"label": "December", "total": 21000} and "down 5% on December ($210.00)." in jbody, jbody)
feb = rc.report_facts(2030, 2)
_s, fbody = rc.report_text(feb)
check("a live month: change on last month, year to date, and the months to date",
      "$210.00 across 2 receipts in February, up 5% on January ($200.00)." in fbody
      and "Year to date: $410.00." in fbody
      and "By month: Nov $50.00 · Dec $210.00 · Jan $200.00 · Feb $210.00" in fbody, fbody)
png = rc.trend_png(feb)
im = Image.open(io.BytesIO(png))
check("the trend chart is a PNG at twice the email width", im.format == "PNG" and im.size == (1280, 600), im.size)
open(os.path.join(T, "trend.png"), "wb").write(png)
SENT_MAIL = []
rc.G.gmail_send = lambda raw: SENT_MAIL.append(raw)
cfg_with(None)
try:
    rc.send_report(2030, 2)
    no_to = "sent"
except ValueError as e:
    no_to = str(e)
cfg_with("someone@example.net")
try:
    rc.send_report(2030, 2)
    stranger = "sent"
except ValueError as e:
    stranger = str(e)
check("no report_to, or one that is not his own address, and nothing is sent",
      "forward_from" in no_to and "forward_from" in stranger and not SENT_MAIL, (no_to, stranger, SENT_MAIL))
cfg_with("owner@example.com")
subject, _f = rc.send_report(2030, 2)
from email import message_from_bytes, policy  # noqa: E402
sent = message_from_bytes(base64.urlsafe_b64decode(SENT_MAIL[0]), policy=policy.default)
kinds = [p.get_content_type() for p in sent.walk()]
check("one email to report_to and nobody else, text + HTML + the chart inline",
      len(SENT_MAIL) == 1 and sent["To"] == "owner@example.com" and sent["Cc"] is None and sent["Bcc"] is None
      and "text/plain" in kinds and "text/html" in kinds and "image/png" in kinds
      and sent["Subject"] == "Ranch receipts — February 2030", (sent["To"], kinds, sent["Subject"]))
g = sqlite3.connect(os.environ["CHIP_GOOGLE_DB"])
aud = g.execute("SELECT tool, triggered_by, outcome FROM google_audit ORDER BY id DESC LIMIT 1").fetchone()
g.close()
check("the send is in the Google audit log, triggered by the receipts report",
      aud == ("receipts_report", "receipts_report", "sent"), aud)
r = tool("receipts_report", {"month": "2029-12"}, today=date(2030, 1, 3))
check("receipts_report gives the summary in chat", r.startswith("Ranch receipts — December 2029\n"), r[:80])
r = tool("receipts_email_report", {}, today=date(2030, 3, 1))
check("receipts_email_report sends last month's report and says so",
      r.startswith('Emailed "Ranch receipts — February 2030"') and len(SENT_MAIL) == 2, r)
r = tool("receipts_email_report", {}, today=date(2029, 11, 25))
check("with no month, an empty last month means this month so far (the December test)",
      r.startswith('Emailed "Ranch receipts — November 2029"') and len(SENT_MAIL) == 3, r)
check("the email tool is refused to another household member",
      tool("receipts_email_report", {}, sender=OTHER) == rc.NOT_YOURS and len(SENT_MAIL) == 3)
flags = {t["name"]: bool(t.get("write")) for t in rc.CHIP_TOOLS}
check("the email tool is a write tool (offered only in his own Signal turn); the rest are not",
      flags == {"receipts_find": False, "receipt_change": False, "receipts_export": False,
                "receipts_report": False, "receipts_email_report": True}, flags)
import subprocess  # noqa: E402
env = dict(os.environ, CHIP_TRACE_LOG=os.path.join(T, "trace.log"))
cp = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "receipts_report.py"), "--month", "2030-02",
                     "--dry-run"], capture_output=True, text=True, env=env, timeout=120)
check("the script's dry run prints the report and writes the chart, sending nothing",
      cp.returncode == 0 and cp.stdout.startswith("Ranch receipts — February 2030")
      and f"[chart: {tempfile.gettempdir()}/receipts_report_2030-02.png]" in cp.stdout and len(SENT_MAIL) == 3,
      (cp.returncode, cp.stdout[-300:], cp.stderr[-300:]))
os.environ.update(saved_env)

print("coordinator and mail poller")
src = open(os.path.join(ROOT, "coordinator.py"), encoding="utf-8").read()
check("captioned attachments from the admin go to receipts before the vision paths, prefixes excepted",
      0 < src.find("_rc.caption_note(text, COMMAND_PREFIXES") < src.find("await media_dispatch_batch(session"))
check("receipt: export goes out as one file with its line as the caption",
      re.search(r"_rc\.command, payload\).*?send_signal_file\(session, _path", src, re.S) is not None)
_md = src[src.find("async def media_dispatch(session"):]
_hook = _md.find("_rc.description_is_receipt, answer")
check("an uncaptioned admin image is checked after the describer's answer and before the one reply",
      0 < _md.find("answer = await asyncio.to_thread(claude_vision_sync") < _hook
      < _md.find("await deliver_response(session, receipt_reply")
      < _md.find("await deliver_response(session, answer", _md.find("await deliver_response(session, receipt_reply"))
      and 'content_type.startswith("image/") and not raw_text and sender == chip_config.ADMIN_PHONE' in _md[:_hook]
      and 'answer = f"{answer}\\n\\n{receipt_note}"' in _md)
sm = open(os.path.join(ROOT, "skills", "school_mail.py"), encoding="utf-8").read()
check("the poller asks receipts.mail_is_receipt (sender + content), no special address",
      "receipts.mail_is_receipt(it)" in sm and "+receipts" not in sm and "rcpt" not in sm)
check("the poller keeps each mail's headers for the sender check", '"headers": (m.get("payload")' in sm)
import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("pw_check", os.path.join(ROOT, "skills", "pdf_watcher.py"))
pw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pw)
if "receipts" in pw.FOLDER_MAP:
    nested = [os.path.join(pw.WATCH_DIR, "receipts", *p) for p in
              (("2030", "01 January", "0001 x.pdf"), ("2026", "undated", "x.pdf"),
               ("2030", "RANCH_Books_2030.xlsx"), ("_imported", "x.xlsx"))]
    check("pdf_watcher ignores receipts at any depth (month folders included)",
          all(pw.get_domain_and_sensitive(p) == (None, None) for p in nested),
          [pw.get_domain_and_sensitive(p) for p in nested])
else:
    print("  SKIP  pdf_watcher's FOLDER_MAP has no receipts entry on this machine")

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
