"""
skills/outbox.py — background scripts tell Chip, and Chip decides what reaches a phone
======================================================================================
Added 20 Nov 2026 (One Voice spec, A.3).

vpn_guard, the dispatcher, the healer and the pip report run outside the
coordinator process (cron, systemd units). Each used to open the signal-cli
socket and message the admin directly: lease releases, all-clears, queue
notices, a 3,000-character healer transcript. Now they call notify(), which
writes one small JSON file to data/outbox/. Chip's 60-second beat drains it:

  urgent     one message per beat, all urgent events together, prefixed
             [Chip] — VPN down and staying down, a job failing repeatedly, a
             heal's result, a request lost to a restart.
  routine    appended to data/outbox/digest.jsonl and reported in the nightly
             summary the admin already gets (dream cycle). No message at the
             time: a normal lease release or a monthly package list is not
             worth a buzz.

The beat writes data/outbox/.heartbeat. If that is more than STALE_AFTER old
when notify() is called, Chip is not consuming, so an URGENT event is sent
directly instead (the emergency path) and recorded as sent. Routine events
always wait. signal_watchdog keeps its own direct path: its whole job is the
case where Chip cannot speak.

Standalone on purpose: no coordinator import, so it works mid-restart.
"""
import glob
import json
import os
import socket
import sys
import time
import uuid
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from chip_config import WORKSPACE  # noqa: E402

STALE_AFTER = 180   # seconds; the beat runs every 60
SIGNAL_SOCKET = os.getenv("SIGNAL_SOCKET", "/run/signal-cli/signal.sock")


def _dir():
    if os.getenv("CHIP_OUTBOX_DIR"):
        return os.environ["CHIP_OUTBOX_DIR"]
    # Under the test suite, never the live outbox (3 Dec 2026: with the send
    # gate enforcing, a test's refused send would land in the admin's digest).
    main = os.path.abspath(getattr(sys.modules.get("__main__"), "__file__", "") or "")
    if main.startswith(os.path.join(WORKSPACE, "tests") + os.sep):
        import tempfile
        return os.path.join(tempfile.gettempdir(), "chip_test_outbox")
    return f"{WORKSPACE}/data/outbox"


def _heartbeat_path():
    return os.path.join(_dir(), ".heartbeat")


def beat():
    """Called by Chip's 60-second loop: 'I am consuming the outbox'."""
    os.makedirs(_dir(), exist_ok=True)
    with open(_heartbeat_path(), "w") as f:
        f.write(datetime.now().isoformat(timespec="seconds"))


def heartbeat_age():
    try:
        return time.time() - os.path.getmtime(_heartbeat_path())
    except OSError:
        return None


def chip_consuming():
    age = heartbeat_age()
    return age is not None and age <= STALE_AFTER


def direct_send(text, recipient=None, attachments=None):
    """The emergency path: straight to signal-cli. Returns True on a matched,
    error-free reply. attachments: file paths (grounded-documents spec 4.3)."""
    if recipient is None:
        from chip_config import ADMIN_PHONE
        recipient = ADMIN_PHONE
    req_id = 7000 + int(time.time()) % 1000
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(20)
        s.connect(SIGNAL_SOCKET)
        params = {"recipient": [recipient], "message": text}
        if attachments:
            params["attachments"] = [str(a) for a in attachments]
        s.sendall((json.dumps({"jsonrpc": "2.0", "method": "send", "id": req_id,
                               "params": params}) + "\n").encode())
        buf, deadline = b"", time.time() + 20
        while time.time() < deadline:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
            for line in buf.split(b"\n"):
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if r.get("id") == req_id:
                    s.close()
                    return not r.get("error")
        s.close()
    except Exception as e:
        print(f"outbox direct send failed: {e}")
    return False


def notify(kind, text, urgent=False, source=None, **fields):
    """Hand an event to Chip. Returns 'queued', 'sent-direct' or 'failed'."""
    ev = {"id": uuid.uuid4().hex[:10], "ts": datetime.now().isoformat(timespec="seconds"),
          "kind": kind, "text": str(text).strip(), "urgent": bool(urgent),
          "source": source or os.path.basename(sys.argv[0] or "?")}
    ev.update(fields)
    os.makedirs(_dir(), exist_ok=True)
    if urgent and not chip_consuming():
        ok = direct_send(f"[Chip] {ev['text']}")
        ev["sent_direct"] = bool(ok)
        _append_digest(ev)        # the nightly summary still records it
        return "sent-direct" if ok else "failed"
    tmp = os.path.join(_dir(), f".{ev['id']}.tmp")
    final = os.path.join(_dir(), f"{ev['ts'].replace(':', '')}-{ev['id']}.json")
    try:
        with open(tmp, "w") as f:
            json.dump(ev, f)
        os.replace(tmp, final)                # atomic: the drain never sees half a file
        return "queued"
    except Exception as e:
        print(f"outbox write failed: {e}")
        if urgent:
            return "sent-direct" if direct_send(f"[Chip] {ev['text']}") else "failed"
        return "failed"


