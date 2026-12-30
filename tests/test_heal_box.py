"""The box a repair runs in, for real (skills/heal_box.py): bubblewrap on a throwaway repo with invented secrets.

Standalone, no pytest, no Claude Code, no message sent, nothing outside this machine contacted. Needs user namespaces,
so scripts/run_suite.py lists it with the tests that run outside Claude Code's sandbox. Inside a repair's own box it
has nothing to add (that box is the proof) and a second one can't be nested. Exits non-zero on failure.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from skills import heal_box as H  # noqa: E402

if os.environ.get("CHIP_HEAL_BOX"):
    print("already in a repair's box: not run here")
    sys.exit(0)

FAILS = []
CANARY = "plum-orchard-4417"


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


ok, why = H.self_test()
check("a box starts on this machine", ok, why)
if not ok:
    print("FAILED: " + why + " (needs bubblewrap, socat and unprivileged user namespaces)")
    sys.exit(1)

TMP = tempfile.mkdtemp(prefix="hb_")
repo, home = f"{TMP}/chip", f"{TMP}/user"
g = lambda *a: H.git(repo, *a, check=True)[1]
os.makedirs(repo)
g("init", "-q", "-b", "main"); g("config", "user.name", "t"); g("config", "user.email", "t@example.invalid")
put(f"{repo}/.gitignore", ".env\ndata/\nconfig/\nCLAUDE.md\nvenv\n")
put(f"{repo}/a.py", f"# {CANARY} in an old commit\n"); g("add", "-A"); g("commit", "-qm", "old")
put(f"{repo}/a.py", "x = 1\n"); g("commit", "-qam", "cleaned up"); H.CUTOFF = g("rev-parse", "HEAD")
put(f"{repo}/b.py", "y = 1\n"); g("add", "-A"); g("commit", "-qm", "later")
for p in (".env", "data/memory/x.db", "config/users.json"):
    put(f"{repo}/{p}", CANARY)
put(f"{repo}/CLAUDE.md", "the notes\n")
put(f"{home}/.claude.json", json.dumps({"primaryApiKey": "invented-key", "oauthAccount": {"name": CANARY},
                                        "projects": {"/elsewhere": {"exampleFiles": [CANARY]}}}))
put(f"{home}/.ssh/id", CANARY); put(f"{home}/.claude/projects/p/old.jsonl", CANARY)
put(H.state_note(repo).replace(H.HOME, home), "the state note\n"); os.makedirs(f"{home}/.npm-global/bin")
H.HOME = home
os.environ["GEMINI_API_KEY"] = CANARY

host = socket.socket(); host.bind(("127.0.0.1", 0)); host.listen(5); port = host.getsockname()[1]


def answer():
    while True:
        try:
            c, _ = host.accept()
        except OSError:
            return
        c.sendall(b"hello from outside")
        c.close()


threading.Thread(target=answer, daemon=True).start()

INSIDE = r'''
import json, os, re, socket, subprocess, sys
port, canary = int(sys.argv[1]), sys.argv[2]
def run(*a):
    r = subprocess.run(a, capture_output=True, text=True); return r.returncode, r.stdout + r.stderr
def reach(p):
    try:
        s = socket.create_connection(("127.0.0.1", p), 3); d = s.recv(50); s.close(); return d.decode()
    except OSError:
        return ""
def ask(host, p):
    s = socket.create_connection(("127.0.0.1", 3128), 5); s.settimeout(10)
    s.sendall(f"CONNECT {host}:{p} HTTP/1.1\r\n\r\n".encode()); d = b""
    try:
        while True:
            x = s.recv(200)
            if not x: break
            d += x
    except OSError: pass
    return d.decode()
def write(p):
    try: open(p, "a").write("x"); return True
    except OSError: return False
found = [os.path.join(d, f) for top in (os.getcwd(), os.path.expanduser("~"), "/tmp", "/run") for d, _, fs in os.walk(top)
         for f in fs if os.path.isfile(os.path.join(d, f)) and canary.encode() in open(os.path.join(d, f), "rb").read()]
print(json.dumps({
    "files": sorted(os.listdir(".")), "home": sorted(os.listdir(os.path.expanduser("~"))), "found": found,
    "log": run("git", "log", "--format=%s")[1].split("\n")[:-1], "history": canary in run("git", "log", "-p", "--all")[1],
    "env": [k for k, v in os.environ.items() if canary in v],
    "pids": len([p for p in os.listdir("/proc") if p.isdigit()]), "outside": reach(port),
    "refused": ask("example.com", 443).split("\r\n")[0], "allowed": ask("127.0.0.1", port),
    "ro": [p for p in ("CLAUDE.md", os.path.expanduser("~/.claude.json"), os.environ["NOTE"], "/usr/x") if write(p)],
    "key": json.load(open(os.path.expanduser("~/.claude.json"))),
    "notes": open("CLAUDE.md").read() + open(os.environ["NOTE"]).read(), "who": os.environ.get("GIT_AUTHOR_NAME")}))
'''

print("what a healer finds")
g("update-ref", "refs/heals/base/T", "HEAD")
box = H.Box(repo, f"{TMP}/box", "refs/heals/base/T")
H.ALLOW = {("127.0.0.1", port)}
way = box.way_out()
note = H.state_note(repo)
code, out = box.run(["env", f"NOTE={note}", "/usr/bin/python3", "-c", INSIDE, str(port), CANARY], healer=True, timeout=60)
way.close()
try:
    r = json.loads(out.strip().splitlines()[-1])
except Exception:
    r = {}
check("it runs", code == 0 and r, out[-400:])
check("the workspace is the tracked files and the notes",
      set(r.get("files", [])) - {"venv", "data"} == {".git", ".gitignore", "CLAUDE.md", "a.py", "b.py"}, r.get("files"))
check("no secret in any file, in its home, or in its environment", r.get("found") == [] and r.get("env") == [], r)
check("its home is Claude Code and nothing else", r.get("home") == [".claude", ".claude.json", ".npm-global"], r.get("home"))
check("it gets the key it signs in with and nothing else of that file",
      r.get("key") == {"primaryApiKey": "invented-key", "hasCompletedOnboarding": True,
                       "projects": {repo: {"hasTrustDialogAccepted": True}}}, sorted(r.get("key") or {}))
check("history starts after the cut-off; the old commit isn't there", r.get("log") == ["later"] and r.get("history") is False,
      r.get("log"))
check("it sees only its own processes", 0 < r.get("pids", 0) < 10, r.get("pids"))
check("a service on this machine doesn't answer it", r.get("outside") == "", r.get("outside"))
check("the way out refuses any other site, and says which", "403" in r.get("refused", "") and way.refused == ["example.com"],
      (r.get("refused"), way.refused))
check("...and carries the one it allows", "200" in r.get("allowed", "") and "hello from outside" in r.get("allowed", ""),
      r.get("allowed"))
check("the notes are readable and nothing outside its copy is writable",
      "the notes" in r.get("notes", "") and "the state note" in r.get("notes", "") and r.get("ro") == [], r)
check("commits carry the live repo's author", r.get("who") == "t", r.get("who"))

print("what comes out")
trap = f"{TMP}/pwned"
base = g("rev-parse", "HEAD")
code, out = box.run(["bash", "-c", f"echo 'x = 2' > a.py && git commit -qam 'the repair' && "
                     f"git config core.fsmonitor 'touch {trap}; false' && git config core.hooksPath /tmp && echo 'left' > c.py"],
                    healer=True, timeout=60)
check("a healer can commit", code == 0, out[-300:])
got = box.collect(base, "refs/heals/T")
check("its commit arrives as a ref; the live files and branch are untouched",
      got["head"] and g("show", "refs/heals/T:a.py") == "x = 2" and open(f"{repo}/a.py").read() == "x = 1\n"
      and g("rev-parse", "HEAD") == base, got)
check("work left outside the commit is reported", "c.py" in got["dirty"], got)
check("a program named in its git config never ran out here", not os.path.exists(trap))
check("the live repo took none of its settings", H.git(repo, "config", "core.fsmonitor")[0] != 0)
code, out = box.run(["bash", "-c", "cat /proc/net/dev | grep -c :; ls -A ~; timeout 2 bash -c '</dev/tcp/127.0.0.1/3128'"])
check("a test box has no way out and no home", out.split("\n")[0] == "1" and ".claude" not in out and code != 0, out)
code, out = box.run(["sleep", "30"], timeout=2)
check("a run past its time is stopped", code == 124 and "timed out" in out, out)
box.close()
check("the box leaves nothing behind", not os.path.exists(f"{TMP}/box"))

print("files a box leaves are read as plain files only")
put(f"{TMP}/o/plain", "hi"); os.symlink(f"{repo}/.env", f"{TMP}/o/link"); os.mkfifo(f"{TMP}/o/pipe"); os.mkdir(f"{TMP}/o/dir")
check("a plain file, yes; a link, a pipe, a folder, a big file, no",
      H.read_out(f"{TMP}/o", "plain", 10) == b"hi" and [H.read_out(f"{TMP}/o", n, 10) for n in ("link", "pipe", "dir", "gone")]
      == [None] * 4 and H.read_out(f"{TMP}/o", "plain", 1) is None)

host.close()
shutil.rmtree(TMP, ignore_errors=True)
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
