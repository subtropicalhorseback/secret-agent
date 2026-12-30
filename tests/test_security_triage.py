"""The 29 Dec 2026 security triage, Phase 0/1 pieces that aren't the heal runner.

Standalone, no pytest, invented data only, no network, nothing sent. Covers: key masking (skills/secrets_mask.py)
on messages, logs and the vault ingest; the admin's inbox copies (skills/inbox.py); owner-only backups and logs
(backup.sh, system_check); the send gate's one-time fallback alert; and that no log line prints message text.
Exits non-zero on failure.
"""
import io
import logging
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="sec_triage_test_")
os.environ.setdefault("CHIP_WORKLOG_DIR", os.path.join(TMP, "worklog"))
ENV = os.path.join(TMP, "env")
open(ENV, "w").write("FAKE_SERVICE_API_KEY=zq9-invented-secret-value-77\nADMIN_PHONE=+15550000001\n"
                     "SOME_LABEL=a-long-but-harmless-value\nCANVAS_ICS_URL=https://example.invalid/feed?t=invented123\n")
os.environ["CHIP_ENV_FILE"] = ENV

from skills import secrets_mask as sm  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


FAKE_GOOGLE = "AIza" + "B" * 35
FAKE_ANTHROPIC = "sk-ant-" + "api03-" + "x" * 40
FAKE_GH = "github_pat_" + "A1" * 20
FAKE_PEM = "-----BEGIN OPENSSH PRIVATE KEY-----\nabc123\ndef456\n-----END OPENSSH PRIVATE KEY-----"

print("case: key shapes and secret settings are masked")
msg = f"here's the maps key {FAKE_GOOGLE} and {FAKE_ANTHROPIC} thanks"
out, kinds = sm.mask(msg)
check("a Google and an Anthropic key are masked", FAKE_GOOGLE not in out and FAKE_ANTHROPIC not in out
      and out.count(sm.MASK) == 2, out)
check("the kinds are named", "Google API key" in kinds and "Anthropic API key" in kinds, kinds)
out, kinds = sm.mask(f"token {FAKE_GH}\n{FAKE_PEM}\nend")
check("a fine-grained GitHub token and a private-key block are masked",
      FAKE_GH not in out and "abc123" not in out and "end" in out, out)
out, kinds = sm.mask("the value zq9-invented-secret-value-77 leaked")
check("a secret-named .env value is masked", "zq9-invented" not in out and kinds, (out, kinds))
out, kinds = sm.mask("feed https://example.invalid/feed?t=invented123 there")
check("the calendar feed URL is masked", "invented123" not in out, out)
out, kinds = sm.mask("call +15550000001 about a-long-but-harmless-value")
check("phone numbers and non-secret settings are left alone", out.endswith("harmless-value") and not kinds,
      (out, kinds))
out, kinds = sm.mask("ordinary words, sk-short, AIza-too-short")
check("ordinary text is untouched", not kinds and out == "ordinary words, sk-short, AIza-too-short", out)

print("case: the notice goes once, in that sender's turn")
sm.remember("+15550000009", ["Google API key"])
n1, n2 = sm.take("+15550000009"), sm.take("+15550000009")
check("taken once", n1 == ["Google API key"] and n2 == [], (n1, n2))
line = sm.notice(n1)
check("the notice says what, that it wasn't kept, and to rotate", "a Google API key" in line
      and "masked it" in line and "rotate" in line, line)
sm._pending["+15550000008"] = (["Google API key"], time.time() - 3600)
check("a stale notice is dropped", sm.take("+15550000008") == [])

print("case: log sinks are masked")
buf = io.StringIO()
stream = sm.MaskedStream(buf)
stream.write(f"📨 Tester: {FAKE_GOOGLE}\n")
check("the stdout wrapper masks", FAKE_GOOGLE not in buf.getvalue() and sm.MASK in buf.getvalue(), buf.getvalue())
lbuf = io.StringIO()
lg = logging.getLogger("sec_triage_test")
h = logging.StreamHandler(lbuf)
h.addFilter(sm.MaskFilter())
lg.addHandler(h)
lg.propagate = False
lg.warning("trace %s", FAKE_ANTHROPIC)
check("the trace-log filter masks", FAKE_ANTHROPIC not in lbuf.getvalue(), lbuf.getvalue())

