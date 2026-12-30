#!/usr/bin/env python3
"""Run the test suite on the example configs and temp stores, never the household's own.

  venv/bin/python3 scripts/run_suite.py [name ...]      all of tests/test_*.py, or those whose name contains a word
  venv/bin/python3 scripts/run_suite.py --host          only the tests in NEEDS_HOST

Works inside Claude Code's sandbox, where data/ and the household config are hidden. The sandbox also blocks local
sockets and new namespaces, which LibreOffice, Chromium, two stand-in servers and the repair box need: there the
NEEDS_HOST tests are listed as NOT RUN and the exit code is 3, never 0. Run those with the admin's OK:
  data/tools/with_records.sh venv/bin/python3 scripts/run_suite.py --host
Each test is its own process; one block per failure and a count at the end. Exits 1 on any failure.
"""
import concurrent.futures as cf
import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TIMEOUT = 900
NEEDS_HOST = {f"test_{n}.py" for n in (
    "office_docs", "pdf_batch_caption", "resumes", "books", "books_assets", "books_phase_b", "books_year",   # LibreOffice
    "project_model",                                                                                         # Chromium
    "receive_masking", "signal_file_send",                                                                   # a socket
    "heal_box")}                                                                                             # bubblewrap
WORKERS = os.cpu_count() or 2
TIMES = os.path.join(tempfile.gettempdir(), "chip_suite_times.json")   # last run's seconds: slowest start first


def _times():
    try:
        with open(TIMES) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def suite_env(tmp):
    """Example configs, and a temp path for every store a test might otherwise open."""
    env = dict(os.environ)
    c = lambda n: os.path.join(ROOT, "config", n)
    t = lambda n: os.path.join(tmp, n)
    env.update({
        "CHIP_WORKSPACE": ROOT,             # the example users file names a placeholder workspace
        "CHIP_USERS_FILE": c("users.example.json"), "CHIP_BOOKS_CONFIG": c("books.example.yaml"),
        "CHIP_BOOKS_IMPORT_MAP": c("books_import_map.example.py"), "CHIP_ENV_FILE": t("env"), "TMPDIR": tmp,
        "CHIP_EXAMPLE_CONFIG": "1", "ANTHROPIC_API_KEY": "x", "GEMINI_API_KEY": "x",      # nothing here calls a model
        "CHIP_TRACE_LOG": t("trace.log"), "CHIP_CALL_LOG": t("calls.log"),
    })
    for var, name in (("CONTEXT", "context"), ("VAULT", "vault"), ("MEDIA", "media"), ("RECEIPTS", "receipts"),
                      ("LISTS", "lists"), ("HERD", "herd"), ("FORMS", "forms"), ("JOB_SEARCH", "job_search"),
                      ("RESUMES", "resumes"), ("TRAINING", "training"), ("GOOGLE", "google"), ("WEB", "web"),
                      ("WORK", "work"), ("RECIPES", "recipes"), ("GROUNDED", "grounded")):
        env[f"CHIP_{var}_DB"] = t(name + ".db")
    for var in ("JOB_SEARCH", "RECEIPTS", "LISTS", "RESUMES", "TRAINING"):      # not there = the code's defaults
        env[f"CHIP_{var}_CONFIG"] = t(f"none_{var.lower()}.yaml")
    for var in ("WORKLOG_DIR", "WEBLOG_DIR", "BUFFER_DIR", "OUTBOX_DIR", "SYSTEM_DIR", "INBOX_DIR", "MEMORY_PAGES_DIR"):
        env[f"CHIP_{var}"] = t(var.lower())
    open(env["CHIP_ENV_FILE"], "a").close()
    return env


def sockets_blocked():
    try:
        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).close()
        return False
    except OSError:
        return True


def one(path):
    tmp, t0 = tempfile.mkdtemp(prefix="suite_"), time.time()
    try:
        r = subprocess.run(["nice", "-n", "10", sys.executable, path], cwd=ROOT, env=suite_env(tmp), text=True, capture_output=True,
                           timeout=TIMEOUT)
        return path, r.returncode, (r.stdout + r.stderr).strip().splitlines()[-6:], time.time() - t0
    except subprocess.TimeoutExpired:
        return path, 124, ["timed out"], TIMEOUT
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv):
    tests = sorted(glob.glob(os.path.join(ROOT, "tests", "test_*.py")))
    skipped = []
    if "--host" in argv:
        tests = [p for p in tests if os.path.basename(p) in NEEDS_HOST]
        argv = [a for a in argv if a != "--host"]
    if argv:
        tests = [p for p in tests if any(w in os.path.basename(p) for w in argv)]
    if sockets_blocked():
        skipped = [os.path.basename(p) for p in tests if os.path.basename(p) in NEEDS_HOST]
        tests = [p for p in tests if os.path.basename(p) not in NEEDS_HOST]
    times = _times()
    tests.sort(key=lambda p: -times.get(os.path.basename(p), 1e9))
    bad, t0 = 0, time.time()
    with cf.ThreadPoolExecutor(WORKERS) as ex:
        for fut in cf.as_completed([ex.submit(one, p) for p in tests]):
            path, code, tail, secs = fut.result()
            times[os.path.basename(path)] = round(secs, 1)
            if code:
                bad += 1
                print(f"FAIL {os.path.basename(path)} (exit {code})\n   " + "\n   ".join(l[:200] for l in tail))
    try:
        with open(TIMES, "w") as f:
            json.dump(times, f)
    except OSError:
        pass
    slow = sorted(((times[os.path.basename(p)], os.path.basename(p)) for p in tests), reverse=True)[:4]
    print(f"{len(tests) - bad}/{len(tests)} passed in {time.time() - t0:.0f} s; slowest: "
          + ", ".join(f"{n} {s:.0f} s" for s, n in slow))
    if skipped:
        print(f"NOT RUN: {len(skipped)} need what the sandbox blocks ({', '.join(skipped)}). With the admin's OK:\n"
              "  data/tools/with_records.sh venv/bin/python3 scripts/run_suite.py --host")
    return 1 if bad or not (tests or skipped) else 3 if skipped else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
