"""
skills/fix_gate.py — code, inference, code: the check after every heal
=======================================================================
Added 20 Nov 2026 (One Voice spec, D.5). Code on both sides of the model:
code sets the limits before a healer runs, the healer works inside them, and
this script — not the healer's own summary — decides the status after.

The runner (skills/self_heal.py) executes THIS FILE AS IT WAS AT THE STARTING
COMMIT (git show <start>:skills/fix_gate.py), so a healer cannot weaken the
check it is judged by. The files that make up the check are protected: a
change to any of them fails the gate unless the order named that exact file.

Since 30 Dec 2026 the healer works on a copy in a box (skills/heal_box.py) and
its commit arrives here as a ref. Steps 1-8 read git objects or run in a second
box, so a repair that fails there never touched the live folder.

Checks, in order (any failure → "failed"):
  1. history     the starting commit is an ancestor of the healer's commit
  2. committed   the healer left nothing outside its commit
  3. scope       repair: only the files the order allowed; build: only NEW
                 files skills/<name>.py and tests/test_<name>.py; either way no
                 links, and no new file at a path the live repo ignores
  4. protected   the gate machinery and every pre-existing test unchanged
  5. compile     every changed .py parses
  6. names       no new household names, numbers or places in tracked files, and
                 no added line carrying a household record (records check: a
                 gitignored script that reads the household's own stores)
  7. fits        it combines with whatever was committed while it ran
  8. tests       the whole suite, on a fresh copy in a box with no network
  9. land        fast-forward the live folder to it
 10. restart     chip restarts through safe_restart and comes back up
 11. live        every model name resolves on its own client; a real message
                 gets exactly one reply (tests/live_turns.py); a real page
                 loads through the gateway
 12. acceptance  the order's own check, if it has one: a fixed kind, never a
                 shell command (acceptance_plan)

Status: a message check passed → "verified live"; everything passed without
one → "built, not verified"; else "failed" (the runner undoes 9 if it landed).

CLI (prints one JSON object on the last line; exit 0 pass, 1 fail):
  python fix_gate.py --root WS --start SHA --head REF --track repair|build
                     [--allowed '["skills/x.py", "docs/*"]'] [--skill NAME]
                     [--dirty TEXT] [--acceptance JSON] [--no-restart] [--no-live]
"""
import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
import time

PROTECTED = [
    "skills/fix_gate.py", "skills/self_heal.py", "skills/fix_index.py",
    "skills/model_check.py", "skills/safe_restart.py", "tests/live_turns.py",
    ".claude/skills/ship-a-fix/SKILL.md", "skills/heal_box.py", "scripts/run_suite.py",
]
PROTECTED_DIRS = (".claude/",)            # settings and hooks in there would run in every later Claude Code session
SUITE_TIMEOUT = 1800


def sh(args, root, timeout=120, env=None):
    r = subprocess.run(args, cwd=root, capture_output=True, text=True, errors="replace", timeout=timeout,
                       env=env)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def git(root, *args, timeout=60):
    code, out = sh(["git", *args], root, timeout=timeout)
    return code, out.strip()


def changed_files(root, start, head="HEAD"):
    """{path: status} for committed changes start..head (A/M/D/R...)."""
    code, out = git(root, "diff", "--name-status", "-M", "-z", f"{start}..{head}")
    parts, files, i = out.split("\0"), {}, 0
    while i + 1 < len(parts):
        st = parts[i][:1]
        if st in ("R", "C") and i + 2 < len(parts):
            if st == "R":
                files[parts[i + 1]] = "D"
            files[parts[i + 2]] = st
            i += 3
        else:
            files[parts[i + 1]] = st
            i += 2
    return files