print("case: the vault ingest indexes masked text")
import skills.vault_ingest as vi  # noqa: E402
vdb = os.path.join(TMP, "vault.db")
c = sqlite3.connect(vdb)
c.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY, filename TEXT, domain TEXT, source_type TEXT, "
          "file_hash TEXT, chunk_count INTEGER, created_at TEXT, sensitive INTEGER DEFAULT 0)")
c.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, document_id INTEGER, domain TEXT, chunk_index INTEGER, "
          "chunk_text TEXT, embedding BLOB, sensitive INTEGER DEFAULT 0)")
c.commit(); c.close()
vi.VAULT_DB = vdb
vi.get_embedding = lambda text: None
try:
    vi.ingest_text(f"Notes from today. The key is {FAKE_GOOGLE}. More notes follow here.", "note.md",
                   domain="analyze", source_type="test")
except Exception as e:
    check("ingest ran", False, e)
c = sqlite3.connect(vdb)
texts = " ".join(r[0] or "" for r in c.execute("SELECT chunk_text FROM chunks"))
c.close()
check("no key in the indexed chunks", texts and FAKE_GOOGLE not in texts and sm.MASK in texts, texts[:200])

print("case: the coordinator masks before anything else reads the message")
src = open(os.path.join(ROOT, "coordinator.py")).read()
i_mask = src.find("text, _keys = _sm.mask(text)")
i_log = src.find('print(f"📨 {name}:')
i_help = src.find('if t in ("help", "help:", "/help", "!help"):')
check("the envelope text is masked before the log line and every command", 0 < i_mask < i_log < i_help,
      (i_mask, i_log, i_help))
check("long-message attachments are masked", "text_content, _keys = _sm.mask(text_content)" in src)
check("the notice is added in the turn", "_gate.add_note(_sm.notice(_keys))" in src)
check("stdout/stderr are wrapped at start", "_secrets_mask.install_streams()" in src)

print("case: no log line prints message text (29 Dec 2026)")
bad = []
for f in ("coordinator.py", "dream_cycle.py"):
    for n, line in enumerate(open(os.path.join(ROOT, f)), 1):
        if re.search(r"print\(f?[\"'].*\{(text|reply|caption|body|message|r\['message'\])\[:\d+\]\}", line):
            bad.append(f"{f}:{n}")
check("no print of a message-text slice", not bad, bad)

print("case: the inbox takes the admin's documents only")
from skills import inbox  # noqa: E402
os.environ["CHIP_INBOX_DIR"] = os.path.join(TMP, "inbox")
ADMIN, OTHER = "+15550000001", "+15550000002"
p = inbox.copy(ADMIN, "/x/media/1700000000_0001.pdf.part", b"%PDF-1.4 test", admin=ADMIN)
check("an admin PDF is copied without .part", p and p.endswith("1700000000_0001.pdf") and os.path.exists(p), p)
check("…owner-only", p and stat.S_IMODE(os.stat(p).st_mode) == 0o600
      and stat.S_IMODE(os.stat(os.environ["CHIP_INBOX_DIR"]).st_mode) == 0o700)
check("Signal's long-message attachment is copied", bool(inbox.copy(ADMIN, "/x/media/17_0001.x-signal-plain", "long",
                                                                  admin=ADMIN)))
check("a photo is not copied", inbox.copy(ADMIN, "/x/media/1.jpg", b"\xff\xd8", admin=ADMIN) is None)
check("a receipt-captioned PDF is not copied",
      inbox.copy(ADMIN, "/x/media/2.pdf", b"%PDF", caption="receipt for feed", admin=ADMIN) is None)
