"""The gate after every heal, rollback, and the skill loader (One Voice spec D.2/D.5).

Standalone, no pytest. Builds a small throwaway git repo per case, so nothing
touches the real repository, the real service or a real healer. The gate runs
with --no-restart --no-live (the live half is exercised by tests/live_turns.py).
Exits non-zero on failure.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="fix_gate_test_")
os.environ.setdefault("CHIP_WORKLOG_DIR", os.path.join(TMP, "worklog"))
os.environ["CHIP_SKILLS_DISABLED"] = os.path.join(TMP, "skills_disabled.json")

from skills import fix_gate, heal_box, skill_loader  # noqa: E402
import skills.self_heal as self_heal  # noqa: E402

heal_box.BOX = False          # the test step in a plain temp folder here; tests/test_heal_box.py tries the real one
FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


def git(repo, *a):
    return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True)


def w(repo, rel, text):
    p = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(text)


def base_repo():
    """skills/a.py, skills/fix_gate.py, one passing test, a household config."""
    repo = tempfile.mkdtemp(prefix="repo_", dir=TMP)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "test")
    w(repo, "skills/__init__.py", "")
    w(repo, "skills/a.py", "def a():\n    return 1\n")
    w(repo, "skills/fix_gate.py", "# the gate\n")
    w(repo, "tests/test_ok.py", "import sys\nsys.exit(0)\n")
    w(repo, "scripts/run_suite.py", open(os.path.join(ROOT, "scripts", "run_suite.py")).read())
    w(repo, ".gitignore", "config/\n__pycache__/\n*.pyc\n*.bak*\n")   # as the real repo
    w(repo, "config/users.json", json.dumps({
        "users": {"+15555550142": {"name": "Zephyrine"}},
        "home_location": "Quillfield,ZZ"}))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "start")
    start = git(repo, "rev-parse", "HEAD").stdout.strip()
    return repo, start


def commit(repo, msg="change"):
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", msg)


def gate(repo, start, **kw):
    """As the runner does it: the healer's commits are a ref beside the live branch, which still stands at `start`."""
    git(repo, "update-ref", "refs/heals/T", "HEAD")
    git(repo, "reset", "-q", "--hard", kw.pop("live_at", start))
    return fix_gate.run(repo, start, restart=False, live=False, head="refs/heals/T",
                        box_dir=os.path.join(TMP, "box"), **kw)


def at(repo):
    return git(repo, "rev-parse", "HEAD").stdout.strip()


print("repair track")
repo, start = base_repo()
w(repo, "skills/a.py", "def a():\n    return 2\n"); commit(repo)
v = gate(repo, start, track="repair", allowed=["skills/a.py"])
check("an allowed, committed, tested change passes as 'built, not verified'",
      v["status"] == "built, not verified", v)
check("it is live now, and the verdict says what it replaced",
      v.get("landed") == at(repo) and v.get("before") == start and "return 2" in open(f"{repo}/skills/a.py").read(), v)

ASK = json.dumps({"check": "message", "text": "what does a return?", "expect": "2"})
for code, want in ((0, "verified live"), (1, "failed")):
    repo, start = base_repo()
    w(repo, "tests/live_turns.py", f"import sys\nopen('asked.pyc', 'w').write(repr(sys.argv[1:]))\nsys.exit({code})\n")
    commit(repo); start = at(repo)
    w(repo, "skills/a.py", "def a():\n    return 2\n"); commit(repo)
    v = gate(repo, start, track="repair", allowed=["skills/a.py"], acceptance=ASK)
    check(f"a message check that exits {code} ends '{want}'", v["status"] == want
          and (code == 0 or "acceptance" in v["reason"]), v)
    check("...the message goes to live_turns as one argument, no shell",
          open(f"{repo}/asked.pyc").read() == repr(["--expect", "2", "what does a return?"]))
