"""skills/system_check.py + scripts/apt_upgrade.py: the system-wide upgrade guards (15 Dec 2026).

Standalone, no pytest. apt, dpkg-query, systemctl and sudo are stubbed with invented
package data (only `dpkg --compare-versions`, a pure function, runs for real); the
report and state files live in a temp dir; nothing is upgraded or restarted.
Exits non-zero on failure.
"""
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="system_check_")
os.environ["CHIP_SYSTEM_DIR"] = os.path.join(T, "system")

from skills import system_check as SC  # noqa: E402
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import apt_upgrade as AU  # noqa: E402

SC.SYSTEM_DIR = os.environ["CHIP_SYSTEM_DIR"]
SC.STATE_PATH = os.path.join(SC.SYSTEM_DIR, "state.json")
FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


def fake(pkgs, cands=None, upgradable="", extra=None):
    """A stub `run`. pkgs: {name: (version, source, source_version)}; cands: {name: candidate}."""
    cands = cands or {}
    calls = []

    def run(cmd, timeout=60, **kw):
        calls.append(cmd)
        if cmd[:2] == ["dpkg", "--compare-versions"]:
            return SC.sh(cmd, timeout)                       # real, pure
        if cmd[0] == "dpkg-query":
            return 0, "".join(f"{p}\t{v}\t{s}\t{sv}\tii \n" for p, (v, s, sv) in pkgs.items())
        if cmd[:2] == ["apt-cache", "policy"]:
            return 0, "".join(f"{p}:\n  Installed: {pkgs.get(p, ('(none)',))[0]}\n"
                              f"  Candidate: {cands.get(p, pkgs.get(p, ('(none)',))[0])}\n" for p in cmd[2:])
        if cmd[:3] == ["apt", "list", "--upgradable"]:
            return 0, "Listing...\n" + upgradable
        if extra:
            r = extra(cmd)
            if r is not None:
                return r
        return 0, ""
    run.calls = calls
    return run


print("split package sets")
# The 6 Dec shape (invented numbers): one source, two versions, the lagging binary has a candidate.
lo = {"uno-libs-private": ("4:26.8.3.1-0+deb13u1", "libreoffice", "4:26.8.3.1-0+deb13u1"),
      "ure": ("4:26.8.3.1-0+deb13u1", "libreoffice", "4:26.8.3.1-0+deb13u1"),
      "libreoffice-core-nogui": ("4:25.2.3-2", "libreoffice", "4:25.2.3-2"),
      "libreoffice-writer-nogui": ("4:25.2.3-2", "libreoffice", "4:25.2.3-2"),
      "curl": ("8.14.1-2", "curl", "8.14.1-2")}
splits = SC.split_sets(run=fake(lo, {"libreoffice-core-nogui": "4:26.8.3.1-0+deb13u1",
                                     "libreoffice-writer-nogui": "4:26.8.3.1-0+deb13u1"}))
check("the LibreOffice half-upgrade is flagged, exactly its two kept-back binaries",
      sorted(s[0] for s in splits) == ["libreoffice-core-nogui", "libreoffice-writer-nogui"], splits)
whole = {k: ("4:26.8.3.1-0+deb13u1", "libreoffice", "4:26.8.3.1-0+deb13u1") for k in lo if k != "curl"}
check("nothing when every binary of the set is at the same version", SC.split_sets(run=fake(whole)) == [])
rebuild = {"libfoo1": ("2.0-1+b1", "foo", "2.0-1"), "foo-bin": ("2.0-1", "foo", "2.0-1")}
check("a +b1 rebuild (same source version) is not a split", SC.split_sets(run=fake(rebuild)) == [])
dropped = {"libbar-old": ("1.0-1", "bar", "1.0-1"), "libbar2": ("2.0-1", "bar", "2.0-1")}
check("a binary the newer source no longer builds (no candidate past it) is not a split",
      SC.split_sets(run=fake(dropped)) == [])
rpt = {"libbaz": ("3.0-1+rpt1", "baz", "3.0-1+rpt1"), "baz-tools": ("3.1-1", "baz", "3.1-1")}
check("an +rpt build next to a newer Debian build, with no newer candidate, is not a split",
      SC.split_sets(run=fake(rpt, {"libbaz": "3.0-1+rpt1"})) == [])

