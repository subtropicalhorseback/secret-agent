"""
skills/overwatch.py — the dream cycle's nightly health and security read
=========================================================================
20 Dec 2026. The old overwatch sent Gemini the first 20,000 characters of a
day's journal warnings: about 35 minutes of 24 hours, nearly all firewall
blocks of LAN multicast, with a security-only prompt. It said NOMINAL on all
five nights memory consolidation failed (16-20 Dec).

Now two parts:
  health()    by code, no model, last 24 h: jobs whose last run failed (or that
              failed 3+ times), send-gate refusals, watchdog self-test failures,
              VPN outage alerts, system checks failing now, heals that failed.
  security()  the whole 24-hour journal, firewall blocks counted by source
              (LAN or not), known noise dropped, repeats collapsed; only what
              is left goes to the model, and nothing left = NOMINAL, no call.
"""
import glob
import gzip
import ipaddress
import json
import os
import re
import sqlite3
import subprocess
from collections import Counter
from datetime import datetime, timedelta

from chip_config import WORKSPACE

LOGS = f"{WORKSPACE}/data/logs"
WORKLOG_DIR = os.environ.get("CHIP_WORKLOG_DIR", f"{WORKSPACE}/data/worklog")
SYSTEM_STATE = f"{LOGS}/system/state.json"
FIXES_DB = f"{WORKSPACE}/data/memory/chip_fixes.db"
MODEL_CHARS = 20000
JOB_FAILS_REPORTED = 3          # a job that failed this often counts even if its last run passed

NOISE = [re.compile(p) for p in (
    r"systemd-fstab-generator.*(home\.mount|failed with exit status)",
    r"fstab-generator failed with exit status",
    r"alsa-restore\.rules",
    r"wpa_supplicant(\[\d+\])?: (nl80211|bgscan)",
    r"bluetooth\.service: ConfigurationDirectory",
)]
_STAMP = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\]")


def _lines(path):
    try:
        opener = gzip.open if path.endswith(".gz") else open
        with opener(path, "rt", errors="replace") as f:
            return f.read().splitlines()
    except OSError:
        return []


def _recent(paths, since):
    """Bracket-stamped log lines at or after `since`, oldest first."""
    out = []
    for p in paths:
        for line in _lines(p):
            m = _STAMP.match(line)
            if m and m.group(1) >= since.strftime("%Y-%m-%d %H:%M:%S"):
                out.append(line)
    return sorted(out)


def _log_pair(name):
    return [p for p in (f"{LOGS}/{name}.log.1", f"{LOGS}/{name}.log") if os.path.exists(p)]


def health(now=None):
    """One line per problem in the last 24 hours (empty = all clear)."""
    now = now or datetime.now()
    since = now - timedelta(hours=24)
    issues = []

    runs = {}
    for line in _recent(_log_pair("dispatcher"), since):
        m = re.match(r"^\[([^\]]+)\] (\S+): (ok|failed|timeout)\b", line)
        if m:
            runs.setdefault(m.group(2), []).append((m.group(1), m.group(3)))
    for job, rs in sorted(runs.items()):
        bad = [r for r in rs if r[1] != "ok"]
        if bad and (rs[-1][1] != "ok" or len(bad) >= JOB_FAILS_REPORTED):
            issues.append(f"job {job}: {len(bad)} of {len(rs)} runs failed, last at {bad[-1][0][11:16]}"
                          + ("" if rs[-1][1] != "ok" else " (latest run ok)"))

    refused = 0
    for p in sorted(glob.glob(f"{WORKLOG_DIR}/*.jsonl*"))[-3:]:
        for line in _lines(p):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("event") == "send" and r.get("verdict") == "refused" \
                    and str(r.get("ts", "")) >= since.isoformat(timespec="seconds"):
                refused += 1
    if refused:
        issues.append(f"{refused} message(s) held back by the send gate")

    wd = [l for l in _recent(_log_pair("signal_watchdog"), since)
          if "Self-test: send failed" in l or "Socket not alive" in l]
    if wd:
        issues.append(f"Signal watchdog: {len(wd)} failed self-test(s), last at {wd[-1][12:17]}")

    vpn = [l for l in _recent(_log_pair("vpn_guard"), since) if "outbox vpn_down" in l]
    if vpn:
        issues.append(f"VPN: {len(vpn)} outage alert(s), last at {vpn[-1][12:17]}")

    try:
        st = json.load(open(SYSTEM_STATE))
        failing = [n for n, r in (st.get("results") or {}).items() if not r.get("ok")]
        if failing:
            issues.append(f"system check ({str(st.get('at', ''))[11:16]}) failing: {', '.join(failing)}")
    except (OSError, ValueError):
        pass

    try:
        c = sqlite3.connect(f"file:{FIXES_DB}?mode=ro", uri=True)
        rows = c.execute("SELECT fix_id FROM staged_fixes WHERE status='failed' AND status_at >= ?",
                         (since.isoformat(timespec="seconds"),)).fetchall()
        c.close()
        if rows:
            issues.append(f"heal(s) failed: {', '.join(r[0] for r in rows)}")
    except sqlite3.Error:
        pass
    return issues


