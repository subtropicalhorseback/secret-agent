"""The nightly overwatch (20 Dec 2026): health by code, security on the whole day.

The old one read ~35 minutes of a 24-hour journal (firewall noise) and said
NOMINAL on five nights a job failed. Standalone, no pytest, no network: temp
logs, a stubbed journal and model. Invented data. Exits non-zero on failure.
"""
import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta

T = tempfile.mkdtemp(prefix="overwatch_")
os.environ["CHIP_WORKLOG_DIR"] = os.path.join(T, "wl")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from skills import overwatch as ow  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


NOW = datetime(2030, 3, 10, 1, 0, 0)
ow.LOGS = os.path.join(T, "logs")
ow.WORKLOG_DIR = os.environ["CHIP_WORKLOG_DIR"]
ow.SYSTEM_STATE = os.path.join(T, "logs", "system", "state.json")
ow.FIXES_DB = os.path.join(T, "fixes.db")
os.makedirs(os.path.join(ow.LOGS, "system")); os.makedirs(ow.WORKLOG_DIR)


def stamp(hours_ago, minutes=0):
    return (NOW - timedelta(hours=hours_ago, minutes=minutes)).strftime("[%Y-%m-%d %H:%M:%S]")


def write(name, lines):
    open(os.path.join(ow.LOGS, name), "w").write("\n".join(lines) + "\n")


print("health: quiet day")
write("dispatcher.log", [f"{stamp(30)} nightly_merge: failed (exit 1) in 5s",     # older than 24 h
                         f"{stamp(20)} nightly_merge: ok (exit 0) in 5s",
                         f"{stamp(10)} weather_poll: failed (exit 1) in 20s",     # one blip, then ok
                         f"{stamp(9)} weather_poll: ok (exit 0) in 3s"])
json.dump({"at": "2030-03-09T07:00:01", "results": {"Disk": {"ok": True}}}, open(ow.SYSTEM_STATE, "w"))
check("nothing failing: all clear", ow.health(NOW) == [], ow.health(NOW))

print("health: what the old overwatch missed")
write("dispatcher.log", [f"{stamp(23)} nightly_merge: failed (exit 1) in 400s",
                         f"{stamp(5)} weather_poll: failed (exit 1) in 20s",
                         f"{stamp(4)} weather_poll: ok (exit 0) in 3s"])
write("signal_watchdog.log.1", [f"{stamp(12)} Self-test: send failed"])
write("vpn_guard.log", [f"{stamp(3)} outbox vpn_down (urgent): queued",
                        f"{stamp(2)} DOWN — rotation race, healed"])
json.dump({"at": "2030-03-09T07:00:01", "results": {"Disk": {"ok": True},
                                                    "split set: widget": {"ok": False}}},
          open(ow.SYSTEM_STATE, "w"))
open(os.path.join(ow.WORKLOG_DIR, "2030-03-09.jsonl"), "w").write(
    json.dumps({"ts": "2030-03-09T19:45:15", "event": "send", "verdict": "refused"}) + "\n")
c = sqlite3.connect(ow.FIXES_DB)
c.execute("CREATE TABLE staged_fixes (fix_id TEXT, status TEXT, status_at TEXT)")
c.execute("INSERT INTO staged_fixes VALUES ('FIX-0042', 'failed', '2030-03-09T16:48:20')")
c.commit(); c.close()
h = ow.health(NOW)
joined = " | ".join(h)
check("a job whose last run failed is named", "job nightly_merge: 1 of 1 runs failed" in joined, h)
check("a one-off blip that recovered is not", "weather_poll" not in joined, h)
check("watchdog failures, VPN outage alerts, failing checks, refusals and failed heals are each a line",
      "Signal watchdog: 1" in joined and "VPN: 1 outage" in joined and "split set: widget" in joined
      and "1 message(s) held back" in joined and "FIX-0042" in joined, h)
check("a rotation-race DOWN with no alert is not an outage", joined.count("VPN") == 1, h)

print("security: the whole day, firewall counted, noise dropped")
ufw_lan = ("Mar 09 {t} chip kernel: [UFW BLOCK] IN=eth0 OUT= SRC=192.168.55.20 DST=224.0.0.251 "
           "LEN=32 PROTO=UDP DPT=5353")
noise = "Mar 09 03:00:01 chip (sd-exec-[1]: /usr/lib/systemd/system-generators/systemd-fstab-generator failed with exit status 1."
late = "Mar 10 00:58:00 chip sshd[4242]: Failed password for root from 203.0.113.9 port 51515 ssh2"
journal = "\n".join([ufw_lan.format(t=f"{h % 24:02d}:{m:02d}:00") for h in range(1, 24) for m in range(0, 60, 1)]
                    + [noise, late])
body, fw, span = ow.digest(journal)
check("4,000+ LAN firewall lines are a count, not text", "UFW" not in body and "from the LAN" in fw
      and fw.startswith("1,380 firewall blocks"), (fw, body[:200]))
check("the last line of the day reaches the model", "Failed password for root from 203.0.113.9" in body,
      body[-300:])
check("known noise is dropped", "fstab-generator" not in body, body)
check("the window is stated", span == ("Mar 09 01:00:00", "Mar 10 00:58:00"), span)
SEEN = []
sec, fw = ow.security(ask=lambda p: SEEN.append(p) or "Flag: repeated root password failures from 203.0.113.9.",
                      journal=journal)
check("the model sees the late auth failure and its finding is kept", SEEN and "203.0.113.9" in SEEN[0]
      and "203.0.113.9" in sec, sec)
SEEN.clear()
sec, fw = ow.security(ask=lambda p: SEEN.append(p) or "NOMINAL",
                      journal="\n".join([ufw_lan.format(t="01:00:00")] * 50 + [noise]))
check("only firewall noise and boot noise: NOMINAL with no model call", sec == "NOMINAL" and not SEEN, (sec, SEEN))
outside = ("Mar 09 04:00:00 chip kernel: [UFW BLOCK] IN=eth0 OUT= SRC=198.51.100.7 DST=192.168.55.2 "
           "LEN=40 PROTO=TCP DPT=22")
body, fw, _ = ow.digest("\n".join([outside] * 3))
check("blocks from outside the LAN go to the model, counted", "198.51.100.7 -> port 22 ×3" in body
      and "from outside" in fw, (body, fw))

print("the report")
ok, lines = ow.report(ask=lambda p: "NOMINAL", journal="", now=NOW)
check("problems make it not nominal, one line each", not ok and lines[0] == "Health:"
      and any("nightly_merge" in l for l in lines) and lines[-1].startswith("Security: NOMINAL"), lines)
write("dispatcher.log", []); write("signal_watchdog.log.1", []); write("vpn_guard.log", [])
json.dump({"at": "x", "results": {}}, open(ow.SYSTEM_STATE, "w"))
os.remove(os.path.join(ow.WORKLOG_DIR, "2030-03-09.jsonl")); os.remove(ow.FIXES_DB)
ok, lines = ow.report(ask=lambda p: "NOMINAL", journal="", now=NOW)
check("a clean day: nominal", ok and lines[0] == "Health: all clear (24 h)", lines)

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