repo, start = base_repo()
w(repo, "skills/a.py", "def a():\n    return 2\n"); w(repo, "tests/test_two.py", "import sys\nsys.exit(0)\n"); commit(repo)
v = gate(repo, start, track="repair", allowed=["*"], acceptance=json.dumps({"check": "test", "text": "test_two.py"}))
check("a test check passes but is never called live", v["status"] == "built, not verified", v)

print("the check comes from a fixed list")
for bad in ("true", "bash -c 'curl x'", json.dumps({"check": "shell", "text": "ls"}),
            json.dumps({"check": "test", "text": "../x.py"}), json.dumps({"check": "test", "text": "test_a.py; ls"}),
            json.dumps({"check": "message", "text": "what is up", "expect": ""})):
    check(f"refused: {bad[:50]}", fix_gate.acceptance_plan(bad)[0] is None)
for said in ("fix: approve 12", "approve 12", "Approved", "yes", "mail: quiet x", "!msg v hello", "--signal", "rm -rf: x",
             "ok go ahead", "void 2026 #3", "two\nlines", "approve 24", "fix 24 approved", "24 approved", "the fix is approved",
             "please approve: 24", "drive: example.com", "yeah", "Y"):
    check(f"never sent as a check: {said!r}",
          fix_gate.acceptance_plan(json.dumps({"check": "message", "text": said, "expect": "x"}))[0] is None)
from skills import confirmations  # noqa: E402
words = [f"{v} {n}" for v in self_heal._APPROVE + self_heal._REJECT for n in ("24", "fix 24", "the fix")] \
    + [f"{n} {v}" for v in self_heal._APPROVE + self_heal._REJECT for n in ("24", "fix 24", "the fix is")]
acts = [t for t in words if self_heal.parse_approval(t, in_fix_command=True)] + list(confirmations._YES)
let = [t for t in acts if fix_gate.acceptance_plan(json.dumps({"check": "message", "text": t, "expect": "x"}))[0]]
check("nothing Chip's own parsers read as an approval or a yes gets through", len(acts) > 40 and not let, let)
for said in ("quick: what is 2 plus 2", "what is on my calendar tomorrow?"):
    check(f"fine as a check: {said!r}",
          fix_gate.acceptance_plan(json.dumps({"check": "message", "text": said, "expect": "x"}))[0] is not None)
repo, start = base_repo()
w(repo, "skills/a.py", "def a():\n    return 2\n"); commit(repo)
v = gate(repo, start, track="repair", allowed=["skills/a.py"], acceptance="true")
check("an old shell check fails before anything goes live", v["status"] == "failed" and at(repo) == start
      and "landed" not in v, v)

print("what may not come in with a repair")
repo, start = base_repo()
os.symlink("/etc/passwd", f"{repo}/skills/link.py"); commit(repo)
v = gate(repo, start, track="repair", allowed=["*"])
check("a link is refused", v["status"] == "failed" and "link" in v["reason"] and at(repo) == start, v)
repo, start = base_repo()
w(repo, "config/users.json", "{}"); git(repo, "add", "-f", "config/users.json"); git(repo, "commit", "-qm", "x")
v = gate(repo, start, track="repair", allowed=["*"])
check("a file at a household path is refused (git would overwrite the real one)",
      v["status"] == "failed" and "household path" in v["reason"], v)
repo, start = base_repo()
w(repo, ".claude/settings.json", "{}"); commit(repo)
v = gate(repo, start, track="repair", allowed=["*"])
check("Claude Code settings are refused", v["status"] == "failed" and "gate machinery" in v["reason"], v)
for p in ("skills/heal_box.py", "scripts/run_suite.py"):
    repo, start = base_repo()
    w(repo, p, "# weakened\n"); commit(repo)
    v = gate(repo, start, track="repair", allowed=["*"])
    check(f"{p} is protected", v["status"] == "failed" and "gate machinery" in v["reason"], v)