_LAN_NETS = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10",
    "127.0.0.0/8", "224.0.0.0/4", "255.255.255.255/32", "fc00::/7", "fe80::/10", "ff00::/8", "::1/128")]


def _lan(addr):
    """The home network, the tailnet, link-local and multicast. Not
    ipaddress.is_private, which also counts documentation and reserved ranges."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return any(ip.version == n.version and ip in n for n in _LAN_NETS)


def digest(text):
    """(text for the model or "", firewall summary line, first/last times).
    Firewall blocks are counted, never sent; noise dropped; repeats collapsed."""
    lines = [l for l in text.splitlines() if l.strip() and not l.startswith("-- ")]
    if not lines:
        return "", "", ("", "")
    span = (lines[0][:15], lines[-1][:15])
    lan, outside, rest = 0, Counter(), Counter()
    for l in lines:
        if "UFW BLOCK" in l:
            src = (re.search(r"\bSRC=(\S+)", l) or [None, ""])[1]
            if _lan(src):
                lan += 1
            else:
                dpt = (re.search(r"\bDPT=(\d+)", l) or [None, "?"])[1]
                outside[f"{src} -> port {dpt}"] += 1
            continue
        if any(p.search(l) for p in NOISE):
            continue
        body = re.sub(r"^\S+ \d+ [\d:]+ \S+ ", "", l)       # drop the timestamp and host
        rest[re.sub(r"\[\d+\]", "", body)] += 1
    fw = f"{lan + sum(outside.values()):,} firewall blocks, {lan:,} from the LAN"
    if outside:
        fw += "; from outside: " + ", ".join(f"{k} ×{v}" for k, v in outside.most_common(10))
    keep = [f"{n}× {b}" if n > 1 else b for b, n in rest.most_common()]
    if outside:
        keep.append("FIREWALL BLOCKS FROM OUTSIDE THE LAN: " + ", ".join(
            f"{k} ×{v}" for k, v in outside.most_common(20)))
    body = "\n".join(keep)
    return body[:MODEL_CHARS], fw, span


def security(ask=None, journal=None):
    """('NOMINAL' or a short finding, firewall summary)."""
    if journal is None:
        try:
            journal = subprocess.check_output(["journalctl", "-p", "4", "--no-pager", "--since",
                                               "24 hours ago"], timeout=30).decode("utf-8", "replace")
        except Exception as e:
            return f"journal not read ({e})", ""
    body, fw, span = digest(journal)
    if not body:
        return "NOMINAL", fw
    prompt = ("Security analyst reviewing a Raspberry Pi home server's journal warnings for the "
              f"24 hours {span[0]} to {span[1]}. Firewall blocks from the LAN were counted and left "
              f"out ({fw}); known boot noise was dropped; repeats are collapsed as 'N× line'.\n"
              "Flag only: SSH brute force, repeated auth failures from unknown IPs, unexpected "
              "service crashes, unusual outbound connections, firewall blocks from outside the LAN "
              "that look like probing. Otherwise respond exactly: NOMINAL. If flagging, 1-2 plain "
              f"sentences.\nLINES:\n{body}")
    if ask is None:
        from skills import llm
        def ask(p):
            return llm.gemini_sync(p, timeout=60)
    try:
        res = (ask(prompt) or "").strip()
    except Exception as e:
        res = f"security read failed ({type(e).__name__})"
    return (res or "security read returned nothing"), fw


def report(ask=None, journal=None, now=None):
    """(nominal, lines) for the dream cycle's message."""
    issues = health(now)
    sec, fw = security(ask, journal)
    sec_ok = "NOMINAL" in sec.upper()
    lines = (["Health: all clear (24 h)"] if not issues else ["Health:"] + [f"• {i}" for i in issues])
    lines.append("Security: " + ("NOMINAL" if sec_ok else sec) + (f" ({fw})" if fw else ""))
    return (not issues and sec_ok), lines