mixed = dict(lo)
mixed.update({"librpicam-app1": ("1.13.0-1", "rpicam-apps", "1.13.0-1"),
              "rpicam-apps-lite": ("1.15.0-1", "rpicam-apps", "1.15.0-1")})
sw = SC.system_wide(fake(mixed, {"libreoffice-core-nogui": "4:26.8.3.1-0+deb13u1",
                                 "libreoffice-writer-nogui": "4:26.8.3.1-0+deb13u1", "librpicam-app1": "1.15.0-1"}))
names = [r["name"] for r in sw if not r["ok"]]
check("one result per split SOURCE, so a lasting split can't hide a new one",
      names == ["split set: libreoffice", "split set: rpicam-apps"], names)

print("held back, dpkg audit, reboot needed, old libraries")
hb = SC.held_back(fake({}, upgradable="linux-image-rpi-2712/stable 1:6.18.65-1 arm64 [upgradable from: 1:6.18.39-1]\n"
                                      "mesa-vulkan-drivers/stable 26.2.8-1 arm64 [upgradable from: 25.0.7-2]\n"))
check("held-back packages are parsed", hb == ["linux-image-rpi-2712", "mesa-vulkan-drivers"], hb)
mods = os.path.join(T, "modules")
for k in ("6.12.75+rpt-rpi-2712", "6.18.39+rpt-rpi-2712", "6.18.65+rpt-rpi-2712", "6.18.99+rpt-rpi-v8"):
    os.makedirs(os.path.join(mods, k))
need, newest, running = SC.reboot_needed(mods, running="6.18.39+rpt-rpi-2712")
check("a newer kernel of the running flavour installed: reboot needed (another flavour ignored)",
      need and newest == "6.18.65+rpt-rpi-2712", (need, newest))
check("…and none when the newest is the running one",
      not SC.reboot_needed(mods, running="6.18.65+rpt-rpi-2712")[0])
check("kernels of the running flavour are counted", SC.kernel_count(mods, running="6.18.39+rpt-rpi-2712") == 3)
proc = os.path.join(T, "proc")
for pid, lines in ((100, ["7f00-7f10 r-xp 0 08:01 1 /usr/lib/python3.13/lib.so\n"]),
                   (101, ["7f00-7f10 r-xp 0 08:01 2 /usr/lib/chromium/libEGL.so (deleted)\n",
                          "7f20-7f30 rw-s 0 00:05 3 /dev/shm/.org.chromium (deleted)\n"])):
    os.makedirs(os.path.join(proc, str(pid)))
    open(os.path.join(proc, str(pid), "maps"), "w").writelines(lines)
old = SC.deleted_libs(["chip-browser", "chip"], proc=proc, pids_of=lambda u: [100, 101] if u == "chip-browser" else [])
check("an old library mapped by a CHILD process of the unit is found; /dev/shm is not a library",
      old == {"chip-browser": ["/usr/lib/chromium/libEGL.so"]}, old)

print("the weekly job")
ok_all = lambda names=None: [SC.result(n, True, "fine") for n in (names or ["dpkg", "Tailscale", "Chromium"])]  # noqa: E731
before = {"curl": ("8.14.1-2", "curl", "8.14.1-2"), "tailscale": ("1.106.4", "tailscale", "1.106.4")}
after = {"curl": ("8.14.1-2+deb13u1", "curl", "8.14.1-2+deb13u1"), "tailscale": ("1.106.4", "tailscale", "1.106.4")}
state = {"phase": "before"}
arch = os.path.join(T, "archives"); os.makedirs(arch)
open(os.path.join(arch, "curl_8.14.1-2_arm64.deb"), "w").write("x")
AU.ARCHIVES = arch


def extra(cmd):
    if cmd == AU.WRAPPER_CMD:
        state["phase"] = "after"
        return 100, "E: Could not get lock (invented)"
    return None