def unsafe_entries(root, start, head, changed):
    """What a commit may not bring into the live folder: a link or a submodule (either can point outside it), and a
    new file at a path the live repo ignores. Those are the household's own (.env, config/users.json, data/): git
    overwrites an ignored file without a word."""
    bad = []
    code, raw = git(root, "diff", "--raw", "--no-renames", "-z", f"{start}..{head}")
    parts = raw.split("\0")
    for meta, path in zip(parts[::2], parts[1::2]):
        mode = (meta.split(" ") + [""])[1]
        if mode not in ("100644", "100755", "000000"):
            bad.append(f"{path} (not a plain file)")
    for p in changed:
        if git(root, "cat-file", "-e", f"{start}:{p}")[0] and git(root, "check-ignore", "-q", "--no-index", p)[0] == 0:
            bad.append(f"{p} (a household or runtime path)")
    return bad


def _names_tokens(root):
    """Household identifiers from the gitignored config, never printed."""
    toks = {"case": set(), "nocase": set(), "digits": set()}
    try:
        cfg = json.load(open(os.path.join(root, "config", "users.json")))
    except Exception:
        return toks
    for phone, u in (cfg.get("users") or {}).items():
        d = re.sub(r"\D", "", phone)
        if len(d) >= 10:
            toks["digits"].add(d[-10:])
        n = (u.get("name") or "").strip()
        if len(n) >= 3:
            toks["case"].add(n)
    bot = re.sub(r"\D", "", cfg.get("bot_number", ""))
    if len(bot) >= 10:
        toks["digits"].add(bot[-10:])
    for part in re.split(r"[,\s]+", cfg.get("home_location", "")):
        if len(part) >= 4 and part.isalpha():
            toks["nocase"].add(part.lower())
    return toks


def records_script(root):
    """The records check lives in gitignored data/tools (it reads the household's stores); CHIP_RECORDS_CHECK
    points elsewhere. None when this checkout has neither."""
    p = os.environ.get("CHIP_RECORDS_CHECK") or os.path.join(root, "data", "tools", "records_overlap.py")
    return p if os.path.exists(p) else None


def _records_check(root, start, paths, head="HEAD"):
    """(failed, detail) over the lines the heal ADDED; None in a checkout without the check and without
    household data (a public clone). On a box with household data a missing check is a failure."""
    script = records_script(root)
    if not script:
        if os.path.isdir(os.path.join(root, "data", "memory")):
            return True, "the records check (data/tools/records_overlap.py) is missing on a box with household data"
        return None
    rows = []
    for p in paths:
        if subprocess.run(["git", "-C", root, "check-ignore", "-q", "--no-index", p]).returncode == 0:
            continue                                   # ignored paths never leave the box
        code, diff = git(root, "diff", "-U0", "--no-color", f"{start}..{head}", "--", p)
        n = 0
        for line in diff.splitlines():
            m = re.match(r"^@@ -\S+ \+(\d+)", line)
            if m:
                n = int(m.group(1))
            elif line.startswith("+") and not line.startswith("+++"):
                rows.append(f"{p}\t{n}\t{line[1:]}")
                n += 1
    if not rows:
        return False, "no added lines"
    try:
        r = subprocess.run([sys.executable, script, "--stdin"], input="\n".join(rows) + "\n", text=True,
                           capture_output=True, timeout=600, cwd=root)
    except Exception as e:
        return True, f"records check did not run: {e}"
    if r.returncode not in (0,):
        return True, f"records check failed to run (exit {r.returncode})"
    hits = [h for h in r.stdout.splitlines() if h.strip()]
    # each hit is "path:line | source | masked term": the report keeps path:line and source only
    return bool(hits), (f"{len(hits)} added line(s) carry household records: "
                        + "; ".join(h.split(" | ")[0] + " (" + (h.split(" | ") + ["", ""])[1] + ")" for h in hits[:8])
                        if hits else f"{len(rows)} added lines clean")


def _count(text, toks):
    n = 0
    for t in toks["case"]:
        n += len(re.findall(rf"(?<![A-Za-z]){re.escape(t)}(?![a-z])", text))
    low = text.lower()
    for t in toks["nocase"]:
        n += len(re.findall(rf"(?<![a-z]){re.escape(t)}(?![a-z])", low))
    digits = re.sub(r"\D", "", text)
    for t in toks["digits"]:
        n += digits.count(t)
    return n