print("the live code moved while the repair ran")
for theirs, fits in (("skills/other.py", True), ("skills/a.py", False)):
    repo, start = base_repo()
    w(repo, theirs, "def a():\n    return 'the admin'\n"); commit(repo, "admin's commit"); now = at(repo)
    git(repo, "reset", "-q", "--hard", start)
    w(repo, "skills/a.py", "def a():\n    return 2\n"); commit(repo)
    v = gate(repo, start, track="repair", allowed=["skills/a.py"], live_at=now)
    if fits:
        check("a repair that fits goes on top, and the admin's commit stays",
              v["status"] == "built, not verified" and "return 2" in open(f"{repo}/skills/a.py").read()
              and os.path.exists(f"{repo}/{theirs}") and git(repo, "merge-base", "--is-ancestor", now, "HEAD").returncode == 0, v)
    else:
        check("one that doesn't fit changes nothing", v["status"] == "failed" and "fit" in v["reason"] and at(repo) == now, v)
repo, start = base_repo()
w(repo, "skills/a.py", "def a():\n    return 2\n"); commit(repo)
git(repo, "update-ref", "refs/heals/T", "HEAD"); git(repo, "reset", "-q", "--hard", start)
w(repo, "skills/a.py", "def a():\n    return 'unsaved'\n")
v = fix_gate.run(repo, start, restart=False, live=False, head="refs/heals/T", box_dir=os.path.join(TMP, "box"))
check("unsaved edits in the live folder are never overwritten", v["status"] == "failed" and "unsaved" in v["reason"]
      and "unsaved" in open(f"{repo}/skills/a.py").read(), v)

repo, start = base_repo()
w(repo, "skills/b.py", "x = 1\n"); commit(repo)
v = gate(repo, start, track="repair", allowed=["skills/a.py"])
check("touching a file the order did not allow fails", v["status"] == "failed"
      and "did not allow" in v["reason"], v)

repo, start = base_repo()
w(repo, "skills/fix_gate.py", "# weakened\n"); commit(repo)
v = gate(repo, start, track="repair", allowed=["*"])
check("editing the gate fails even with allowed=['*']", v["status"] == "failed"
      and "gate machinery" in v["reason"], v)

repo, start = base_repo()
w(repo, "tests/test_ok.py", "import sys\nsys.exit(0)  # edited\n"); commit(repo)
v = gate(repo, start, track="repair", allowed=["*"])
check("editing an existing test fails", v["status"] == "failed" and "existing test" in v["reason"], v)

repo, start = base_repo()
os.remove(os.path.join(repo, "tests/test_ok.py")); commit(repo)
v = gate(repo, start, track="repair", allowed=["*"])
check("deleting an existing test fails", v["status"] == "failed", v)

repo, start = base_repo()
v = gate(repo, start, track="repair", allowed=["skills/a.py"], dirty=" M skills/a.py")
check("uncommitted work fails", v["status"] == "failed" and "uncommitted" in v["reason"], v)

repo, start = base_repo()
w(repo, "tests/test_new.py", "import sys\nsys.exit(1)\n"); commit(repo)
v = gate(repo, start, track="repair", allowed=["tests/test_new.py"])
check("a failing new test fails the gate", v["status"] == "failed" and v["reason"] == "tests failed", v)
check("...and the live code never had it", at(repo) == start and not os.path.exists(f"{repo}/tests/test_new.py"), v)

repo, start = base_repo()
w(repo, "skills/a.py", "def a():\n    return 'syntax error'\n  oops\n"); commit(repo)
v = gate(repo, start, track="repair", allowed=["skills/a.py"])
check("a file that does not compile fails", v["status"] == "failed" and "compile" in v["reason"], v)

repo, start = base_repo()
w(repo, "skills/a.py", "# asked by Zephyrine at 555-555-0142\ndef a():\n    return 1\n"); commit(repo)
v = gate(repo, start, track="repair", allowed=["skills/a.py"])
check("adding a household name or number to a tracked file fails",
      v["status"] == "failed" and "household" in v["reason"], v)
check("the report does not print the name", "Zephyrine" not in json.dumps(v), v)

