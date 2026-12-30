"""
inbox.py — files and long texts the admin sends Chip, copied where a Claude Code session may read them.

29 Dec 2026 (the security triage, Phase 0): Claude Code sessions are kept away from the household's records
(auto-mode rule, permission tiers), but the admin's pass-through of texts and files via Signal stays useful. A copy
of each long text, text file, PDF and Office document from the ADMIN's own phone lands in data/inbox/ (0600, folder
0700), and sessions read that folder freely.

Not copied: photos, audio and video (receipts and personal pictures stay out), anything whose caption says receipt,
and anything from other household members. Text arrives already masked (skills/secrets_mask.py). memory_maint prunes
copies older than 30 days.
"""
import os
import re
import time

KEEP_DAYS = 30
DOC_EXTS = {".txt", ".md", ".markdown", ".text", ".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls",
            ".odt", ".ods", ".odp", ".rtf", ".csv", ".json", ".octet-stream", ".pages", ".numbers", "",
            ".x-signal-plain", ".plain"}   # Signal's long message / text/plain saved as <ts>_<last4>.<subtype>
# not ".key": a Keynote deck shares it with private keys, and the inbox is open to Claude Code sessions
_RECEIPT = re.compile(r"\breceipts?\b", re.I)


def inbox_dir():
    ws = os.environ.get("CHIP_WORKSPACE") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.environ.get("CHIP_INBOX_DIR") or os.path.join(ws, "data", "inbox")


def _admin():
    try:
        import chip_config
        return chip_config.ADMIN_PHONE
    except Exception:
        return None


def wanted(sender, name, caption=None, admin=None):
    if not sender or sender != (admin if admin is not None else _admin()):
        return False
    if caption and _RECEIPT.search(caption):
        return False
    base = os.path.basename(str(name or ""))
    if base.endswith(".part"):
        base = base[:-5]
    return os.path.splitext(base)[1].lower() in DOC_EXTS


def copy(sender, name, data, caption=None, admin=None):
    """Write data (bytes or str) as data/inbox/<name>; returns the path, or None when not wanted / on error.
    The same name again overwrites (the text branch rewrites its masked copy)."""
    if not wanted(sender, name, caption, admin):
        return None
    try:
        d = inbox_dir()
        os.makedirs(d, mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
        base = os.path.basename(str(name))
        if base.endswith(".part"):
            base = base[:-5]
        path = os.path.join(d, base)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data.encode("utf-8") if isinstance(data, str) else data)
        os.chmod(path, 0o600)
        return path
    except Exception as e:
        print(f"⚠️ inbox copy failed: {type(e).__name__}")
        return None


def prune(days=KEEP_DAYS, now=None):
    d = inbox_dir()
    if not os.path.isdir(d):
        return 0
    cutoff = (now or time.time()) - days * 86400
    gone = 0
    for n in os.listdir(d):
        p = os.path.join(d, n)
        try:
            if os.path.isfile(p) and os.path.getmtime(p) < cutoff:
                os.remove(p)
                gone += 1
        except OSError:
            pass
    return gone