def run_job(stale, busy=0, apt_rc=None, seq=None):
    seq = list(seq or [])
    runs = {"n": 0}

    def run(cmd, timeout=60, **kw):
        runs.setdefault("cmds", []).append(cmd)
        if cmd == AU.WRAPPER_CMD:
            state["phase"] = "after"
            return (apt_rc if apt_rc is not None else 0), "Setting up curl ..."
        pk = before if state["phase"] == "before" else after
        return fake(pk)(cmd, timeout)

    def checks(names=None):
        runs["n"] += 1
        return seq.pop(0) if seq else ok_all(names)

    def info(run_):
        return {"held_back": ["mesa-vulkan-drivers"], "reboot_needed": True, "kernel_newest": "6.18.65+rpt-rpi-2712",
                "kernel_running": "6.18.39+rpt-rpi-2712", "old_libraries": stale if state["phase"] == "after" else {}}
    state["phase"] = "before"
    waits = []
    path, rep = AU.upgrade(run=run, checks=checks, wait=waits.append, now=datetime(2026, 12, 20, 3, 0),
                           info=info, system_dir=SC.SYSTEM_DIR, busy=lambda: busy)
    return path, rep, runs, waits


path, rep, runs, waits = run_job({"pdf_watcher": ["/usr/lib/x.so"], "chip": ["/usr/lib/y.so"],
                                  "chip-browser": ["/usr/lib/z.so"]}, busy=1)
cmds = [c for c in runs["cmds"] if c[:2] == ["sudo", "-n"] or c == AU.CHIP_RESTART]
check("the report is written with what changed, old → new",
      os.path.exists(path) and rep["changes"] == [{"package": "curl", "old": "8.14.1-2", "new": "8.14.1-2+deb13u1"}],
      rep.get("changes"))
check("…a rollback line because the old .deb is cached",
      rep["rollback"] == ["sudo apt-get install --allow-downgrades curl=8.14.1-2"], rep["rollback"])
check("only units holding old libraries restart; the browser is skipped while a worker runs; Chip last",
      cmds == [AU.WRAPPER_CMD, AU.RESTART_CMDS["pdf_watcher"], AU.CHIP_RESTART]
      and rep["restarted"] == ["pdf_watcher", "chip"] and "chip-browser" in rep["skipped_restarts"][0], cmds)
check("…then it waits for things to settle", waits[:1] == [AU.SETTLE_SECS], waits)
check("held back and reboot needed are in the report", rep["held_back"] == ["mesa-vulkan-drivers"]
      and rep["reboot_needed"] is True, rep)
path, rep, runs, waits = run_job({}, apt_rc=100)
check("a failed apt run is reported, not raised (the job exits 0)", rep["apt_rc"] == 100, rep["apt_rc"])

bad = lambda: [SC.result("Docker + Pi-hole", False, "missing dns-relay"), SC.result("Tailscale", True, "ok"),  # noqa: E731
               SC.result("RAID", False, "md0 degraded")]
path, rep, runs, waits = run_job({}, seq=[[SC.result("Docker + Pi-hole", True, "ok"), SC.result("Tailscale", True, "ok"),
                                           SC.result("RAID", False, "md0 degraded")],
                                          bad(), [SC.result("Docker + Pi-hole", True, "ok"),
                                                  SC.result("RAID", False, "md0 degraded")]])
check("a failure that clears on the 6-minute re-run is 'recovered during', not broken",
      rep["recovered_during"] == ["Docker + Pi-hole"] and rep["broken"] == [] and AU.RECHECK_SECS in waits,
      (rep["recovered_during"], rep["broken"], waits))
check("failing before AND after is 'already failing', not blamed on the upgrade",
      rep["already_failing"] == ["RAID"], rep["already_failing"])
broken, already = AU.compare([SC.result("Chromium", True, "ok")], [SC.result("Chromium", False, "render FAILED")])
check("passed before, fails after = broken", broken == ["Chromium: render FAILED"] and already == [], broken)

print("the 07:00 message")
for f in os.listdir(SC.SYSTEM_DIR):
    os.remove(os.path.join(SC.SYSTEM_DIR, f))