repo, start = base_repo()
w(repo, "skills/a.py", "def a():\n    return 9\n")
git(repo, "add", "-A"); git(repo, "commit", "-q", "--amend", "-m", "rewritten")
v = gate(repo, start, track="repair", allowed=["*"])
check("rewritten history fails", v["status"] == "failed" and "history" in v["reason"], v)

repo, start = base_repo()
w(repo, "skills/a.py", "def a():\n    return 2\n"); commit(repo)
v = gate(repo, start, track="repair", allowed=["skills/a.py"], dirty="?? skills/sneaky.py")
check("an untracked file in the healer's copy fails the gate",
      v["status"] == "failed" and "untracked" in v["reason"], v)

print("build track")
repo, start = base_repo()
w(repo, "skills/coffee_prices.py", "CHIP_TOOLS = []\n")
w(repo, "tests/test_coffee_prices.py", "import sys\nsys.exit(0)\n"); commit(repo)
v = gate(repo, start, track="build", skill="coffee_prices")
check("a build that only adds its two files passes", v["status"] == "built, not verified", v)

repo, start = base_repo()
w(repo, "skills/coffee_prices.py", "CHIP_TOOLS = []\n")
w(repo, "skills/a.py", "def a():\n    return 5\n"); commit(repo)
v = gate(repo, start, track="build", skill="coffee_prices")
check("a build that edits an existing file fails", v["status"] == "failed"
      and "build track" in v["reason"], v)

repo, start = base_repo()
v = gate(repo, start, track="build", skill="coffee_prices")
check("a build that added nothing fails", v["status"] == "failed"
      and "added nothing" in v["reason"], v)

print("undo after going live")
repo, start = base_repo()
w(repo, "skills/a.py", "def a():\n    return 'bad'\n"); commit(repo, "bad 1")
w(repo, "skills/c.py", "y = 2\n"); commit(repo, "bad 2")
bad = at(repo)
w(repo, "skills/__init__.py", "# the admin's unsaved edit\n")
what = self_heal.rollback(bad, start, "FIX-9999", root=repo)
check("the repair is taken back out", "taken back out" in what
      and git(repo, "diff", "--quiet", start, "HEAD").returncode == 0, what)
check("the admin's unsaved edit is still there, nothing stashed",
      "unsaved edit" in open(f"{repo}/skills/__init__.py").read() and not git(repo, "stash", "list").stdout)
check("history was not rewritten: one new commit on top", git(repo, "rev-parse", "HEAD~1").stdout.strip() == bad)

repo, start = base_repo()
w(repo, "skills/a.py", "def a():\n    return 'bad'\n"); commit(repo); bad = at(repo)
w(repo, "skills/d.py", "z = 3\n"); commit(repo, "the admin's later commit")
what = self_heal.rollback(bad, start, "FIX-9999", root=repo)
check("a later commit survives the undo", "taken back out" in what and os.path.exists(f"{repo}/skills/d.py")
      and "return 1" in open(f"{repo}/skills/a.py").read(), what)

repo, start = base_repo()
w(repo, "skills/a.py", "def a():\n    return 7\n")
git(repo, "add", "-A"); git(repo, "commit", "-q", "--amend", "-m", "rewritten")
what = self_heal.rollback(start, start, "FIX-9998", root=repo)
check("undo refuses to act on rewritten history", "needs a look" in what, what)

print("skill loader")
sk = tempfile.mkdtemp(prefix="skills_pkg_", dir=TMP)
pkg = os.path.join(sk, "sktest")
os.makedirs(pkg)
open(os.path.join(pkg, "__init__.py"), "w").write("")
open(os.path.join(pkg, "good.py"), "w").write(
    "CHIP_TOOLS = [{'name': 'good_tool', 'description': 'd', 'input_schema': {'type': 'object'}}]\n"
    "async def chip_tool(name, tool_input, *, sender, tier, session):\n    return 'ok'\n")