def _append_digest(ev):
    try:
        with open(os.path.join(_dir(), "digest.jsonl"), "a") as f:
            f.write(json.dumps(ev) + "\n")
    except Exception as e:
        print(f"outbox digest write failed: {e}")


def drain():
    """Take every queued event (oldest first). Routine ones go to the digest
    here; urgent ones are returned for Chip to send as one message."""
    urgent = []
    for p in sorted(glob.glob(os.path.join(_dir(), "*.json"))):
        try:
            ev = json.load(open(p))
        except Exception:
            ev = None
        try:
            os.remove(p)
        except OSError:
            pass
        if not ev:
            continue
        if ev.get("urgent"):
            urgent.append(ev)
        _append_digest(ev)
    return urgent


def compose(urgent_events):
    """One message for everything urgent in this beat."""
    if not urgent_events:
        return ""
    if len(urgent_events) == 1:
        return urgent_events[0]["text"]
    return "\n\n".join(f"• {e['text']}" for e in urgent_events)


def take_digest():
    """For the nightly summary: today's events as short lines, then clear."""
    p = os.path.join(_dir(), "digest.jsonl")
    if not os.path.exists(p):
        return []
    lines = []
    try:
        for raw in open(p):
            try:
                ev = json.loads(raw)
            except Exception:
                continue
            first = ev.get("text", "").splitlines()[0][:140] if ev.get("text") else ""
            flag = " (sent directly — Chip was down)" if ev.get("sent_direct") else ""
            lines.append(f"{ev.get('ts', '')[11:16]} {first}{flag}")
        os.replace(p, p + ".prev")
    except Exception as e:
        print(f"outbox digest read failed: {e}")
    return lines


# ─── File deliveries from out-of-process jobs (grounded-documents spec 4.3) ───
# A pipeline script hands Chip a file to send; Chip's 60-second beat sends it
# with send_signal_file and writes a receipt (sent / failed / unknown) that the
# script polls. Delivery status comes only from signal-cli's answer (I5).

RECEIPT_TTL_DAYS = 7


def _deliveries_dir():
    return os.path.join(_dir(), "deliveries")


def _receipts_dir():
    return os.path.join(_dir(), "receipts")


def _safe_key(key):
    import re as _re
    k = _re.sub(r"[^A-Za-z0-9_.-]", "_", str(key or ""))[:120]
    if not k:
        raise ValueError("receipt key required")
    return k


def deliver_file(path, caption, recipient, receipt_key, kind="scheduled"):
    """Queue one file for Chip to send. Atomic write; returns the file written."""
    d = _deliveries_dir()
    os.makedirs(d, exist_ok=True)
    key = _safe_key(receipt_key)
    ev = {"path": str(path), "caption": str(caption or ""), "recipient": recipient,
          "key": key, "kind": kind, "ts": datetime.now().isoformat(timespec="seconds")}
    final = os.path.join(d, f"{datetime.now():%Y%m%dT%H%M%S%f}-{key}.json")
    tmp = os.path.join(d, f".{key}.tmp")
    with open(tmp, "w") as f:
        json.dump(ev, f)
    os.replace(tmp, final)
    return final


def drain_deliveries():
    """Take every queued delivery, oldest first (removing each)."""
    out = []
    for p in sorted(glob.glob(os.path.join(_deliveries_dir(), "*.json"))):
        try:
            ev = json.load(open(p))
        except Exception:
            ev = None
        try:
            os.remove(p)
        except OSError:
            pass
        if ev and ev.get("key"):
            out.append(ev)
    return out


def write_receipt(key, status):
    if status not in ("sent", "failed", "unknown"):
        raise ValueError(f"bad receipt status {status!r}")
    d = _receipts_dir()
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, f"{_safe_key(key)}.json")
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"status": status, "at": datetime.now().isoformat(timespec="seconds")}, f)
    os.replace(tmp, p)


def read_receipt(key):
    """'sent' | 'failed' | 'unknown', or None while no receipt exists yet."""
    try:
        return json.load(open(os.path.join(_receipts_dir(), f"{_safe_key(key)}.json"))).get("status")
    except Exception:
        return None


def prune_receipts(days=RECEIPT_TTL_DAYS):
    cutoff, n = time.time() - days * 86400, 0
    for p in glob.glob(os.path.join(_receipts_dir(), "*.json")):
        try:
            if os.path.getmtime(p) < cutoff:
                os.remove(p); n += 1
        except OSError:
            pass
    return n
