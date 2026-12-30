#!/usr/bin/env python3
"""
scripts/apt_upgrade.py — the weekly upgrade, guarded (job apt_upgrade, Sunday 03:00;
15 Dec 2026, plan of 6 Dec)
====================================================================================
1. baseline: every system check (skills/system_check.py) + the installed versions
2. the root wrapper: sudo -n /usr/local/sbin/chip-apt-upgrade (apt-get upgrade
   --with-new-pkgs, never a removal; then dpkg --audit)
3. restart only what still maps old libraries: signal-cli and pdf_watcher by their
   exact rules, chip-browser by its rule unless a worker is running, Chip LAST
   through safe_restart (this job runs from the dispatcher's cron line, outside
   chip.service, so restarting Chip never kills it); then wait 60 s
4. the checks again; a check failing now is run again after ~6 min before it counts
   (a Docker upgrade restarts Pi-hole and strands dns-relay until vpn_guard's 5-min
   cron fixes it; a Tailscale upgrade bounces tailscaled)
5. the report, data/logs/system/upgrade_<date>.json: what changed (old → new), a
   rollback line where the old .deb is cached, broken (passed before, fails after)
   vs already failing, held back, split sets, reboot needed, restarts done
6. exit 0 unless this script itself fails: a failed apt run goes in the report, and
   the 07:00 system_check job sends ONE message about it (never at 03:00)

    venv/bin/python3 scripts/apt_upgrade.py --dry-run   # checks + apt-get -s, no root, no report file
"""
import json
import os
import sys
import time
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from chip_config import WORKSPACE  # noqa: E402
from skills import system_check as SC  # noqa: E402

# The exact sudoers rules (data/tools/sudo/chip-unattended; tests/test_unattended_sudo.py).
WRAPPER_CMD = ["sudo", "-n", "/usr/local/sbin/chip-apt-upgrade"]
RESTART_CMDS = {
    "signal-cli-daemon": ["sudo", "-n", "systemctl", "restart", "signal-cli-daemon.service"],
    "pdf_watcher": ["sudo", "-n", "systemctl", "restart", "pdf_watcher.service"],
    "chip-browser": ["sudo", "-n", "systemctl", "restart", "chip-browser.service"],
}
CHIP_RESTART = [f"{WORKSPACE}/venv/bin/python3", f"{WORKSPACE}/skills/safe_restart.py"]
SETTLE_SECS = 60
RECHECK_SECS = 360
ARCHIVES = "/var/cache/apt/archives"


def versions(run=SC.sh):
    return {p: v[0] for p, v in SC.installed(run).items()}


def changes(before, after):
    out = []
    for p in sorted(set(before) | set(after)):
        if before.get(p) != after.get(p):
            out.append({"package": p, "old": before.get(p), "new": after.get(p)})
    return out


def rollback_lines(chs, archives=None):
    """`apt-get install pkg=old` where the old .deb is still cached (his to run)."""
    archives = archives or ARCHIVES
    out = []
    try:
        cached = set(os.listdir(archives))
    except OSError:
        cached = set()
    for c in chs:
        if not c["old"] or not c["new"]:
            continue
        stem = f"{c['package']}_{c['old'].replace(':', '%3a')}_"
        if any(f.startswith(stem) and f.endswith(".deb") for f in cached):
            out.append(f"sudo apt-get install --allow-downgrades {c['package']}={c['old']}")
    return out


def workers_running():
    try:
        from skills import ledger
        return len(ledger.running())
    except Exception:
        return 0


def restart_stale(stale, run=SC.sh, busy=workers_running):
    """Restart the units mapping old libraries. Returns (restarted, skipped notes)."""
    done, skipped = [], []
    for unit in ("signal-cli-daemon", "pdf_watcher", "chip-browser"):
        if unit not in stale:
            continue
        if unit == "chip-browser" and busy():
            skipped.append("chip-browser (a worker was running)")
            continue
        rc, out = run(RESTART_CMDS[unit], timeout=120)
        (done.append(unit) if rc == 0 else skipped.append(f"{unit} (restart refused: {out.strip()[:100]})"))
    if "chip" in stale:                      # last: it waits for Chip's own running work
        rc, out = run(CHIP_RESTART, timeout=900)
        (done.append("chip") if rc == 0 else skipped.append(f"chip (safe_restart rc {rc}: {out.strip()[-100:]})"))
    return done, skipped


def compare(before, after):
    """(broken, already failing): broken = passed before, fails after."""
    b = {r["name"]: r for r in before}
    broken = [f"{r['name']}: {r['line']}" for r in after if not r["ok"] and b.get(r["name"], {}).get("ok", True)]
    already = [r["name"] for r in after if not r["ok"] and not b.get(r["name"], {}).get("ok", True)]
    return broken, already