check("another member's file is not copied", inbox.copy(OTHER, "/x/media/3.txt", "hi", admin=ADMIN) is None)
p2 = inbox.copy(ADMIN, "/x/media/4.txt", "first", admin=ADMIN)
inbox.copy(ADMIN, "/x/media/4.txt", "masked second", admin=ADMIN)
check("the same name again overwrites (the masked copy wins)", open(p2).read() == "masked second")
old = time.time() - 40 * 86400
os.utime(p2, (old, old))
check("copies older than 30 days are pruned", inbox.prune() == 1 and not os.path.exists(p2))

print("case: backups and logs are owner-only")
ws = os.path.join(TMP, "ws")
for d in ("skills", "agents/chip", "config", "data/memory", "data/logs", "syncthing"):
    os.makedirs(os.path.join(ws, d), exist_ok=True)
for f in ("coordinator.py", "facts.md", "agents/chip/SOUL.md", "data/reminders.json", "config/a.yaml"):
    open(os.path.join(ws, f), "w").write("x\n")
shutil.copy(os.path.join(ROOT, "backup.sh"), os.path.join(ws, "backup.sh"))
r = subprocess.run(["bash", os.path.join(ws, "backup.sh")], env={**os.environ, "CHIP_WORKSPACE": ws},
                   capture_output=True, text=True, timeout=120)
tars = [os.path.join(ws, "syncthing/running_backups", n) for n in os.listdir(os.path.join(ws, "syncthing/running_backups"))
        if n.endswith(".tar.gz")] if os.path.isdir(os.path.join(ws, "syncthing/running_backups")) else []
check("backup.sh made a tarball", len(tars) == 1, (r.returncode, r.stderr[-300:]))
check("…owner-only, in an owner-only folder", tars and stat.S_IMODE(os.stat(tars[0]).st_mode) == 0o600
      and stat.S_IMODE(os.stat(os.path.dirname(tars[0])).st_mode) == 0o700,
      tars and oct(os.stat(tars[0]).st_mode))
from skills import system_check  # noqa: E402
root = os.path.join(TMP, "pf")
os.makedirs(os.path.join(root, "data/logs"))
open(os.path.join(root, "coordinator.log"), "w").write("x")
os.chmod(os.path.join(root, "coordinator.log"), 0o600)
os.chmod(os.path.join(root, "data/logs"), 0o700)
os.chmod(os.path.join(root, "data"), 0o700)
check("private-files check passes when owner-only", system_check.check_private_files(root)["ok"],
      system_check.check_private_files(root))
os.chmod(os.path.join(root, "coordinator.log"), 0o644)
res = system_check.check_private_files(root)
check("…and fails on a readable log", not res["ok"] and "coordinator.log" in res["line"], res)

print("case: the send gate never falls back silently")
from skills import send_gate, outbox  # noqa: E402
import skills.browse_capture as bc  # noqa: E402
sent = []
outbox.notify = lambda kind, text, urgent=False, **kw: sent.append((kind, text, urgent)) or "queued"


class _RC:
    SEND_GATE_MODE = "enforse"


real_rc = bc._RC
bc._RC = _RC
send_gate._fallback_alerted = False
try:
    m1, m2 = send_gate.mode(), send_gate.mode()
finally:
    bc._RC = real_rc
check("an invalid setting observes", m1 == m2 == "observe", (m1, m2))
check("…and alerts once, urgently", len(sent) == 1 and sent[0][0] == "send_gate_fallback" and sent[0][2], sent)
send_gate._fallback_alerted = False
bc._RC = type("R", (), {"SEND_GATE_MODE": "enforce"})
try:
    check("a valid setting raises no alert", send_gate.mode() == "enforce" and len(sent) == 1, sent)
finally:
    bc._RC = real_rc
ex = open(os.path.join(ROOT, "config", "routing_constants.example.py")).read()
check("the example config says enforce", 'SEND_GATE_MODE = "enforce"' in ex)