SENT = []
tell = lambda text, urgent: SENT.append((urgent, text))  # noqa: E731
good = [SC.result("Chromium", True, "ok"), SC.result("LibreOffice", True, "ok")]
SC.daily(now=datetime(2026, 12, 19, 7), checks=good, tell=tell)
check("a quiet day: one routine digest line, no urgent message", SENT == [(False, SENT[0][1])]
      and "all 2 checks pass" in SENT[0][1], SENT)
rep = {"started": "2026-12-20T03:00:01", "apt_rc": 0, "reported": None,
       "changes": [{"package": "chromium", "old": "1:156.0-1", "new": "1:157.0-1"}],
       "broken": ["Chromium: render FAILED", "LibreOffice: convert failed"], "recovered_during": [],
       "held_back": ["rpicam-apps-core"], "split": [], "restarted": ["chip-browser"], "skipped_restarts": [],
       "reboot_needed": True, "kernel_newest": "6.18.65+rpt-rpi-2712", "kernel_running": "6.18.39+rpt-rpi-2712",
       "rollback": ["sudo apt-get install --allow-downgrades chromium=1:156.0-1"]}
json.dump(rep, open(os.path.join(SC.SYSTEM_DIR, "upgrade_20261220.json"), "w"))
SENT.clear()
now_checks = [SC.result("Chromium", False, "render FAILED"), SC.result("LibreOffice", True, "ok")]
SC.daily(now=datetime(2026, 12, 20, 7), checks=now_checks, tell=tell)
msg = SENT[0][1] if SENT else ""
check("Sunday: ONE urgent message built from the 07:00 run", len(SENT) == 1 and SENT[0][0] is True, SENT)
check("…it separates still broken from working again",
      "still broken: Chromium" in msg and "working again now: LibreOffice" in msg, msg)
check("…with what changed, held back, restarts, reboot and rollback",
      "chromium 1:156.0-1 → 1:157.0-1" in msg and "Held back (1)" in msg and "chip-browser" in msg
      and "Reboot needed" in msg and "Rollback if needed" in msg, msg)
check("…and the report is marked reported",
      json.load(open(os.path.join(SC.SYSTEM_DIR, "upgrade_20261220.json"))).get("reported"))
SENT.clear()
SC.daily(now=datetime(2026, 12, 21, 7), checks=now_checks, tell=tell)
check("the next day the same failure is NOT re-sent (a routine line names it)",
      SENT and SENT[0][0] is False and "already reported" in SENT[0][1], SENT)
SENT.clear()
SC.daily(now=datetime(2026, 12, 22, 7), checks=good, tell=tell)
check("when it recovers: one line", SENT and SENT[0][0] is True and "Working again: Chromium" in SENT[0][1], SENT)
SENT.clear()
SC.daily(now=datetime(2026, 12, 23, 7), checks=[SC.result("Chromium", True, "ok"),
                                                SC.result("LibreOffice", False, "convert failed")], tell=tell)
check("a check that newly fails with no upgrade (e.g. a hand-run upgrade) is sent once",
      SENT and SENT[0][0] is True and "Newly failing: LibreOffice: convert failed" in SENT[0][1], SENT)

SENT.clear()
cam = SC.result("split set: rpicam-apps", False, "librpicam-app1 1.13.0-1 (apt has 1.15.0-1)", "system")
SC.daily(now=datetime(2026, 12, 24, 7), checks=good + [cam], tell=tell)
SENT.clear()
SC.daily(now=datetime(2026, 12, 25, 7), checks=good + [cam, SC.result(
    "split set: libreoffice", False, "libreoffice-core-nogui 4:25.2.3-2 (apt has 4:26.8.3.1)", "system")], tell=tell)
check("with the camera split already reported, a NEW LibreOffice split is sent as newly failing, camera not repeated",
      SENT and SENT[0][0] is True and "Newly failing: split set: libreoffice" in SENT[0][1]
      and "rpicam" not in SENT[0][1], SENT)
SENT.clear()
SC.daily(now=datetime(2026, 12, 26, 7), checks=good + [cam], tell=tell)
check("…and when that split is gone (no result any more), it is 'working again'",
      SENT and "Working again: split set: libreoffice" in SENT[0][1], SENT)

import shutil  # noqa: E402
shutil.rmtree(T, ignore_errors=True)
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
