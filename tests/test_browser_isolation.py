#!/usr/bin/env python3
"""
The browser unit's isolation (29 Dec 2026, security triage F-04).

- every Chromium Chip starts runs with Chromium's own sandbox (Playwright turns it off unless told otherwise);
- the unit is an allowlist: deploy/chip-browser.service, and the household's drop-in says the same;
- the service tests what it can reach each time it's asked, and the check fails when it should;
- system_check: quiet until the drop-in is installed, then a failure names what is in reach.
Standalone: temp folders stand in for /proc and the closed paths, nothing is started.
"""
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="browser_iso_")

from skills import browser_service as B, system_check as SC  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  [{str(detail)[:300]}]" if not cond else ""))
    if not cond:
        FAILS.append(name)


print("Chromium's own sandbox")
files = subprocess.run(["git", "-C", ROOT, "ls-files", "*.py"], capture_output=True, text=True).stdout.split()
launches, bad = 0, []
for f in files:
    if f.startswith("tests/") or not os.path.exists(os.path.join(ROOT, f)):
        continue
    src = open(os.path.join(ROOT, f), errors="replace").read()
    for m in re.finditer(r"\.(?:launch|launch_persistent_context)\((.*?)\n\s*(?:self\.|pg |page |b |ctx )", src, re.S):
        if "executable_path" not in m.group(1):
            continue
        launches += 1
        if "chromium_sandbox=True" not in m.group(1):
            bad.append(f)
    if re.search(r"args\s*=\s*\[[^\]]*--no-sandbox", src):
        bad.append(f + " (flag)")
check("every launch asks for it, none passes --no-sandbox", launches == 2 and not bad, (launches, bad))

print("the service stands alone")
r = subprocess.run([sys.executable, "-c", "import sys; sys.modules['chip_config'] = None\n"
                    "import browser_service as b; print(b.WORKSPACE)"], cwd=os.path.join(ROOT, "skills"),
                   capture_output=True, text=True, env={"PATH": os.environ["PATH"], "HOME": T})
check("it needs no household config, and finds its folder without the variable", r.stdout.strip() == ROOT,
      r.stdout + r.stderr[-300:])

print("the unit")


def directives(path):
    """{name: [words in order]} of [Service]; an empty value clears what came before, as systemd does."""
    out, sec = {}, ""
    for ln in open(path):
        ln = ln.strip()
        if ln.startswith("["):
            sec = ln
        elif sec == "[Service]" and ln and not ln.startswith("#"):
            k, v = ln.split("=", 1)
            out[k] = out.get(k, []) + v.split() if v else []
    return out


unit = directives(os.path.join(ROOT, "deploy", "chip-browser.service"))
check("the disk and /run start empty", unit["TemporaryFileSystem"] == ["/opt/chip:ro", "/run:ro"], unit["TemporaryFileSystem"])
check("only the code comes back, read-only", unit["BindReadOnlyPaths"] == ["/opt/chip/venv", "/opt/chip/skills"])
check("only its profiles and its socket's folder are writable",
      unit["BindPaths"] == unit["ReadWritePaths"] == ["/opt/chip/data/browser_profiles", "/run/chip"])
check("no home folder, a private /tmp, everything else read-only",
      (unit["ProtectHome"], unit["PrivateTmp"], unit["ProtectSystem"]) == (["tmpfs"], ["yes"], ["strict"]))
check("its own user namespace (the way around through /proc), no capabilities, no new privileges",
      unit["PrivateUsers"] == ["yes"] and unit["CapabilityBoundingSet"] == [] and unit["NoNewPrivileges"] == ["yes"])
check("nothing that breaks Chromium's sandbox or the profile-lock check",
      not {"RestrictNamespaces", "MemoryDenyWriteExecute", "PrivatePIDs"} & set(unit), sorted(unit))
drop = os.path.join(ROOT, "data", "tools", "systemd", "chip-browser.service.d", "harden.conf")
if os.path.exists(drop):
    d = directives(drop)
    disk = d["TemporaryFileSystem"][0].split(":")[0]
    check("the household's drop-in hides the whole disk Chip lives on", ROOT.startswith(disk + "/"), disk)
    want = {k: [w.replace("/opt/chip", ROOT) for w in v] for k, v in unit.items() if k in d}
    want["TemporaryFileSystem"] = [f"{disk}:ro", "/run:ro"]
    want["Environment"] = ["HOME=/tmp"]
    check("and otherwise says exactly what the template says", d == want,
          {k: (d[k], want.get(k)) for k in d if d[k] != want.get(k)})
    extra = set(unit) - set(d) - {"Type", "User", "WorkingDirectory", "ExecStart", "Restart", "RestartSec", "MemoryMax",
                                  "CPUQuota"}
    check("with nothing left out", not extra, extra)
    check("it clears the old unit's list first", re.search(r"(?m)^InaccessiblePaths=\n", open(drop).read()) is not None)