print("\n-- other log lines carry no message-derived text --")
from skills import browse
line = browse._log_safe("[3] open https://www.example.com/search?q=planted+words, act click ref 4")
check("a browse step line keeps the host, not the query", "www.example.com" in line and "planted" not in line, line)
check("the page goes to the log as its host", browse._host_of("A Title | https://shop.example.org/p/1?x=y")
      == "shop.example.org")
import io, contextlib, home_route
home_route.LOG = os.path.join(TMP, "home_route_audit.log")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    home_route.audit("ACQUIRE", route="home", user="x", task="planted task words")
check("the route audit's printed copy drops the task", "planted" not in buf.getvalue() and "ACQUIRE" in buf.getvalue(),
      buf.getvalue())
check("…the audit file keeps it", "planted task words" in open(home_route.LOG).read())
import glob as _glob
CONTENT = re.compile(r"\{([^{}]*\b(text|message|body|query|task|content|caption|title|filename|description|reply|answer|"
                     r"fact|facts|inserted|subject|snippet|summary|prompt|question|context|last_page|line|sender|"
                     r"recipient|phone|number|target)\b[^{}]*)\}")
SAFE = re.compile(r"len\(|\[-4:\]|_log_file\(|splitext\(|_log_safe\(|_host_of\(|_tail\(|^e$|^_e$")
ALLOWED = [  # (file, text on the line, reason)
    ("coordinator.py", "routing constants loaded", "a config file name"),
    ("coordinator.py", 'print(f"🔎 {line}")', "the model-check summary"),
    ("skills/media_review.py", "Auto-extracted {inserted}", "a count"),
    ("skills/system_check.py", "r['line']", "check results"),
    ("skills/web_utils.py", "r.get('title')", "the __main__ self-test only"),
    ("skills/self_heal.py", "self_heal: {note}", "a runner error note, in the heal log"),
    ("skills/watches.py", "(dry run, not sent)", "a --dry-run by hand"),
    ("skills/rotate_exit.py", "({target})", "a VPN exit's host name"),
    ("skills/rotate_exit.py", "routed through {target}", "a VPN exit's host name"),
]
loose = []
for rel in ["coordinator.py", "dream_cycle.py", "dispatcher.py", "home_route.py"] + \
        sorted(os.path.relpath(p, ROOT) for p in _glob.glob(os.path.join(ROOT, "skills", "*.py"))):
    if rel in ("skills/pdf_watcher.py",):      # writes to data/logs/pdf_watcher.log (behind the read rule)
        continue
    for i, src in enumerate(open(os.path.join(ROOT, rel)), 1):
        if "print(" not in src or src.lstrip().startswith("#"):
            continue
        for m in CONTENT.finditer(src):
            expr = m.group(1).strip()
            if SAFE.search(expr):
                continue
            if any(rel == f and t in src for f, t, _ in ALLOWED):
                continue
            loose.append(f"{rel}:{i}: {{{expr}}}")
check("no print in Chip's own processes interpolates message-like text", not loose, loose[:10])

print("\n-- owner-only umask at every entry point; the apt wrapper keeps 022 --")
import ast
for rel in ("coordinator.py", "dispatcher.py", "skills/browser_service.py", "skills/pdf_watcher.py",
            "signal_watchdog.py", "vpn_guard.py"):
    tree = ast.parse(open(os.path.join(ROOT, rel)).read())
    mains = [n for n in tree.body if isinstance(n, ast.If) and "__main__" in ast.unparse(n.test)]
    first = mains[-1].body[0] if mains else None
    check(f"{rel}: umask 077 is the first thing __main__ does",
          first is not None and ast.unparse(first) == "os.umask(63)", first and ast.unparse(first))
up = open(os.path.join(ROOT, "scripts", "apt_upgrade.py")).read()
i = up.index("run(WRAPPER_CMD")
check("apt_upgrade runs the root wrapper under umask 022 and restores it",
      "os.umask(0o022)" in up[i - 200:i] and "os.umask(old_mask)" in up[i:i + 120])

shutil.rmtree(TMP, ignore_errors=True)
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
