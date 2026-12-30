"""Claude Code's own access to household records (29 Dec 2026).

On the household's box: every data/ folder and every config/ file git doesn't track is closed to interactive
sessions (sandbox denyRead + an ask rule) or on the short open list, so a new store can't slip through. The commit
hook refuses to pass when it can't read the record stores. In a public checkout there is nothing to check: skipped.
Prints names of files and folders only.
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILS = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    if not ok:
        FAILS.append(f"{name}: {detail}")


P = os.path.join(ROOT, ".claude", "settings.local.json")
S = json.load(open(P)) if os.path.exists(P) else {}
if "sandbox" not in S:
    print("no sandbox rules in this checkout: skipped")
    sys.exit(0)

box = S["sandbox"]
fs = box["filesystem"]
ask = set(S["permissions"].get("ask", []))
OPEN = {"inbox", "tools", "logs"}
print("the sandbox")
check("on, and a session won't start without it", box["enabled"] is True and box["failIfUnavailable"] is True)
check("no unsandboxed retry", box["allowUnsandboxedCommands"] is False)
check("sandboxed commands are still reviewed", box["autoAllowBashIfSandboxed"] is False)
check("data/ is closed whole", f"{ROOT}/data" in fs["denyRead"])
check("only the open folders reopen", {os.path.relpath(p, f"{ROOT}/data") for p in fs["allowRead"]} == OPEN, fs["allowRead"])
check("no test, python or shell pattern leaves the sandbox",
      not [c for c in box["excludedCommands"] if "tests/" in c or c.split()[0] in ("bash", "sh", "python3", "sqlite3")
           or c.startswith("venv/bin/python3 *")], box["excludedCommands"])
check("the records wrapper asks", "Bash(data/tools/with_records.sh *)" in ask)

print("nothing new is left open")
# inside the sandbox data/ shows only the open folders, so this part finds new folders when run outside it
seen = {e.name for e in os.scandir(os.path.join(ROOT, "data")) if e.is_dir()} - OPEN
miss = [d for d in sorted(seen) if f"Read(/{ROOT}/data/{d}/**)" not in ask]
check("every data/ folder has an ask rule or is on the open list", not miss, miss)
unt = subprocess.run(["git", "-C", ROOT, "ls-files", "-o", "config"], capture_output=True, text=True).stdout.split("\n")
conf = [f for f in unt if f and ".bak" not in f and "__pycache__" not in f and "/identities/" not in f]
miss = [f for f in conf if f"{ROOT}/{f}" not in fs["denyRead"] or f"Read(/{ROOT}/{f})" not in ask]
check("every config file git doesn't track is closed", not miss, miss)

print("the commit hook")
hook = os.path.join(ROOT, ".git", "hooks", "pre-commit")
src = open(hook).read()
check("it checks the stores before it scans", "--check" in src and src.index("--check") < src.index("OUT=$(scans)"))
r = subprocess.run([sys.executable, os.path.join(ROOT, "data", "tools", "records_overlap.py"), "--stdin"],
                   input="a\t1\tx\n", text=True, capture_output=True,
                   env={**os.environ, "CHIP_WORKSPACE_LIVE": "/nonexistent"})
check("hidden stores mean 'not checked', never clean", r.returncode == 2 and "NOT CHECKED" in r.stderr,
      (r.returncode, r.stderr[-200:]))

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS) + "\n(add new stores with data/tools/claude/make_rules.py)")
    sys.exit(1)
print("\nall checks passed")