print("what it can reach, tested now")
open(os.path.join(T, "secret"), "w").write("x")
open(os.path.join(T, "shut"), "w").write("x")
os.chmod(os.path.join(T, "shut"), 0)
paths = [("a key file", os.path.join(T, "secret")), ("a shut file", os.path.join(T, "shut")), ("a missing one", os.path.join(T, "no"))]
proc = os.path.join(T, "proc")


def fake(pid, argv=(), ns=1, maps="", root=False):
    p = os.path.join(proc, str(pid))
    os.makedirs(p, exist_ok=True)
    open(os.path.join(p, "status"), "w").write("Name:\tx\nNSpid:\t" + "\t".join(["7"] * ns) + "\n")
    open(os.path.join(p, "cmdline"), "wb").write(b"\0".join(a.encode() for a in argv))
    open(os.path.join(p, "maps"), "w").write(maps)
    os.makedirs(os.path.join(p, "root"), exist_ok=True)
    os.chmod(os.path.join(p, "root"), 0o700 if root else 0)


me = os.getpid()
fake(me)
fake(20, ["chromium", "--type=renderer"], ns=2)
fake(21, ["chromium"], maps="7f r-xp 0 08:01 2 /usr/lib/chromium/libEGL.so (deleted)\n7f rw-s 0 0 3 /dev/shm/x (deleted)\n")
fake(500)
i = B.isolation(paths[1:], proc, {me, 20, 21})
check("clean: nothing in reach, pages sandboxed", i["reachable"] == [] and i["unsandboxed"] == [], i)
check("an upgraded library still in use is reported", i["old_libraries"] == ["/usr/lib/chromium/libEGL.so"], i)
i = B.isolation(paths, proc, {me, 20, 21})
check("a readable file is named", i["reachable"] == ["a key file"], i)
fake(501, root=True)
i = B.isolation(paths[1:], proc, {me, 20, 21})
check("another process's view of the disk counts as reach", i["reachable"] == ["1 other process(es) through /proc"], i)
fake(20, ["chromium", "--type=renderer"], ns=1)
fake(21, ["chromium", "--no-sandbox"])
i = B.isolation(paths[1:], proc, {me, 20, 21})
check("a browser without its sandbox is reported both ways", len(i["unsandboxed"]) == 2, i)
names = [n for n, _ in B._closed_paths()]
check("the list covers records, keys, Signal, docker and the buses", {"data/memory", ".env", "syncthing", "docker/signal",
      "Signal socket", "docker socket", "user bus", "home folder"} <= set(names), names)


class W:
    def __init__(self):
        self.b = b""

    def write(self, x):
        self.b += x

    async def drain(self):
        pass

    def close(self):
        pass


async def ask():
    rd, w = asyncio.StreamReader(), W()
    rd.feed_data(b'{"op": "isolation"}\n')
    rd.feed_eof()
    await B.BrowserService().handle(rd, w)
    return json.loads(w.b)
real, B.isolation = B.isolation, lambda: {"reachable": ["x"], "unsandboxed": [], "old_libraries": []}
check("the service answers on its socket, with no page open", asyncio.run(ask()) ==
      {"reachable": ["x"], "unsandboxed": [], "old_libraries": [], "ok": True})
B.isolation = real

print("system_check")
here = os.path.join(T, "secret")
ok = {"ok": True, "reachable": [], "unsandboxed": [], "old_libraries": []}
r = SC.check_browser_isolation(os.path.join(T, "none"), ask=lambda op: 1 / 0)
check("not installed yet: said so, not a failure", r["ok"] and "aren't installed" in r["line"], r)
check("installed and clean", SC.check_browser_isolation(here, ask=lambda op: ok)["ok"])
r = SC.check_browser_isolation(here, ask=lambda op: dict(ok, reachable=["data/memory"]))
check("something in reach fails, by name", not r["ok"] and "data/memory" in r["line"], r)
check("an unsandboxed page fails", not SC.check_browser_isolation(here, ask=lambda op: dict(ok, unsandboxed=["x"]))["ok"])
check("no answer fails", not SC.check_browser_isolation(here, ask=lambda op: {"ok": False, "error": "refused"})["ok"])
check("a dead socket is an answer, never an exception", SC.ask_browser("isolation", os.path.join(T, "nosock"))["ok"] is False)
check("it is in the daily list", "Browser isolation" in [n for n, _ in SC.ESSENTIAL])
os.makedirs(os.path.join(proc, "600"))
open(os.path.join(proc, "600", "maps"), "w").write("")
os.chmod(os.path.join(proc, "600", "maps"), 0)
real, SC.ask_browser = SC.ask_browser, lambda op: dict(ok, old_libraries=["/usr/lib/a.so"])
got = SC.deleted_libs(["chip-browser"], proc=proc, pids_of=lambda u: [600])
check("after an upgrade: maps closed to us, so the browser reports its own old libraries", got == {"chip-browser": ["/usr/lib/a.so"]}, got)
SC.ask_browser = lambda op: {"ok": False}
check("...and a browser that can't be asked counts as needing its restart",
      "chip-browser" in SC.deleted_libs(["chip-browser"], proc=proc, pids_of=lambda u: [600]))
SC.ask_browser = real

if FAILS:
    print(f"\n{len(FAILS)} FAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
