"""signal_watchdog.py: the self-test runs every time; context only decides whether a
fix runs (15 Dec 2026). Standalone, no pytest. No socket, no systemctl, no sudo:
everything the watchdog touches is stubbed and its log goes to a temp dir.
Exits non-zero on failure.

Before: an "exit rotated in the last 300 s" journal grep and a TCP check to 8.8.8.8
ran BEFORE the self-test and skipped it 133 times in 7 days, and the daemon restart
was a bare `systemctl restart` that always fails as the service user.
"""
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="watchdog_")

import signal_watchdog as wd  # noqa: E402

wd.LOG_PATH = os.path.join(T, "watchdog.log")
wd.ARCHIVE_DIR = os.path.join(T, "archive")
wd.LOCK_FILE = os.path.join(T, "watchdog.lock")
os.makedirs(wd.ARCHIVE_DIR, exist_ok=True)
wd.CHIP_NUMBER = "+15550100000"          # invented
REAL_RESTART = wd.daemon_restart         # kept before run() stubs it
time.sleep = lambda s: None

FAILS = []
CALLS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:300]}")


def spy(name, result):
    def f(*a, **k):
        CALLS.append(name)
        return result() if callable(result) else result
    return f


def run(tests, rotation=False, tailscale=True, signal_net=True, alive=True,
        restart_ok=True):
    """One watchdog run. tests: the self-test results in order."""
    CALLS.clear()
    _log_start = len(wd._log_lines)
    seq = list(tests)
    wd.self_test = spy("self_test", lambda: seq.pop(0) if seq else False)
    wd.rotation_now = spy("rotation_now", rotation)
    wd.tailscale_ok = spy("tailscale_ok", tailscale)
    wd.signal_servers_reachable = spy("signal_servers_reachable", signal_net)
    wd.socket_alive = spy("socket_alive", alive)
    wd.daemon_restart = spy("daemon_restart", restart_ok)
    wd.upgrade_signal_cli = spy("upgrade_signal_cli", False)
    wd.replace_libsignal = spy("replace_libsignal", False)
    wd.send_confirm_and_wait = spy("confirm", True)
    wd.write_report = spy("report", None)
    wd.write_failure_diagnostic = spy("diagnostic", None)
    wd.main()
    return "\n".join(wd._log_lines[_log_start:])


print("the self-test runs every time")
log = run([True], rotation=True, tailscale=False, signal_net=False)
check("a pass during a rotation is a pass: tested, logged, nothing else looked at",
      CALLS == ["self_test"] and "Self-test passed" in log, (CALLS, log))
check("…no 'false positive' exit any more", "False positive" not in log, log)
open(wd.LOG_PATH, "w").close()
run([True])
on_disk = open(wd.LOG_PATH).read().splitlines()
check("a passing run is ONE line in the log file (20 Dec 2026: 5 lines a run, ~580 KB a week)",
      len(on_disk) == 1 and "Self-test passed" in on_disk[0], on_disk)
open(wd.LOG_PATH, "w").close()
run([False], rotation=True, alive=True)
on_disk = open(wd.LOG_PATH).read()
check("…a failing run keeps every line", "starting" in on_disk and "not a signal-cli fault" in on_disk
      and "done" in on_disk, on_disk)

print("a failure with a reason that isn't signal-cli's: no fix")
log = run([False], rotation=True, alive=True)
check("failed during a rotation, daemon alive: no fix, the next run retests",
      "daemon_restart" not in CALLS and "not a signal-cli fault" in log and "rotation" in log, (CALLS, log))
log = run([False], signal_net=False, alive=True)
check("failed with Signal's servers unreachable: no fix",
      "daemon_restart" not in CALLS and "unreachable" in log, (CALLS, log))
log = run([False], signal_net=False, alive=False, restart_ok=False)
check("daemon DOWN during a network problem: a restart only, nothing invasive",
      CALLS.count("daemon_restart") == 1 and "upgrade_signal_cli" not in CALLS
      and "replace_libsignal" not in CALLS and "restart only" in log, (CALLS, log))

print("a real failure: the fixes run")
log = run([False, True], alive=True)
check("clean context: the daemon restart, then a retest, the confirm and the report",
      CALLS.count("daemon_restart") == 1 and CALLS.count("self_test") == 2 and "report" in CALLS
      and "Recovery successful via: daemon restart" in log, (CALLS, log))
log = run([False, False], alive=True)
check("socket alive but still failing: never escalates past the restart",
      "upgrade_signal_cli" not in CALLS and "not escalating" in log, (CALLS, log))

print("the restart goes through sudo -n and the exact rule")
ARGV = []
subprocess.run = lambda argv, **k: (ARGV.append(argv) or subprocess.CompletedProcess(
    argv, 1, "", "sudo: a password is required"))
wd.socket_alive = lambda: False
start = len(wd._log_lines)
ok = REAL_RESTART()
log = "\n".join(wd._log_lines[start:])
check("the test never wrote the real log", wd.LOG_PATH.startswith(T), wd.LOG_PATH)
check("argv is exactly SIGNAL_RESTART_CMD",
      ARGV == [["sudo", "-n", "systemctl", "restart", "signal-cli-daemon.service"]], ARGV)
check("a refused sudo is logged as needing the rule, and reported as not fixed",
      ok is False and "needs the exact sudo rule" in log, log)

import shutil  # noqa: E402
shutil.rmtree(T, ignore_errors=True)
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
