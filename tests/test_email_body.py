"""Mail bodies go out exactly as written (FIX-0017, 15 Dec 2026).

The bug: EmailMessage.set_content(str) picks quoted-printable for any line over 78
characters and folds it with "=" soft breaks at 76, written with a bare LF (the default
policy's line ending) instead of RFC 2045's CRLF. A reader that doesn't take "=<LF>" as a
soft break showed a hard break there, mid-sentence. Every text part is now base64: no soft
breaks at all, and the decoded text is byte-for-byte the text passed in.

Checks every builder that sends or drafts mail: google_tools._raw (gmail_send, gmail_draft),
_email_me, receipts.build_report_mail (the monthly report and receipts_email_report, plain
and HTML), books.send_statements. Decoding is done with base64.b64decode directly, so a
lenient QP decoder can't hide a regression. Standalone, no pytest, no network, no real
mail: the Gmail adapters are fakes and every store is in a temp dir. Exits non-zero on failure.
"""
import base64
import html
import os
import re
import sys
import tempfile
from email import message_from_bytes, policy

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="email_body_")
CFG = os.path.join(T, "receipts.yaml")
open(CFG, "w").write("forward_from:\n  - owner@example.invalid\nreport_to: owner@example.invalid\n")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_GOOGLE_DB": "google.db", "CHIP_TRACE_LOG": "trace.log",
             "CHIP_RECEIPTS_DB": "r.db", "CHIP_RECEIPTS_DIR": "out", "CHIP_RECEIPTS_FILES": "files",
             "CHIP_HERD_DB": "herd.db"}.items():
    os.environ[k] = os.path.join(T, v)
os.environ["CHIP_RECEIPTS_CONFIG"] = CFG
os.environ["GOOGLE_ACCOUNT"] = "assistant@example.invalid"

import chip_config  # noqa: E402
from skills import books as B  # noqa: E402
from skills import books_statements as S  # noqa: E402
from skills import google_client, google_tools as GT, receipts as R, send_gate  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:600]}")


# A 300-character paragraph, a blank line, a 3-item bullet list, and a second paragraph
# with non-ASCII text (the em dash and accents that pushed the 15 Dec note into QP).
PARA = ("The short version is that the first paint still covers the most wall per litre at the low end of the"
        " quoted range, and the second paint only matches it once the surface has had a sealing coat, so it "
        "is a choice for the later rooms rather than for the hallway, while the third costs somewhat more "
        "tha.")
assert len(PARA) == 300 and "\n" not in PARA, len(PARA)
BODY = (PARA + "\n\nWhat this adds:\n- first item, short\n- second item — with an em dash and café\n"
        "- third item, which is itself a long line that runs well past seventy-eight characters so a "
        "quoted-printable encoder would have folded it\n\nChip")


def text_parts(raw_b64):
    """[(content type, transfer encoding, decoded text)] for every text/* part of a Gmail raw."""
    raw = base64.urlsafe_b64decode(raw_b64)
    msg = message_from_bytes(raw, policy=policy.default)
    out = []
    for p in msg.walk():
        if p.get_content_maintype() == "text":
            cte = str(p.get("Content-Transfer-Encoding") or "").strip().lower()
            payload = p.get_payload()
            dec = base64.b64decode(payload).decode("utf-8") if cte == "base64" else None
            out.append((p.get_content_type(), cte, dec, p.get_content_charset()))
    return raw, out


def exact(label, raw_b64, want_plain, want_html_has=None):
    raw, parts = text_parts(raw_b64)
    plain = [x for x in parts if x[0] == "text/plain"]
    check(f"{label}: one text/plain part, base64, utf-8",
          len(plain) == 1 and plain[0][1] == "base64" and plain[0][3] == "utf-8", parts)
    check(f"{label}: no quoted-printable part (no soft breaks) anywhere in the message",
          b"quoted-printable" not in raw.lower() and all(x[1] == "base64" for x in parts), [x[:2] for x in parts])
    got = plain[0][2] if plain else None
    check(f"{label}: the plain text decodes to exactly the body passed in", got == want_plain,
          (repr(got)[:300], repr(want_plain)[:300]))
    if got is not None:
        check(f"{label}: the 300-character paragraph is still one line", PARA in got.split("\n"),
              got.split("\n")[:2])
        check(f"{label}: the blank line and the three bullet lines are kept",
              "\n\nWhat this adds:\n- first item, short\n- second item" in got and got.count("\n- ") == 3, got)
    if want_html_has is not None:
        hp = [x for x in parts if x[0] == "text/html"]
        check(f"{label}: the HTML part is base64 utf-8 and carries the body unbroken",
              len(hp) == 1 and hp[0][1] == "base64" and hp[0][3] == "utf-8" and want_html_has in (hp[0][2] or ""),
              hp and (hp[0][1], (hp[0][2] or "")[:200]))


