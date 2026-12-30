"""Every root command Chip runs with no one at the keyboard matches a NOPASSWD rule
exactly and never prompts (3 Dec 2026). Standalone, no pytest, nothing is run:
the argument lists are compared with the rules. Exits non-zero on failure."""
import ast
import os
import pwd
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from skills import self_heal  # noqa: E402

RULES = open(os.path.join(ROOT, "data/tools/sudo/chip-unattended")).read()
USER = pwd.getpwuid(os.getuid()).pw_name
results = []


def check(ok, what):
    results.append(ok)
    print(f"  {'PASS' if ok else 'FAIL'}  {what}")


def allowed(argv):
    """argv (after 'sudo -n') matches a rule in chip-unattended word for word."""
    for line in RULES.splitlines():
        m = re.match(r"\s*" + re.escape(USER) + r" ALL=\(root\) NOPASSWD: (.+)$", line)
        if not m:
            continue
        rule = m.group(1).replace("\\=", "=").split()
        if rule[-1] == '""':                      # "" = no arguments allowed
            rule = rule[:-1]
        cmd = [os.path.join("/usr/bin", argv[0]) if "/" not in argv[0] else argv[0]] + argv[1:]
        if cmd == rule:
            return True
    return False


src = open(os.path.join(ROOT, "coordinator.py")).read()
mullvad = ast.literal_eval(re.search(r"^MULLVAD_OFF_CMD = (\[.+\])$", src, re.M).group(1))
check(mullvad[:2] == ["sudo", "-n"] and allowed(mullvad[2:]),
      "mullvad: off is sudo -n and exactly the tailscale rule")

sr = open(os.path.join(ROOT, "skills/safe_restart.py")).read()
restart = ast.literal_eval(re.search(r'subprocess\.run\((\["sudo".+?\]),', sr).group(1))
check(restart[:2] == ["sudo", "-n"] and allowed(restart[2:]),
      "safe_restart is sudo -n systemctl restart chip.service, a NOPASSWD rule")

# 15 Dec 2026: the weekly job is scripts/apt_upgrade.py; its sudo calls are pinned here.
au = open(os.path.join(ROOT, "scripts/apt_upgrade.py")).read()
wrapper = ast.literal_eval(re.search(r"^WRAPPER_CMD = (\[.+\])$", au, re.M).group(1))
check(wrapper[:2] == ["sudo", "-n"] and allowed(wrapper[2:]),
      "the weekly apt job runs the root-owned wrapper with no arguments")
restarts = ast.literal_eval(re.search(r"^RESTART_CMDS = (\{[\s\S]+?\n\})$", au, re.M).group(1))
check(set(restarts) == {"signal-cli-daemon", "pdf_watcher", "chip-browser"}
      and all(v[:2] == ["sudo", "-n"] and allowed(v[2:]) for v in restarts.values()),
      "its restarts are sudo -n and exactly their rules")
check(au.count('"sudo"') == 1 + len(restarts), "…and it has no other sudo call")
jobs = open(os.path.join(ROOT, "config/jobs.yaml")).read()
check(not re.search(r'command: "sudo', jobs) or re.findall(r'command: "(sudo[^"]*)"', jobs) == [],
      "no job in jobs.yaml calls sudo directly any more")
wrap = open(os.path.join(ROOT, "data/tools/sudo/chip-apt-upgrade")).read()
code = "\n".join(ln for ln in wrap.splitlines() if not ln.lstrip().startswith("#"))
check("apt-get upgrade -y --with-new-pkgs" in code and "dpkg --audit" in code
      and not re.search(r"full-upgrade|dist-upgrade|autoremove|\bremove\b|purge", code),
      "the wrapper adds new dependencies, audits dpkg, and never removes anything")

wd = open(os.path.join(ROOT, "signal_watchdog.py")).read()
wcmd = ast.literal_eval(re.search(r"^SIGNAL_RESTART_CMD = (\[.+\])$", wd, re.M).group(1))
check(wcmd[:2] == ["sudo", "-n"] and allowed(wcmd[2:]) and "subprocess.run(SIGNAL_RESTART_CMD" in wd,
      "the signal watchdog restarts the daemon with sudo -n and exactly its rule")
check(not re.search(r'\["systemctl",\s*"restart"', wd), "…and never with a bare systemctl (it fails as the service user)")

cmd = self_heal._unit_cmd("chip-heal-test")
env = self_heal._user_bus_env()
check(cmd[:2] == ["systemd-run", "--user"] and "sudo" not in cmd and "--uid" not in cmd,
      "the healer is a user unit: no sudo, no --uid")
check(env["XDG_RUNTIME_DIR"].startswith("/run/user/")
      and env["DBUS_SESSION_BUS_ADDRESS"].endswith("/bus"),
      "the launch names the user manager's bus (chip.service has no session env)")

if not all(results):
    sys.exit(1)
print("\nall checks passed")