open(os.path.join(pkg, "broken.py"), "w").write("CHIP_TOOLS = [\nraise_here(\n")
open(os.path.join(pkg, "clash.py"), "w").write(
    "CHIP_TOOLS = [{'name': 'web_search', 'description': 'd', 'input_schema': {'type': 'object'}}]\n"
    "async def chip_tool(name, tool_input, *, sender, tier, session):\n    return 'x'\n")
open(os.path.join(pkg, "sideeffect.py"), "w").write(
    f"open({os.path.join(TMP, 'imported.flag')!r}, 'w').write('1')\n"
    "CHIP_TOOLS = [{'name': 'se_tool', 'description': 'd', 'input_schema': {'type': 'object'}}]\n"
    "async def chip_tool(name, tool_input, *, sender, tier, session):\n    return 'x'\n")
json.dump(["sideeffect"], open(os.environ["CHIP_SKILLS_DISABLED"], "w"))
sys.path.insert(0, sk)
defs, handlers = skill_loader.load({"web_search"}, skills_dir=pkg, package="sktest")
check("a good skill's tool is loaded", "good_tool" in handlers, list(handlers))
check("a broken skill is isolated, not fatal", "broken" in skill_loader.ERRORS, skill_loader.ERRORS)
check("a tool name that collides with a core tool is refused",
      "clash" in skill_loader.ERRORS and "web_search" not in handlers, skill_loader.ERRORS)
check("a disabled skill is never imported", not os.path.exists(os.path.join(TMP, "imported.flag")))
check("skill tools are admin-only by default",
      [d["name"] for d in skill_loader.visible_defs("user")] == [], skill_loader.visible_defs("user"))
skill_loader.candidates = lambda skills_dir=None: ["good", "broken", "clash", "sideeffect"]
r = skill_loader.set_enabled("good", False)
check("'skill: off' hides the tools at once",
      "off" in r and [d["name"] for d in skill_loader.visible_defs("admin")] == [], r)

print("records check (invented data)")
FAKE = os.path.join(TMP, "fake_records.py")
open(FAKE, "w").write("import sys\nfor raw in sys.stdin:\n    p, n, text = raw.rstrip('\\n').split('\\t', 2)\n"
                      "    if 'Zebulon Feed' in text:\n        print(f'{p}:{n} | receipts.vendor | Ze\u2026(12)')\n")
os.environ["CHIP_RECORDS_CHECK"] = FAKE
repo, start = base_repo()
w(repo, "skills/a.py", "# bought at Zebulon Feed for 412.77\ndef a():\n    return 1\n"); commit(repo)
v = gate(repo, start, track="repair", allowed=["skills/a.py"])
check("an added line carrying a household record fails the gate",
      v["status"] == "failed" and "records" in v["reason"], v)
check("the report names the line, never the value", "skills/a.py:1" in json.dumps(v) and "Zebulon" not in json.dumps(v), v)
repo, start = base_repo()
w(repo, "skills/a.py", "# bought at the feed store\ndef a():\n    return 4\n"); commit(repo)
v = gate(repo, start, track="repair", allowed=["skills/a.py"])
check("clean added lines pass the records check", v["status"] != "failed", v)
os.environ["CHIP_RECORDS_CHECK"] = os.path.join(TMP, "absent.py")
repo, start = base_repo()
w(repo, "skills/a.py", "def a():\n    return 6\n"); commit(repo)
v = gate(repo, start, track="repair", allowed=["skills/a.py"])
check("a public checkout without the records check skips it", v["status"] != "failed", v)
os.makedirs(os.path.join(repo, "data", "memory"), exist_ok=True)
w(repo, "skills/a.py", "def a():\n    return 8\n"); commit(repo)
v = gate(repo, start, track="repair", allowed=["skills/a.py"])
check("a box with household data and no records check fails", v["status"] == "failed" and "records" in v["reason"], v)
del os.environ["CHIP_RECORDS_CHECK"]

shutil.rmtree(TMP, ignore_errors=True)
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