class FakeGmail:
    def __init__(self):
        self.sent, self.drafts = [], []

    def gmail_send(self, raw):
        self.sent.append(raw)
        return {"id": "sent1"}

    def gmail_draft_create(self, raw):
        self.drafts.append(raw)
        return {"id": "d1"}

    def gmail_draft_update(self, did, raw):
        self.drafts.append(raw)
        return {"id": did}


print("gmail_send / gmail_draft builder (google_tools._raw)")
exact("_raw", GT._raw("someone@example.invalid", "Subject line", BODY), BODY)
API = FakeGmail()
GT.API = API
GT._gmail_draft({"to": "someone@example.invalid", "subject": "Draft", "body": BODY})
check("gmail_draft builds one draft", len(API.drafts) == 1, API.drafts)
if API.drafts:
    exact("gmail_draft", API.drafts[0], BODY)
src = open(os.path.join(ROOT, "skills", "google_tools.py")).read()
gs = src[src.find("\ndef _gmail_send("):src.find("\ndef ", src.find("\ndef _gmail_send(") + 1)]
check("gmail_send builds its message with _raw (so the check above covers it)",
      "raw = _raw(to, subject, body, cc)" in gs and "API.gmail_send(raw)" in gs, gs[:300])

print("email_me")


class FakeTurn:
    sender = chip_config.ADMIN_PHONE
    text = "email me the note"
    emailed_me = False
    closed = False
    internal = False
    origin = "signal"


_cur = send_gate.current
send_gate.current = lambda: FakeTurn
try:
    r = GT._email_me({"subject": "Cover note", "body": BODY})
finally:
    send_gate.current = _cur
check("email_me sends one message (captured)", r.startswith('Emailed "Cover note"') and len(API.sent) == 1,
      (r, len(API.sent)))
if API.sent:
    exact("email_me", API.sent[-1], BODY)

print("monthly receipts report (receipts.build_report_mail: send_report and receipts_email_report)")
R.report_text = lambda f: ("Ranch receipts — test month", BODY)
R.trend_png = lambda f, scale=2: b"\x89PNG\r\n\x1a\nnot-a-real-png"
msg, _s, _b, _p = R.build_report_mail({}, "owner@example.invalid", "assistant@example.invalid")
raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
exact("receipts report", raw, BODY + "\n\n— Chip (written by code from the receipts record)",
      want_html_has=html.escape(BODY))
check("receipts report: still text + HTML + the chart inline",
      [p.get_content_type() for p in msg.walk()]
      == ["multipart/alternative", "text/plain", "multipart/related", "text/html", "image/png"],
      [p.get_content_type() for p in msg.walk()])

print("books statements (books.send_statements)")


class _Conn:
    def close(self):
        pass


PDF = os.path.join(T, "Statements test.pdf")
open(PDF, "wb").write(b"%PDF-1.4 test")
B.connect = lambda path=None: _Conn()
B._alert_tie = lambda s: None
S.build = lambda c, kinds, start=None, end=None, as_of=None, today=None: {"statements": [{"kind": "pnl"}]}
S.render_pdf = lambda s, path=None: PDF
S.text = lambda s, view="both": BODY
S.period_text = lambda s: "test period"
google_client.account = lambda: "assistant@example.invalid"
BOOKS = FakeGmail()
R.G = BOOKS
B.send_statements(["pnl"])
check("books statements: one email (captured), to the report address, PDF attached", len(BOOKS.sent) == 1,
      len(BOOKS.sent))
if BOOKS.sent:
    exact("books statements", BOOKS.sent[0], BODY + "\n\n— Chip (written by code from the books; the PDF is attached)")
    m = message_from_bytes(base64.urlsafe_b64decode(BOOKS.sent[0]), policy=policy.default)
    check("books statements: To is the report address and the PDF is attached",
          m["To"] == "owner@example.invalid" and [a.get_filename() for a in m.iter_attachments()] == ["Statements test.pdf"],
          (m["To"], [a.get_filename() for a in m.iter_attachments()]))

print("source pin: every text part these modules build is base64")
for name in ("google_tools", "receipts", "books"):
    code = open(os.path.join(ROOT, "skills", f"{name}.py")).read()
    # the call's first 250 characters (a call may run onto a second line)
    calls = [code[m.start():m.start() + 250] for m in re.finditer(r"\.(?:set_content|add_alternative)\(", code)]
    bad = [c.split("\n")[0] for c in calls if 'cte="base64"' not in c.split("\n\n")[0]]
    check(f"{name}: every set_content/add_alternative names cte=\"base64\"", calls and not bad, bad)

if FAILS:
    print("\nFAILED:")
    for x in FAILS:
        print("  " + x)
    sys.exit(1)
print("\nall email body checks passed")