def upgrade(run=SC.sh, checks=SC.run_all, wait=time.sleep, now=None, info=SC.info,
            system_dir=None, busy=workers_running):
    now = now or datetime.now()
    system_dir = system_dir or SC.SYSTEM_DIR
    rep = {"started": now.isoformat(timespec="seconds"), "reported": None}
    before_checks = checks()
    before = versions(run)
    # sudo gives root the union of our umask and 0022: the dispatcher's 077 would reach apt and the
    # maintainer scripts, so the root wrapper runs under 022 (29 Dec 2026). Our own report stays 0600.
    old_mask = os.umask(0o022)
    try:
        rc, out = run(WRAPPER_CMD, timeout=3000)
    finally:
        os.umask(old_mask)
    print(out, flush=True)                  # the full apt record stays in data/logs/apt_update.log
    rep["apt_rc"] = rc
    rep["apt_tail"] = out.strip()[-1500:]
    after = versions(run)
    rep["changes"] = changes(before, after)
    rep["rollback"] = rollback_lines(rep["changes"])
    stale = info(run)["old_libraries"]
    rep["restarted"], rep["skipped_restarts"] = restart_stale(set(stale), run, busy)
    if rep["restarted"]:
        wait(SETTLE_SECS)
    after_checks = checks()
    failing = [r["name"] for r in after_checks if not r["ok"]]
    rep["recovered_during"] = []
    if failing:
        wait(RECHECK_SECS)
        again = {r["name"]: r for r in checks(failing)}
        rep["recovered_during"] = sorted(n for n in failing if again.get(n, {}).get("ok"))
        after_checks = [again.get(r["name"], r) for r in after_checks]
    rep["broken"], rep["already_failing"] = compare(before_checks, after_checks)
    inf = info(run)
    rep["held_back"] = inf["held_back"]
    rep["split"] = [f"{r['name'][len(SC.SPLIT_PREFIX):]}: {r['line']}" for r in after_checks
                    if r["name"].startswith(SC.SPLIT_PREFIX) and not r["ok"]]
    rep["reboot_needed"] = inf["reboot_needed"]
    rep["kernel_newest"], rep["kernel_running"] = inf["kernel_newest"], inf["kernel_running"]
    rep["still_old_libraries"] = sorted(inf["old_libraries"])
    rep["finished"] = datetime.now().isoformat(timespec="seconds")
    os.makedirs(system_dir, exist_ok=True)
    path = os.path.join(system_dir, f"upgrade_{now:%Y%m%d}.json")
    with open(path, "w") as f:
        json.dump(rep, f, indent=1)
    return path, rep


def dry_run(run=SC.sh):
    res = SC.run_all(run=run)
    for r in res:
        print(f"{'ok  ' if r['ok'] else 'FAIL'}  {r['name']}: {r['line']}")
    rc, out = run(["apt-get", "-s", "-o", "Debug::NoLocking=1", "upgrade", "--with-new-pkgs"], timeout=300)
    inst = [ln.split()[1] for ln in out.splitlines() if ln.startswith("Inst ")]
    # "Inst pkg [old] (new ...)" is an upgrade; "Inst pkg (new ...)" a new package
    new = [ln.split()[1] for ln in out.splitlines()
           if ln.startswith("Inst ") and not ln.split(None, 2)[2].startswith("[")]
    kept = []
    grab = False
    for ln in out.splitlines():
        if ln.startswith("The following packages have been kept back"):
            grab = True
            continue
        if grab:
            if ln.startswith("  "):
                kept += ln.split()
            else:
                grab = False
    print(f"\nSunday's upgrade would install {len(inst)} package(s), {len(new)} of them new "
          f"(--with-new-pkgs): {', '.join(inst[:20])}{' …' if len(inst) > 20 else ''}")
    print(f"still kept back: {', '.join(kept) or 'none'}")
    removes = [ln for ln in out.splitlines() if ln.startswith("Remv ")]
    print(f"removals: {len(removes)} (the wrapper never removes; upgrade --with-new-pkgs can't)")
    if rc != 0:
        print(f"apt-get -s rc {rc}: {out.strip()[-300:]}")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--dry-run" in argv:
        return dry_run()
    path, rep = upgrade()
    print(f"upgrade report: {path} — apt rc {rep['apt_rc']}, {len(rep['changes'])} changed, "
          f"broken {len(rep['broken'])}, restarted {rep['restarted'] or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