def acceptance_plan(text):
    """The order's check, from a fixed list (30 Dec 2026; it used to be a shell command run as Chip's user).
      {"check": "message", "text": <what Chip is asked>, "expect": <words the reply must contain>}
      {"check": "test", "text": "test_<topic>.py"}
    Returns (dict, "") or (None, why not)."""
    try:
        d = json.loads(text)
        kind, what, expect = d["check"], str(d["text"]).strip(), str(d.get("expect") or "").strip()
    except Exception:
        return None, "the order's check isn't one of the fixed kinds (it was staged before they existed: stage it again)"
    if kind == "test":
        ok = re.fullmatch(r"test_[a-z0-9_]+\.py", what)
        return ({"check": "test", "text": what}, "") if ok else (None, "a test check names one tests/test_<topic>.py")
    if kind != "message":
        return None, f"no such check: {kind}"
    if not expect:
        return None, "a message check needs the words the reply must contain"
    # The message goes out as the admin's: nothing that could act as a command, an approval or an option.
    word = re.match(r"\s*([\w' -]{1,40}):", what)
    if (not what or len(what) > 300 or "\n" in what or what[0] in "-!/"
            or (word and word.group(1).strip().lower() not in ("quick", "think hard"))
            or re.search(r"(?i)\b(approved?|reject(ed)?)\b", what)
            or re.match(r"(?i)\W*(y|yes|yep|yeah|sure|ok(ay)?|go|good to go|do it|send it|(the )?fix|cancel(l?ed)?"
                        r"|kill|drop|void|\d+)\b", what)):
        return None, "a message check is one plain question to Chip, never a command or an approval"
    return {"check": "message", "text": what, "expect": expect}, ""


def _box_suite(root, land, box_dir):
    """The whole suite on a fresh copy of `land`, in a box with no sign-in and no network. (ok, detail)"""
    from skills import heal_box
    ref = f"refs/heals/try/{os.getpid()}"
    box = None
    try:
        heal_box.git(root, "update-ref", ref, land, check=True)
        box = heal_box.Box(root, box_dir, ref)
        venv = os.path.join(root, "venv", "bin", "python3")
        code, out = box.run([venv if heal_box.BOX and os.path.exists(venv) else sys.executable, "scripts/run_suite.py"],
                            timeout=SUITE_TIMEOUT)
        return code == 0, out.strip()[-600:]
    except Exception as e:
        return False, f"the test box did not run: {type(e).__name__}: {e}"
    finally:
        if box:
            box.close()
        git(root, "update-ref", "-d", ref)


