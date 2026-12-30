"""
secrets_mask.py — key-shaped strings never reach a log, the chat history, memory, the vault or a model.

29 Dec 2026 (the security triage, H2): people paste keys into chats, and logs keep them. Every inbound Signal message, long-message attachment and vault ingest goes through mask() first; the coordinator's
stdout/stderr (which systemd appends to coordinator.log) go through MaskedStream; call_logger's handler gets
MaskFilter. A message that carried a key gets one line in its reply (notice()).

Masked: known key shapes (Anthropic, Google API, GitHub, Tailscale, Slack, Google OAuth, AWS, OpenAI-style,
private-key blocks) and the values of .env entries whose NAME says secret (KEY, TOKEN, SECRET, PASSWORD, ICS_URL,
WEBHOOK, CREDENTIAL) and that are 12+ characters. Phone numbers, emails and other .env values are left alone.
"""
import logging
import os
import re
import threading
import time

MASK = "[key masked]"

# (kind, pattern) — order matters: the specific sk-ant- shape before the generic sk- one.
SHAPES = [
    ("private key", r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)"),
    ("Anthropic API key", r"sk-ant-[A-Za-z0-9_\-]{8,}"),
    ("API key", r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{32,}"),
    ("Google API key", r"AIza[0-9A-Za-z_\-]{30,}"),
    ("GitHub token", r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"),
    ("Tailscale key", r"\btskey-[A-Za-z0-9\-]{10,}"),
    ("Slack token", r"\bxox[abprs]-[0-9A-Za-z\-]{10,}"),
    ("Google OAuth secret", r"\bGOCSPX-[A-Za-z0-9_\-]{10,}"),
    ("Google OAuth token", r"\b1//0[0-9A-Za-z_\-]{20,}|\bya29\.[0-9A-Za-z_\-]{20,}"),
    ("AWS key", r"\bAKIA[0-9A-Z]{16}\b"),
]
_SHAPES = [(k, re.compile(p)) for k, p in SHAPES]

SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|ICS_URL|WEBHOOK|CREDENTIAL", re.I)
MIN_ENV_LEN = 12

_env_cache = {"path": None, "mtime": None, "values": []}
_lock = threading.Lock()


def _env_path():
    ws = os.environ.get("CHIP_WORKSPACE") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.environ.get("CHIP_ENV_FILE") or os.path.join(ws, ".env")


def _env_values():
    """Secret .env values, longest first, re-read when the file changes. Never printed."""
    p = _env_path()
    try:
        mt = os.path.getmtime(p)
    except OSError:
        return []
    with _lock:
        if _env_cache["path"] == p and _env_cache["mtime"] == mt:
            return _env_cache["values"]
        vals = []
        try:
            for line in open(p, errors="replace"):
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name, _, value = line.partition("=")
                name = name.replace("export ", "").strip()
                value = value.strip().strip('"').strip("'")
                if SECRET_NAME.search(name) and len(value) >= MIN_ENV_LEN:
                    vals.append(value)
        except OSError:
            vals = []
        vals = sorted(set(vals), key=len, reverse=True)
        _env_cache.update(path=p, mtime=mt, values=vals)
        return vals


def mask(text):
    """(masked text, [kinds found]). Non-strings come back unchanged with no kinds."""
    if not isinstance(text, str) or not text:
        return text, []
    kinds = []
    out = text
    for v in _env_values():
        if v in out:
            out = out.replace(v, MASK)
            kinds.append("key from Chip's settings")
    for kind, rx in _SHAPES:
        out, n = rx.subn(MASK, out)
        if n:
            kinds.append(kind)
    seen = []
    for k in kinds:
        if k not in seen:
            seen.append(k)
    return out, seen


def mask_text(text):
    return mask(text)[0]


# ─── card and account numbers on their way into a prompt (29 Dec 2026, triage F-06) ─────────────────────────
# Separate from mask(): that one rewrites what is STORED. This one is applied to vault text and facts as they are put
# into a model's context (coordinator.retrieve_rag / retrieve_facts_rag); the stored text keeps the number.
# A card number = 13-19 digits in one run or in a card's own grouping, with a card network's first digits AND a valid
# Luhn check digit: Luhn alone passes one number in ten, and file timestamps and 15-digit ear tags are that long.
_CARD = re.compile(r"(?<![\w.,/-])(?:\d{13,19}|\d{4}([ -])\d{4}\1\d{4}\1\d{1,7}|\d{4}([ -])\d{6}\2\d{4,5})(?![\w/-]|[.,]\d)")
_CARD_FIRST = re.compile(r"3[04-9]|4|5|6|2(?:22[1-9]|2[3-9]\d|[3-6]\d\d|7[01]\d|720)")
_ACCOUNT = re.compile(
    r"(?i)\b(acc(?:oun)?t|a/c)\b((?:[\s.:#=*-]|\b(?:number|num|no|nbr|is|ending|in)\b)*)"
    r"(?!(?:19|20)\d\d-\d\d-\d\d)(\d(?:[ -]?\d){5,})(?![\d/]|[.,]\d)")


def _luhn(digits):
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch) * (2 if i % 2 else 1)
        total += d - 9 if d > 9 else d
    return total % 10 == 0


def mask_digits(text):
    """Card numbers and account numbers down to their last 4. Non-strings come back unchanged."""
    if not isinstance(text, str) or not text:
        return text

    def card(m):
        d = re.sub(r"\D", "", m.group(0))
        return f"[card ending {d[-4:]}]" if _CARD_FIRST.match(d) and _luhn(d) else m.group(0)

    def account(m):
        d = re.sub(r"\D", "", m.group(3))
        return f"{m.group(1)}{m.group(2)}[number ending {d[-4:]}]"

    return _ACCOUNT.sub(account, _CARD.sub(card, text))


def notice(kinds):
    what = " and ".join(kinds) if kinds else "a key"
    article = "" if what.startswith(("a ", "an ")) else ("an " if what[0].lower() in "aeiou" else "a ")
    return (f"(Your message had {article}{what} in it. I masked it before saving it or sending it to a model; "
            f"it did travel over Signal, so rotate it if it was real.)")


# ─── per-sender pending notice: set where the message is read, taken once its turn opens ────────────────────
_pending = {}
NOTICE_TTL = 600


def remember(sender, kinds):
    if kinds:
        prev = _pending.get(sender, ([], 0))[0]
        _pending[sender] = (prev + [k for k in kinds if k not in prev], time.time())


def take(sender):
    kinds, t = _pending.pop(sender, ([], 0))
    return kinds if kinds and time.time() - t < NOTICE_TTL else []


# ─── log sinks ──────────────────────────────────────────────────────────────────────────────────────────────
class MaskedStream:
    """Wraps sys.stdout / sys.stderr: every write is masked first."""

    def __init__(self, stream):
        self._s = stream

    def write(self, s):
        return self._s.write(mask_text(s) if isinstance(s, str) else s)

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def __getattr__(self, name):
        return getattr(self._s, name)


class MaskFilter(logging.Filter):
    def filter(self, record):
        try:
            msg = record.getMessage()
            masked = mask_text(msg)
            if masked != msg:
                record.msg, record.args = masked, None
        except Exception:
            pass
        return True


def install_streams():
    """Idempotent: wrap the process's stdout and stderr."""
    import sys
    if not isinstance(sys.stdout, MaskedStream):
        sys.stdout = MaskedStream(sys.stdout)
    if not isinstance(sys.stderr, MaskedStream):
        sys.stderr = MaskedStream(sys.stderr)