def run(root, start, track="repair", allowed=None, skill=None, acceptance=None,
        restart=True, live=True, head="HEAD", dirty="", box_dir=None):
    """Judge start..head. Everything up to `land` reads git objects or runs in a box: a repair that fails there never
    touched the live folder. verdict["landed"] is the commit now live, with verdict["before"] what it replaced."""
    checks, changed, landed = [], {}, {}

    def add(name, ok, problem="", note=""):
        checks.append({"check": name, "ok": bool(ok), "detail": str(note if ok else problem)[:600]})
        return ok

    def verdict(status, reason=""):
        return dict({"status": status, "reason": reason, "checks": checks, "changed": changed, "start": start}, **landed)

    # 1. history
    code, head_sha = git(root, "rev-parse", "--verify", "-q", f"{head}^{{commit}}")
    if not add("history", code == 0 and git(root, "merge-base", "--is-ancestor", start, head)[0] == 0,
               f"{start[:8]} is not an ancestor of the repair's commit: history was rewritten"):
        return verdict("failed", "history rewritten")
    head = head_sha
    changed = changed_files(root, start, head)

    # 2. committed: only the commit is judged and used, so anything left outside it would be lost
    if not add("committed", not dirty.strip(), dirty[:300]):
        return verdict("failed", "uncommitted or untracked files in the tree")

    # 3. scope
    if track == "build":
        name = re.sub(r"[^a-z0-9_]", "", (skill or "").lower())
        ok_paths = {f"skills/{name}.py", f"tests/test_{name}.py"} if name else set()
        bad = [f"{p} ({s})" for p, s in changed.items()
               if not (s == "A" and p in ok_paths)]
        made = changed.get(f"skills/{name}.py") == "A" if name else False
        if not add("scope", name and made and not bad,
                   ("no skill name" if not name else
                    f"the build did not add skills/{name}.py" if not made else
                    f"build track may only ADD {sorted(ok_paths)}; also touched: {bad}")):
            return verdict("failed", "outside the build track's scope" if bad or not name
                           else "the build added nothing")
    else:
        pats = allowed or ["*"]
        bad = [p for p in changed if not any(fnmatch.fnmatch(p, g) for g in pats)]
        if not add("scope", not bad, f"not in the order's allowed files {pats}: {bad}"):
            return verdict("failed", "touched files the order did not allow")
    bad = unsafe_entries(root, start, head, changed)
    if not add("plain files", not bad, f"may not come in with a repair: {bad}"):
        return verdict("failed", "brought in a link or a household path")

    # 4. protected (exact paths only can lift protection)
    explicit = set(allowed or [])
    hit = [p for p in changed if (p in PROTECTED or p.startswith(PROTECTED_DIRS)) and p not in explicit]
    hit += [f"{p} ({s})" for p, s in changed.items()
            if p.startswith("tests/") and s in ("M", "D", "R") and p not in explicit]
    if not add("protected", not hit, f"changed protected files: {hit}"):
        return verdict("failed", "changed the gate machinery or an existing test")

    # 5. compile (parsed here, never run here)
    errs = []
    for p, s in changed.items():
        if s != "D" and p.endswith(".py"):
            r = subprocess.run(["git", "-C", root, "cat-file", "blob", f"{head}:{p}"], capture_output=True, timeout=60)
            try:
                compile(r.stdout, p, "exec", dont_inherit=True)
            except Exception as e:
                errs.append(f"{p}: {type(e).__name__}: {str(e)[:150]}")
    if not add("compile", not errs, "; ".join(errs)):
        return verdict("failed", "a changed file does not compile")

    # 6. names (new occurrences only, so existing text never blocks a fix) and records, against the live stores
    toks = _names_tokens(root)
    grew = []
    for p, s in changed.items():
        if s == "D":
            continue
        now, before = (r[1] if r[0] == 0 else "" for r in (git(root, "show", f"{head}:{p}"),
                                                           git(root, "show", f"{start}:{p}")))
        if _count(now, toks) > _count(before, toks):
            grew.append(p)
    if not add("names", not grew, f"new household identifiers in: {grew}"):
        return verdict("failed", "household names added to tracked files")
    rec = _records_check(root, start, [p for p, s in changed.items() if s != "D"], head)
    if not add("records", rec is None or not rec[0], rec[1] if rec else "",
               note="" if rec else "skipped: no records check in this checkout"):
        return verdict("failed", "household records added to tracked files")

    # 7. onto the live code as it is now (someone may have committed while the repair ran)
    from skills import heal_box
    now = git(root, "rev-parse", "HEAD")[1]
    land = head
    if now != start:
        base = git(root, "merge-base", now, head)[1]
        land = heal_box.combine(root, base, now, head, "Merge a repair made on earlier code")
    if not add("fits the live code", bool(land), "the same lines changed while the repair ran"):
        return verdict("failed", "the live code changed while the repair ran, and the two don't fit together")

    # 8. tests, in a box of their own
    ok, out = _box_suite(root, land, box_dir or tempfile.mkdtemp(prefix="heal_gate_"))
    if not add("tests", ok, out, note=out):
        return verdict("failed", "tests failed")

    # the order's own check, before anything goes live on it
    plan = None
    if acceptance:
        plan, why = acceptance_plan(acceptance)
        if plan and plan["check"] == "test" and git(root, "cat-file", "-e", f"{land}:tests/{plan['text']}")[0]:
            plan, why = None, f"tests/{plan['text']} does not exist"
        if not add("acceptance check", plan, why):
            return verdict("failed", "the order's acceptance check can't be run")

    # 9. land: the first moment the live folder changes. Hooks off: this repo's own, not needed here.
    code, out = git(root, "-c", "core.hooksPath=/dev/null", "merge", "--ff-only", "-q", land)
    if not add("land", code == 0, out[-300:]):
        return verdict("failed", "the live folder has unsaved edits to the same files, so nothing was applied")
    landed = {"landed": land, "before": now}

    # 10. restart
    if restart:
        log = os.path.join(root, "coordinator.log")
        was = os.path.getsize(log) if os.path.exists(log) else 0
        code, out = sh([sys.executable, "skills/safe_restart.py"], root, timeout=900)
        up = code == 0
        if up:
            # the coordinator's own startup check has to have run, since this restart
            t0 = time.time()
            seen = False
            while time.time() - t0 < 90 and not seen:
                try:
                    with open(log, errors="replace") as f:
                        f.seek(was if os.path.getsize(log) >= was else 0)      # smaller = the log was rotated
                        seen = "model check:" in f.read()
                except Exception:
                    pass
                if not seen:
                    time.sleep(3)
            up = seen
        if not add("restart", up, out[-300:]):
            return verdict("failed", "chip did not come back up")

    # 11. live
    if live:
        code, out = sh([sys.executable, "skills/model_check.py"], root, timeout=120)
        if not add("live:models", code == 0, out.strip().splitlines()[-1] if out.strip() else ""):
            return verdict("failed", "a model name does not resolve on its client")
        code, out = sh([sys.executable, "tests/live_turns.py", "--expect", "4|four",
                        "quick: what is 2 plus 2"], root, timeout=300)
        if not add("live:message", code == 0, out.strip()[-300:]):
            return verdict("failed", "a real message did not get exactly one reply")
        code, out = sh([sys.executable, "-c",
                        "import sys; sys.path.insert(0,'.'); from skills import gateway; "
                        "t,m=gateway.fetch('https://example.com', fresh=True); "
                        "sys.exit(0 if 'Example Domain' in t else 1)"], root, timeout=120)
        if not add("live:web", code == 0, out.strip()[-200:]):
            return verdict("failed", "a real page did not load through the gateway")

    # 12. acceptance
    if plan and plan["check"] == "message":
        try:
            code, out = sh([sys.executable, "tests/live_turns.py", "--expect", plan["expect"], plan["text"]], root,
                           timeout=600)
        except subprocess.TimeoutExpired:
            code, out = 124, "timed out"
        if not add("acceptance", code == 0, out.strip()[-400:]):
            return verdict("failed", "the order's acceptance check failed")
        return verdict("verified live")
    add("acceptance", True, note=f"tests/{plan['text']} passed with the suite; not exercised live" if plan else
        "no acceptance check: the change itself was not exercised")
    return verdict("built, not verified")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--track", default="repair", choices=["repair", "build"])
    ap.add_argument("--allowed", default="[]")
    ap.add_argument("--skill")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--dirty", default="")
    ap.add_argument("--box-dir")
    ap.add_argument("--acceptance")
    ap.add_argument("--no-restart", action="store_true")
    ap.add_argument("--no-live", action="store_true")
    ap.add_argument("--no-box", action="store_true", help="tests only: a plain temp folder instead of the box")
    a = ap.parse_args()
    sys.path.insert(0, a.root)
    if a.no_box:
        from skills import heal_box
        heal_box.BOX = False
    v = run(a.root, a.start, a.track, json.loads(a.allowed or "[]") or None, a.skill,
            a.acceptance, restart=not a.no_restart, live=not a.no_live, head=a.head, dirty=a.dirty, box_dir=a.box_dir)
    print(json.dumps(v))
    sys.exit(0 if v["status"] != "failed" else 1)


if __name__ == "__main__":
    main()
