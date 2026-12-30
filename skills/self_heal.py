"""
skills/self_heal.py — Chip repairs itself via Claude Code, with the admin's approval
===============================================================================
Added 19 Nov 2026. Replaces the in-band patcher the audit wrote off (M5: it
waited on log strings that no longer print, called functions with the wrong
arity, and showed the model 8,000 characters of a 160KB file). Instead of
generating patches from a keyhole, Chip now delegates repair to the Claude
Code CLI already installed on this Pi — the same tooling the admin uses, with the
whole repo, real file tools, and CLAUDE.md context.

Flow (admin-only, two-step by design):
  fix: <description>     stage a repair job (description + recent log tail)
  fix: approve [ID]      launch it — detached, so it survives a coordinator
                         restart mid-repair; results arrive on Signal
  fix: reject [ID]       reject the staged job (kept as a record, restorable)
  fix: restore ID        put a rejected job back on the queue
  fix: status            show the staged-fix index

Since 20 Nov 2026 the queue itself lives in skills/fix_index.py — a durable,
multi-slot SQLite store where every order carries a stable FIX-NNNN id and
nothing is ever deleted. This module keeps the launch, the sandbox decisions
and the Signal reporting; it no longer owns the state. See fix_index.py for
why that split exists.

The launched job runs `claude -p` with --dangerously-skip-permissions, inside a
sealed box (skills/heal_box.py, 30 Dec 2026): a copy of the tracked code, no
household records, no keys but its own sign-in, no way out but the Claude API.
Its commit reaches the live folder only after skills/fix_gate.py has passed it.
Nothing runs until the admin has read the staged job and approved it.
"""
import glob
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from datetime import datetime

import os as _os, sys as _sys
_cc = _os.path.dirname(_os.path.abspath(__file__))
while _cc != "/" and not _os.path.exists(_os.path.join(_cc, "chip_config.py")):
    _cc = _os.path.dirname(_cc)
if _cc not in _sys.path:
    _sys.path.insert(0, _cc)
from chip_config import WORKSPACE
from skills import fix_index, heal_box
PENDING_FILE  = f"{WORKSPACE}/data/patches/pending_heal.json"   # legacy; migrated by fix_index
HEAL_LOG_DIR  = f"{WORKSPACE}/data/patches"
SIGNAL_SOCKET = os.getenv("SIGNAL_SOCKET", "/run/signal-cli/signal.sock")
import sys as _sys
_sys.path.insert(0, WORKSPACE)
from chip_config import ADMIN_PHONE
TIMEOUT_SECS  = 1800
REPAIR_MAX_CHARS = 3000      # one problem per repair order (spec D.1)
PER_RUN_CAP_USD  = 10.0      # passed to claude --max-budget-usd
DAILY_CAP_USD    = 20.0      # past this, approval needs 'override' (spec D.7).
                             # A run always gets the full per-run budget: what is left of the
                             # day never shrinks it.
BUILD_RETRIES    = 1         # build track: resume the same session once after a failed gate
RESTART_AFTER_ROLLBACK = True  # tests switch this off
GATE_FLAGS = []                # tests pass ["--no-restart", "--no-live"]
SESSION_DAYS   = 14            # a finished heal's Claude Code session, kept for 'fix: continue'


def _cap(name, default):
    try:
        from skills.browse_capture import _RC
        return float(getattr(_RC, name, default))
    except Exception:
        return default
# Pinned explicitly: the CLI's saved default can be an alias a headless run
# cannot resolve (a job failed that way on 19 Nov 2026).
# 3 Dec 2026: from llm.OPUS (the one place model names live), not a literal
# that went stale when Opus 5.5 shipped.
from skills import llm as _llm
HEAL_MODEL    = os.getenv("CHIP_HEAL_MODEL", _llm.OPUS)

def _find_claude():
    """The Claude Code installed for this user (~/.npm-global) first, then PATH: under a
    service, PATH can find an older system-wide install that is too old to run."""
    own = os.path.expanduser("~/.npm-global/bin/claude")
    if os.path.isfile(own) and os.access(own, os.X_OK):
        return own
    return shutil.which("claude") or own


CLAUDE_BIN = _find_claude()


def _claude_version():
    """'2.1.347 (Claude Code)' for the heal log, so a stale binary is visible."""
    try:
        out = subprocess.run([CLAUDE_BIN, "--version"], capture_output=True, text=True, timeout=30)
        lines = (out.stdout or out.stderr or "").strip().splitlines()
        return lines[0][:80] if lines else "unknown"
    except Exception as e:
        return f"unknown ({e.__class__.__name__})"

HOUSE_RULES = """You are repairing Chip, a live household assistant, at the admin's request.
Where you are: a sealed box with a copy of the tracked code at its usual path. The household's data and settings,
the logs, Signal, the services and the internet are not in here; the tests run on the config/*.example.* files. That
is by design: don't look for a way around it. If the job needs any of them, STOP and say what it needs.
Rules:
- Anchored, minimal edits; venv/bin/python3 -m py_compile every file you change.
- Commit your work in this copy, with a plain-English message; leave nothing uncommitted or untracked. Your commit is
  taken out, checked, tested again in another box, and only then applied to the live code. Never rewrite history.
- Don't restart anything and don't try it live: the checks that run after you do both.
- If the fix is unsafe or unclear, STOP and say so rather than guessing.
- Keep household data out of code: names, numbers, places and vocabulary belong in the gitignored files under config/,
  read through chip_config. That includes comments and tests.
- The state note (chip_current_state.md) is read-only here. Write your entry for it to $CHIP_HEAL_OUT/state_note.md: one
  paragraph, what changed and what is not verified. It is added to the note once the repair is live.
- End with a 3-6 line plain-text summary of what you changed and how you verified it,
  then ONE final line in exactly this form (the admin's phone shows only this):
  RESULT: <one sentence, plain words, what changed> | STATUS: <built, not verified | failed> | COMMIT: <hash or none>
  Your STATUS is for the log only: the status the admin sees comes from the checks (skills/fix_gate.py)."""


def _signal_send(message, recipient=ADMIN_PHONE):
    """Standalone Signal send (same pattern as vpn_guard) — must not depend
    on the coordinator, which may be mid-restart during a heal."""
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(30)
        s.connect(SIGNAL_SOCKET)
        s.sendall((json.dumps({
            "jsonrpc": "2.0", "method": "send", "id": 1,
            "params": {"recipient": [recipient], "message": message},
        }) + "\n").encode())
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        s.close()
        return True
    except Exception as e:
        print(f"self_heal signal send failed: {e}")
        return False


LOG_TAIL_MAX = 2000
_LOG_KEEP = re.compile(r"Traceback|^\s+File \"|^\s{4}\S|Error|Exception|⚠️|❌|\bWARN|warning|failed|refused|timed out",
                       re.I)
_LOG_DROP = re.compile(r"^(📨 |🧠 \[|📄 Text attachment|📤 →|🎮 →|⏰ Fired)")


def _log_tail(lines=200):
    """What a work order gets from coordinator.log (29 Dec 2026): only traceback, error and warning lines from the
    last 200, never message lines, at most 2,000 characters. The log is a route for outside text into the healer."""
    try:
        out = subprocess.check_output(
            ["tail", "-n", str(lines), f"{WORKSPACE}/coordinator.log"],
            text=True, timeout=10, errors="replace")
    except Exception:
        return "(log unavailable)"
    return filter_log(out)


def filter_log(text):
    kept = [ln for ln in (text or "").splitlines() if not _LOG_DROP.match(ln) and _LOG_KEEP.search(ln)]
    out = "\n".join(kept)
    return out[-LOG_TAIL_MAX:] if out else "(no errors or warnings in the last 200 lines)"


# ─── Coordinator-side: staging and launch ─────────────────────────────────────

# ─── Plain-language decisions (24 Nov 2026) ───────────────────────────────────
# "fix 12 approved", "approve 12", "approved FIX-0012", "fix 13 rejected",
# "approve fix 12 override". The WHOLE message must be the decision. A bare
# number needs "approve/reject" in front of it or the word "fix" beside it, so
# "3 approved" in some other conversation can never launch a heal. Callers
# accept this only from an admin's own Signal message — never from a model.
_APPROVE = ("approve", "approved", "ok", "okay", "go", "go ahead", "good to go", "yes")
_REJECT = ("reject", "rejected", "cancel", "cancelled", "canceled", "drop", "kill")
_STRONG = ("approve", "approved", "reject", "rejected")


def _alt(words):
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


def parse_approval(text, in_fix_command=False):
    """('approve'|'reject', 'FIX-NNNN' or None, override: bool), or None."""
    t = re.sub(r"\s+", " ", (text or "").strip().lower())
    t = re.sub(r"[.!]+$", "", t).strip()
    if not t or len(t) > 60:
        return None
    override = False
    m = re.search(r"[\s,]+override$", t)
    if m:
        override, t = True, t[:m.start()].strip()
    every, strong = _alt(_APPROVE + _REJECT), _alt(_STRONG)
    fixn = r"(?:the\s+)?fix[\s:#-]*0*(\d{1,4})"
    pats = [rf"^({every})\s+{fixn}$",                       # approve fix 12 / ok fix-0012
            rf"^({strong})\s+#?0*(\d{{1,4}})$",                # approve 12
            rf"^{fixn}\s+(?:is\s+)?({every})$"]                # fix 12 approved
    if in_fix_command:                                        # after "fix:"
        pats += [rf"^({every})\s+#?0*(\d{{1,4}})$", rf"^#?0*(\d{{1,4}})\s+(?:is\s+)?({every})$"]
    for pat in pats:
        m = re.match(pat, t)
        if m:
            g = [x for x in m.groups() if x]
            word = next(x for x in g if not x.isdigit())
            num = next(x for x in g if x.isdigit())
            verb = "approve" if word in _APPROVE else "reject"
            return verb, f"FIX-{int(num):04d}", override
    m = re.match(rf"^(?:({strong})\s+(?:the\s+)?fix|(?:the\s+)?fix\s+(?:is\s+)?({strong}))$", t)
    if m:
        word = m.group(1) or m.group(2)
        return ("approve" if word in _APPROVE else "reject"), None, override
    return None


def decide(verb, fix_id, override=False):
    """Run a parsed decision through the same paths as 'fix: approve/reject'."""
    if verb == "approve":
        return approve(fix_id, override=override)
    return reject(fix_id)


MODEL_ORDER_MAX_CHARS = 500      # an order Chip writes is 2-3 sentences, short enough to read and approve on a
MODEL_ORDER_MAX_SENTENCES = 3    # phone (29 Dec 2026); a fix: typed by the admin passes whole


def _sentences(text):
    import re as _re
    return [s for s in _re.split(r"(?<=[.!?])\s+", (text or "").strip()) if s.strip()]


def _check_words(text):
    """The order's check as the admin reads it."""
    from skills.fix_gate import acceptance_plan
    plan, why = acceptance_plan(text)
    if not plan:
        return f"can't be run: {why}."
    if plan["check"] == "test":
        return f"tests/{plan['text']} passes."
    return f"I get asked \"{plan['text']}\" and the reply must contain \"{plan['expect'].replace('|', '\" or \"')}\"."


def stage(description, staged_by="the admin", supersedes=None, track="repair",
          files=None, acceptance="", check=None, skill_name=None, continue_of=None,
          then="", by_model=False, tainted=False):
    """Stage an order. Returns (info_dict, message). Refuses (ValueError) an
    order the gate could not judge (spec D.5 'before' — code first):

      repair  one problem: at most REPAIR_MAX_CHARS of description; `files` is
              the list of paths/globs it may touch (default: any tracked file
              except the protected gate machinery).
      build   a NEW skill: skill_name is required and skills/<name>.py must
              not exist yet (unless continuing an earlier build). It may only
              add skills/<name>.py and tests/test_<name>.py.

    check: how the gate tries the result, from a fixed list (fix_gate.acceptance_plan), never a command:
           {"check": "message", "text": ..., "expect": ...} or {"check": "test", "text": "test_<topic>.py"}.
    """
    import re as _re
    track = (track or "repair").lower()
    description = (description or "").strip()
    if parse_approval(description, in_fix_command=True) or _re.fullmatch(
            r"(?is)\s*(approved?|ok|okay|go ahead)\b[\s:,-]*(the\s+)?(fix[\s:#-]*)?\d{0,4}\.?\s*", description):
        raise ValueError("that reads as an approval, not a work order. To approve, say "
                         "'approve FIX-0012' (or 'fix 12 approved').")
    if track not in ("repair", "build"):
        raise ValueError("track must be repair or build")
    if by_model and (len(description) > MODEL_ORDER_MAX_CHARS
                     or len(_sentences(description)) > MODEL_ORDER_MAX_SENTENCES):
        raise ValueError(f"say it in 2-3 sentences (at most {MODEL_ORDER_MAX_CHARS} characters): what is wrong "
                         f"and what done looks like. The admin approves exactly this text.")
    if continue_of:
        prev = fix_index.get(continue_of)
        if not prev:
            raise ValueError(f"{continue_of} does not exist")
        if not prev.get("session_id"):
            raise ValueError(f"{continue_of} has no session to continue")
        track = prev.get("track") or track
        skill_name = skill_name or prev.get("skill_name")
        if not files:
            try:
                files = json.loads(prev.get("allowed_paths") or "[]")
            except Exception:
                files = None
    if track == "repair":
        if len(description) > REPAIR_MAX_CHARS:
            raise ValueError(f"that order is {len(description)} characters; a repair is one "
                             f"problem in at most {REPAIR_MAX_CHARS}. Split it, or make it a "
                             f"redesign for an interactive session.")
        files = [f.strip() for f in (files or ["*"]) if f and f.strip()]
        out_of_reach = [f for f in files if not _re.search(r"[*?\[]", f)
                        and heal_box.git(WORKSPACE, "ls-files", "--error-unmatch", f)[0]
                        and heal_box.git(WORKSPACE, "check-ignore", "-q", "--no-index", f)[0] == 0]
        if out_of_reach:
            raise ValueError(f"a repair works on a copy of the code and can't reach {', '.join(out_of_reach)} (household "
                             f"data or settings). That change needs a session with the admin")
    else:
        skill_name = _re.sub(r"[^a-z0-9_]", "", (skill_name or "").lower())
        if not skill_name:
            raise ValueError("a build order needs a skill name (letters, digits, underscores)")
        if not continue_of and os.path.exists(os.path.join(WORKSPACE, "skills", f"{skill_name}.py")):
            raise ValueError(f"skills/{skill_name}.py already exists — a change to it is a repair")
        files = [f"skills/{skill_name}.py", f"tests/test_{skill_name}.py"]
    acceptance_cmd = ""
    if check:
        from skills.fix_gate import acceptance_plan
        plan, why = acceptance_plan(json.dumps(check))
        if not plan:
            raise ValueError(why)
        acceptance_cmd = json.dumps(plan, ensure_ascii=False)
    os.makedirs(HEAL_LOG_DIR, mode=0o700, exist_ok=True)
    info = fix_index.stage(description, staged_by=staged_by, supersedes=supersedes,
                           log_tail=_log_tail(), track=track, allowed_paths=files,
                           acceptance=acceptance, acceptance_cmd=acceptance_cmd,
                           skill_name=skill_name, continue_of=continue_of,
                           followup=then)
    # One line (One Voice spec D.6). The full work order is one command away
    # ('fix: status FIX-NNNN') instead of being dumped on the phone; the id
    # and title here come from the stored record, so what the admin approves
    # is what was staged, not a model's paraphrase of it.
    extra = f" Replaces {info['supersedes']}." if info.get("supersedes") else ""
    kind = f"new skill '{skill_name}'" if track == "build" else "repair"
    cont = f", continuing {continue_of}" if continue_of else ""
    # What is being approved, visibly: the files it may touch and any command
    # the gate will run (Chip writes these; the admin should see them).
    # 29 Dec 2026: the WHOLE order, never a cut-down summary, so a plain approve covers exactly what runs (the
    # runner checks the stored hash). An order staged after reading outside content says so.
    scope = (f" Files: {', '.join(files)}." if track == "repair" else f" Adds: {', '.join(files)}.")
    done = f" Done when: {acceptance.strip()}" if (acceptance or "").strip() else ""
    if done and not done.endswith((".", "!", "?")):
        done += "."
    check_cmd = f" Check: {_check_words(acceptance_cmd)}" if acceptance_cmd else ""
    taint = " (Staged after reading email, a web page or an upload.)" if tainted else ""
    num = int(info["fix_id"].split("-")[1])
    msg = (f"Staged {info['fix_id']} ({kind}{cont}): {description.strip()}{extra}"
           f"{scope}{done}{check_cmd}{taint} Say 'approve {num}' to run it.")
    return info, msg


def reject(fix_id=None):
    _, msg = fix_index.reject(fix_id)
    return msg


def restore(fix_id=None):
    _, msg = fix_index.restore(fix_id)
    return msg


def status():
    return fix_index.render()


def detail(fix_id):
    """'fix: status FIX-NNNN' — one record in full: the exact staged text,
    its status, phases and log. This is where the work order lives now that
    staging replies are one line."""
    rec = fix_index.get(fix_id)
    if not rec:
        return f"No record {fix_id.strip().upper()}."
    try:
        phases = json.loads(rec.get("phases") or "[]")
    except Exception:
        phases = []
    lines = [f"{rec['fix_id']} — {rec['status']} (requested by {rec['requested_by']}, "
             f"{rec['created_at'][:16].replace('T', ' ')})"]
    if rec.get("supersedes"):
        lines.append(f"Replaces {rec['supersedes']}.")
    if rec.get("superseded_by"):
        lines.append(f"Superseded by {rec['superseded_by']}.")
    lines.append(f"Track: {rec.get('track') or 'repair'}"
                 + (f" (skill {rec['skill_name']})" if rec.get("skill_name") else ""))
    try:
        _files = json.loads(rec.get("allowed_paths") or "[]")
    except Exception:
        _files = []
    if _files:
        lines.append(f"May touch: {', '.join(_files)}")
    if rec.get("acceptance"):
        lines.append(f"Acceptance: {rec['acceptance']}")
    if rec.get("acceptance_cmd"):
        lines.append(f"Check: {_check_words(rec['acceptance_cmd'])}")
    if rec.get("gate_status"):
        lines.append(f"Gate: {rec['gate_status']}"
                     + (f" · ${rec['cost_usd']:.2f}" if rec.get("cost_usd") is not None else ""))
    if rec.get("session_id"):
        lines.append(f"Session: {rec['session_id']} (claude --resume {rec['session_id']})")
    lines += ["", rec["description"].strip()]
    if phases:
        lines += ["", "Phases:"] + [f"- {p.get('at', '')[11:16]} {p.get('note', '')}"
                                    for p in phases[-8:]]
    if rec.get("log_path"):
        lines += ["", f"Log: {os.path.basename(rec['log_path'])}"]
    if rec.get("note"):
        lines += [f"Note: {rec['note']}"]
    return "\n".join(lines)


def _unit_cmd(unit):
    """The systemd-run command line for one healer unit (split out for the test)."""
    return ["systemd-run", "--user", f"--unit={unit}", "--collect",
            f"--working-directory={WORKSPACE}",
            f"--setenv=HOME={os.path.expanduser('~')}",
            f"--setenv=CHIP_WORKSPACE={WORKSPACE}",
            f"{WORKSPACE}/venv/bin/python3", f"{WORKSPACE}/skills/self_heal.py", "--run"]


ENV_KEEP = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TERM", "USER", "LOGNAME", "CHIP_WORKSPACE")


def _clean_env(launcher=False):
    """The healer's environment from an allowlist (29 Dec 2026), never a copy of a process environment that may
    hold keys loaded from .env. CHIP_HEAL_* passes (the heal's own settings); the launcher also needs the user
    manager's runtime dir and bus."""
    env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
    env.update({k: v for k, v in os.environ.items() if k.startswith("CHIP_HEAL_")})
    if launcher:
        for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
            if k in os.environ:
                env[k] = os.environ[k]
    return env


def _user_bus_env():
    """chip.service is a system unit (User=<login>) with no session environment, so
    name the user manager's runtime dir and bus explicitly."""
    env = _clean_env(launcher=True)
    run = f"/run/user/{os.getuid()}"
    env.setdefault("XDG_RUNTIME_DIR", run)
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={run}/bus")
    return env


def _launch_unit():
    """Start a detached healer unit. Returns (ok, detail).

    Launched as its own transient systemd unit. A plain detached child stays
    inside chip.service's control group, and systemd kills the whole group on
    restart - which is exactly how a healer died mid-job on 19 Nov 2026, the
    moment it restarted the service it had just repaired.

    A unit under the admin's own user manager (3 Dec 2026), no root: the old
    `sudo -n systemd-run --uid` had no NOPASSWD rule and only ever worked on a
    cached password. Needs `loginctl enable-linger` so the user manager runs
    with no one logged in."""
    unit = f"chip-heal-{datetime.now():%Y%m%d-%H%M%S}"
    try:
        r = subprocess.run(_unit_cmd(unit), capture_output=True, text=True,
                           timeout=30, env=_user_bus_env())
    except Exception as e:
        return False, str(e)[:300]
    if r.returncode != 0:
        return False, (r.stderr or r.stdout).strip()[:300]
    return True, unit


def approve(fix_id=None, override=False):
    """Human-only. Marks the record approved; launches it only if the runner
    is free. A second approval while one runs stays queued rather than racing.
    Past the daily heal spend cap, approval needs 'override' (spec D.7)."""
    spent, runs = fix_index.spend_today()
    cap = _cap("HEAL_DAILY_CAP_USD", DAILY_CAP_USD)
    if spent >= cap and not override:
        target = (fix_id or "").strip().upper() or "the staged job"
        return (f"Heal spend today is ${spent:.2f} over {runs} run(s), past the ${cap:.0f} "
                f"cap. Approve anyway with 'fix: approve {target} override'.")
    approved, msg = fix_index.approve(fix_id)
    if not approved:
        return msg
    if fix_index.running():
        return msg                       # already explains the queueing
    ok, detail = _launch_unit()
    if not ok:
        fix_index.set_status(approved, "failed", note=f"launch failed: {detail}")
        return f"{approved} approved but the healer failed to launch: {detail}"
    return f"{approved} approved and running. I'll tell you when it's done, usually 2-10 min."


# ─── Detached runner ──────────────────────────────────────────────────────────

def run_job():
    """One heal, start to finish (One Voice spec D.4/D.5; in a box since 30 Dec 2026):
    code before (start commit, budget, session, the box) → the healer, on its own copy → its commit taken out as a
    ref → code after (the gate, run from the starting commit, which lands it) → status, undo if it landed and then
    failed, one result line. Every exit reaches _finish_job."""
    os.umask(0o077)          # heal logs owner-only (29 Dec 2026)
    spec = fix_index.claim_next()
    if spec is None:
        print("no approved job to claim")
        return 1
    fix_id   = spec["fix_id"]
    track    = spec.get("track") or "repair"
    ts       = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = f"{HEAL_LOG_DIR}/heal_{ts}.log"
    fix_index.set_status(fix_id, "running", log_path=os.path.basename(log_path))

    def refuse(reason, log):
        open(log_path, "a").write(f"JOB: {fix_id}\nREFUSED: {log}\n")
        _finish_job(fix_id, spec, track, {"status": "failed", "checks": [], "reason": reason, "nothing_changed": True},
                    0.0, "", log_path, 0)
        return 1
    if not fix_index.order_ok(spec):
        # What was approved is what was staged, by hash (29 Dec 2026). A record edited after staging, or staged
        # before the hash existed, never runs.
        return refuse("the order does not match what was staged (changed afterwards, or staged before the check "
                      "existed); nothing ran. Stage it again to run it", "the order does not match what was staged")
    if spec.get("acceptance_cmd"):
        from skills.fix_gate import acceptance_plan
        plan, why = acceptance_plan(spec["acceptance_cmd"])
        if not plan:
            return refuse(f"{why}; nothing ran", why)
    start_head = _git_head(full=True)
    if not start_head:
        # Without a starting commit the gate has nothing to compare against
        # and an undo has nothing to return to. Refuse to run at all.
        return refuse("could not read the starting commit; the healer was not run",
                      "could not read the starting commit (git rev-parse HEAD failed)")
    ref, box = f"refs/heals/{fix_id}", None
    for left in glob.glob(f"{HEAL_LOG_DIR}/box_*"):         # one heal runs at a time: these are a crashed one's
        shutil.rmtree(left, ignore_errors=True)
    try:
        base = _start_point(spec, fix_id, start_head)
        box = heal_box.Box(WORKSPACE, os.path.join(HEAL_LOG_DIR, f"box_{fix_id}"), f"refs/heals/base/{fix_id}")
        session, resume = _session_for(spec, box)
    except Exception as e:
        if box:
            box.close()
        heal_box.git(WORKSPACE, "update-ref", "-d", f"refs/heals/base/{fix_id}")
        return refuse(f"the repair box did not start, so nothing ran: {str(e)[:200]}", f"no box: {type(e).__name__}: {e}")
    fix_index.set_fields(fix_id, session_id=session, start_head=start_head)
    try:
        allowed = json.loads(spec.get("allowed_paths") or "[]")
    except Exception:
        allowed = []
    # Per-run spend cap, enforced by Claude Code itself; the daily cap is
    # enforced when the admin approves (approve()).
    budget = round(_cap("HEAL_RUN_CAP_USD", PER_RUN_CAP_USD), 2)

    header = (f"JOB: {fix_id} ({track})\nORDER: {spec['description']}\n"
              f"STAGED: {spec['created_at']}\nSTARTED: {datetime.now().isoformat()}\n"
              f"SESSION: {session} ({'resumed' if resume else 'new'})  BUDGET: ${budget}\n"
              f"START: {start_head}\n\n")
    open(log_path, "w").write(header)

    gate, cost_total, result_text, iterations = None, 0.0, "", 0
    note = state_para = ""
    try:
        rc, cost, result_text = _run_claude(_prompt(spec, fix_id, track, allowed, resume),
                                            session, resume, budget, log_path, box, fix_id)
        cost_total += cost
        iterations = 1
        if rc != 0:
            note = f"healer exited {rc}"
        got = box.collect(base, ref)
        if not got["head"] and not got["dirty"]:
            # 20 Dec 2026: FIX-0016's healer died on an API error with no diff,
            # the gate passed every check on nothing, and the queue said "done".
            # A heal that changed nothing is "failed" when the healer didn't
            # finish, else "no change" (e.g. already present). No gate, no restart.
            gate = ({"status": "failed",
                     "reason": f"the healer never finished ({note}): "
                               f"{_first_sentence(result_text) or 'no output'}"[:300],
                     "checks": [], "nothing_changed": True} if rc != 0 else
                    {"status": "no change", "reason": "the healer changed nothing",
                     "checks": [], "nothing_changed": True})
            return 0
        while True:
            gate = _run_gate(fix_id, start_head, track, allowed, spec, log_path, got["head"] or base, got["dirty"])
            if gate["status"] != "failed" or gate.get("landed") or track != "build" or iterations > BUILD_RETRIES:
                break
            # Build track: inside the one approval, the builder gets one more
            # go in the same session, with the gate's findings (spec D.2).
            left = max(0.5, budget - cost_total)
            rc, cost, more = _run_claude(
                "The gate failed: " + gate.get("reason", "") + "\n" + _for_healer(gate) +
                "\nFix it within the same limits (only add skills/" +
                f"{spec.get('skill_name')}.py and tests/test_{spec.get('skill_name')}.py), "
                "commit, and end with the RESULT line.",
                session, True, round(left, 2), log_path, box, fix_id)
            cost_total += cost
            result_text = more or result_text
            iterations += 1
            got = box.collect(base, ref)
        if gate["status"] != "failed":
            state_para = (heal_box.read_out(box.out, "state_note.md", 20000) or b"").decode(errors="replace")
    except Exception as e:
        note = f"runner error: {type(e).__name__}: {str(e)[:200]}"
        print(f"self_heal: {note}")
    finally:
        _keep_session(box, session)
        box.close()
        heal_box.git(WORKSPACE, "update-ref", "-d", f"refs/heals/base/{fix_id}")
        _finish_job(fix_id, spec, track, gate, cost_total, result_text, log_path, iterations, note, state_para)
    return 0


# Checks whose findings come from the box or the code itself. The others ran on the live box (its records, its log, a
# real reply): the healer hears that they failed, never what they printed.
_HEALER_MAY_READ = ("history", "committed", "scope", "plain files", "protected", "compile", "fits the live code",
                    "tests", "acceptance check")


def _for_healer(gate):
    return "\n".join(f"- {c['check']}: {c['detail'] if c['check'] in _HEALER_MAY_READ else 'failed'}"
                     for c in gate.get("checks", []) if not c["ok"])


def _start_point(spec, fix_id, start_head):
    """The commit the healer's copy starts from, as refs/heals/base/<id>. The live code; for 'continue' of a heal that
    never went live, the live code with that work on top."""
    base = start_head
    prev = f"refs/heals/{spec['continue_of']}" if spec.get("continue_of") else None
    if prev and heal_box.git(WORKSPACE, "rev-parse", "-q", "--verify", prev)[0] == 0 \
            and heal_box.git(WORKSPACE, "merge-base", "--is-ancestor", prev, start_head)[0]:
        fork = heal_box.git(WORKSPACE, "merge-base", start_head, prev, check=True)[1]
        base = (heal_box.combine(WORKSPACE, fork, start_head, prev, f"Continue {spec['continue_of']}")
                if fork != start_head else heal_box.git(WORKSPACE, "rev-parse", prev)[1]) or start_head
    heal_box.git(WORKSPACE, "update-ref", f"refs/heals/base/{fix_id}", base, check=True)
    return base


def _prompt(spec, fix_id, track, allowed, resumed=False):
    try:
        from skills.fix_gate import PROTECTED
    except Exception:
        PROTECTED = []
    if track == "build":
        name = spec.get("skill_name")
        scope = (f"TRACK: build — a NEW skill. Create exactly skills/{name}.py and "
                 f"tests/test_{name}.py and nothing else. The skill declares its own tools "
                 f"(CHIP_TOOLS list + async chip_tool(name, tool_input, *, sender, tier, "
                 f"session)); read skills/skill_loader.py for the contract. Do not edit any "
                 f"existing file.")
    else:
        scope = (f"TRACK: repair — one problem. You may change only: {allowed or ['*']}. "
                 f"Never touch: {PROTECTED}. Do not modify or delete existing tests; add "
                 f"new ones as tests/test_<topic>.py.")
    acc = spec.get("acceptance") or ""
    if spec.get("acceptance_cmd"):
        acc += f"\nThe check that will run (\"I\" is Chip): {_check_words(spec['acceptance_cmd'])}"
    cont = ""
    if spec.get("continue_of"):
        prev = fix_index.get(spec["continue_of"]) or {}
        cont = (f"CONTINUING {spec['continue_of']} in the same session.\n" if resumed else
                f"CONTINUING {spec['continue_of']}; its session is gone. Its order was: {prev.get('description')}\n"
                f"What it reported: {prev.get('summary') or 'nothing'}\n")
    return (f"{HOUSE_RULES}\n\n"
            f"Follow the checklist in .claude/skills/ship-a-fix/SKILL.md.\n"
            f"{scope}\n"
            f"After you finish, a gate script checks scope and protected files, runs every test "
            f"on a fresh copy, applies the commit, restarts Chip, checks it live and decides the status. "
            f"You do not decide it.\n\n"
            f"YOUR FIX ID IS {fix_id}. Register each phase as you start it:\n"
            f"  {WORKSPACE}/venv/bin/python3 {WORKSPACE}/skills/fix_index.py "
            f"--phase {fix_id} \"Phase N started: <what>\"\n\n"
            f"{cont}ORDER (from {spec['requested_by']}):\n{spec['description']}\n\n"
            + (f"ACCEPTANCE (how it will be checked live):\n{acc}\n\n" if acc else "")
            + f"RECENT coordinator.log TAIL:\n{spec['log_tail'] or '(none)'}")


def _sessions_dir():
    return os.path.join(HEAL_LOG_DIR, "sessions")


def _session_file(box, session):
    """Where Claude Code keeps this session, seen from out here."""
    return os.path.join(box.home, "projects", heal_box.slug(WORKSPACE), f"{session}.jsonl")


def _session_for(spec, box):
    """(session id, resume?). A box's home starts empty; the one session being continued is put back into it."""
    import uuid
    if spec.get("continue_of"):
        sid = str((fix_index.get(spec["continue_of"]) or {}).get("session_id") or "")
        kept = os.path.join(_sessions_dir(), f"{sid}.jsonl")
        if sid and os.path.isfile(kept):
            os.makedirs(os.path.dirname(_session_file(box, sid)), exist_ok=True)
            shutil.copyfile(kept, _session_file(box, sid))
            return sid, True
    return str(uuid.uuid4()), False


def _keep_session(box, session):
    """Copy the session out for a later 'continue' and drop the ones past SESSION_DAYS."""
    try:
        d = _sessions_dir()
        os.makedirs(d, mode=0o700, exist_ok=True)
        rel = os.path.relpath(_session_file(box, session), box.home)
        if os.path.realpath(os.path.dirname(_session_file(box, session))) == os.path.join(
                os.path.realpath(box.home), os.path.dirname(rel)):          # no link on the way there
            data = heal_box.read_out(box.home, rel, 200 * 1024 * 1024)
            if data:
                with open(os.path.join(d, f"{session}.jsonl"), "wb") as f:
                    f.write(data)
        old = datetime.now().timestamp() - SESSION_DAYS * 86400
        for f in os.scandir(d):
            if f.is_file(follow_symlinks=False) and f.stat().st_mtime < old:
                os.remove(f.path)
    except Exception as e:
        print(f"self_heal: session not kept: {type(e).__name__}: {e}")


def _heal_settings():
    """What a heal takes from the admin's own Claude Code settings: transcript age and effort, nothing else. The
    rules for interactive sessions (sandbox, ask prompts) don't reach a heal, which has nobody to answer a prompt."""
    try:
        with open(os.path.expanduser("~/.claude/settings.json")) as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    return {k: s[k] for k in ("cleanupPeriodDays", "modelSettings") if k in s}


def _run_claude(prompt, session, resume, budget, log_path, box, fix_id):
    """Run Claude Code headless in the box, streaming its events into a readable log and its phase lines into the fix
    index. Returns (returncode, cost_usd, final_result_text)."""
    import threading
    args = [CLAUDE_BIN, "-p", prompt, "--model", HEAL_MODEL,
            "--dangerously-skip-permissions", "--output-format", "stream-json", "--verbose",
            "--max-budget-usd", str(budget),
            "--setting-sources", "project", "--settings", json.dumps(_heal_settings())]
    args += ["--resume", session] if resume else ["--session-id", session]
    cost, result, seen = 0.0, "", 0

    def phases():
        nonlocal seen
        lines = (heal_box.read_out(box.out, "phases", 100_000) or b"").decode(errors="replace").splitlines()
        for ln in lines[seen:seen + 40]:
            fix_index.record_phase(fix_id, ln.strip()[:300])
        seen = max(seen, len(lines))
    # a second go in the same box: its first go's lines are already recorded
    seen = (heal_box.read_out(box.out, "phases", 100_000) or b"").count(b"\n")
    proxy = box.way_out()
    with open(log_path, "a") as lf:
        lf.write(f"[Claude Code {_claude_version()} · {CLAUDE_BIN}]\n"); lf.flush()
        proc = subprocess.Popen(box.argv(args, healer=True), cwd=WORKSPACE, env=_clean_env(), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        killer = threading.Timer(TIMEOUT_SECS, proc.kill)
        killer.start()
        try:
            for line in proc.stdout:
                phases()
                try:
                    ev = json.loads(line)
                except Exception:
                    lf.write(line); lf.flush()
                    continue
                t = ev.get("type")
                if t == "assistant":
                    for b in ev.get("message", {}).get("content", []):
                        if b.get("type") == "text" and b.get("text", "").strip():
                            lf.write(b["text"].rstrip() + "\n")
                        elif b.get("type") == "tool_use":
                            lf.write(f"→ {b.get('name')}: {json.dumps(b.get('input'))[:240]}\n")
                elif t == "result":
                    cost = float(ev.get("total_cost_usd") or 0)
                    result = str(ev.get("result") or "")
                    lf.write(f"\n[session {ev.get('session_id')} · ${cost:.2f} · "
                             f"{ev.get('num_turns')} turns · {ev.get('subtype')}]\n")
                lf.flush()
            proc.wait()
        finally:
            killer.cancel()
            proxy.close()
            phases()
        if proxy.refused:
            lf.write(f"[the box refused: {', '.join(sorted(set(proxy.refused))[:12])}]\n")
        if proc.returncode and proc.returncode < 0:
            lf.write(f"\n[killed after {TIMEOUT_SECS // 60} min]\n")
    return proc.returncode, cost, result


def _run_gate(fix_id, start_head, track, allowed, spec, log_path, head, dirty=""):
    """Run fix_gate.py AS IT WAS AT THE STARTING COMMIT, so the healer cannot
    weaken the check it is judged by."""
    gate_src = None
    if start_head:
        code = subprocess.run(["git", "-C", WORKSPACE, "show", f"{start_head}:skills/fix_gate.py"],
                              capture_output=True, text=True)
        if code.returncode == 0:
            gate_src = code.stdout
    if gate_src is None:
        gate_src = open(os.path.join(WORKSPACE, "skills", "fix_gate.py")).read()
    gate_path = os.path.join(HEAL_LOG_DIR, f".gate_{fix_id}.py")
    open(gate_path, "w").write(gate_src)
    args = [sys.executable, gate_path, "--root", WORKSPACE,
            "--start", start_head or "HEAD", "--head", head, "--track", track, "--dirty", dirty[:400],
            "--box-dir", os.path.join(HEAL_LOG_DIR, f"box_{fix_id}_tests"),
            "--allowed", json.dumps(allowed or [])] + list(GATE_FLAGS)
    if spec.get("skill_name"):
        args += ["--skill", spec["skill_name"]]
    if spec.get("acceptance_cmd"):
        args += ["--acceptance", spec["acceptance_cmd"]]
    before = _git_head(full=True)
    try:
        r = subprocess.run(args, cwd=WORKSPACE, capture_output=True, text=True, timeout=4500)
        out = (r.stdout or "").strip().splitlines()
        gate = json.loads(out[-1]) if out else {"status": "failed", "reason": "gate printed nothing", "checks": []}
    except Exception as e:
        gate = {"status": "failed", "reason": f"gate did not run: {type(e).__name__}: {e}",
                "checks": []}
    if "landed" not in gate and gate["status"] == "failed" and before:
        # a gate that died after landing can't say so: the live commit does
        now = _git_head(full=True)
        if now and now != before and heal_box.git(WORKSPACE, "merge-base", "--is-ancestor", head, now)[0] == 0:
            gate.update(landed=now, before=before)
    try:
        with open(log_path, "a") as lf:
            lf.write(f"\nGATE: {gate.get('status')} — {gate.get('reason', '')}\n")
            for c in gate.get("checks", []):
                lf.write(f"  {'✓' if c['ok'] else '✗'} {c['check']}: {c['detail'][:300]}\n")
    except Exception:
        pass
    return gate


def rollback(landed, before, fix_id, root=None):
    """Undo a repair that went live and then failed: a new commit that takes it back out, never a reset. Nothing the
    admin has unsaved in the live folder is touched. Returns a one-clause description of what was done."""
    root = root or WORKSPACE
    now = heal_box.git(root, "rev-parse", "HEAD")[1]
    if heal_box.git(root, "merge-base", "--is-ancestor", landed, now)[0]:
        return "history was rewritten, so nothing was undone automatically — needs a look"
    back = heal_box.combine(root, landed, now, before, f"Revert {fix_id}: it failed the checks after going live")
    if not back:
        return "later work builds on it, so nothing was undone automatically — needs a look"
    code, _out = heal_box.git(root, "-c", "core.hooksPath=/dev/null", "merge", "--ff-only", "-q", back)
    return ("taken back out of the live code" if code == 0 else
            "unsaved edits in the live folder are in the way, so it was not undone — needs a look")


def _note_state(line):
    """Heal Rule 2. The healer's own paragraph once its repair is live, or the runner's line when one had to be undone."""
    p = heal_box.state_note(WORKSPACE)
    try:
        with open(p, "a") as f:
            f.write(f"\n- {datetime.now():%Y-%m-%d %H:%M} (heal runner) {line}\n")
    except Exception as e:
        print(f"self_heal: could not note state: {e}")


def _finish_job(fix_id, spec, track, gate, cost, result_text, log_path, iterations, note="", state_para=""):
    """The single terminus for a heal: the gate's status (never the healer's
    own), rollback or switch-off on failure, one result line through the
    outbox, then the next queued job."""
    status = (gate or {}).get("status") or "failed"
    reason = (gate or {}).get("reason") or note or "no gate result"
    what = _parse_result(result_text)[0]
    if not what:
        what = _first_sentence(result_text) or "no summary given"
    # what is live, not what the healer calls its commit: a merge has its own name
    landed = (gate or {}).get("landed") or ""
    commit = landed[:7]
    undo = ""
    if status == "failed" and (gate or {}).get("nothing_changed"):
        undo, final_status = "nothing to undo", "failed"
    elif status == "failed" and not landed:
        kept = heal_box.git(WORKSPACE, "rev-parse", "-q", "--verify", f"refs/heals/{fix_id}")[0] == 0
        undo = "it never touched the live code" + ("; its work is kept, so it can be continued" if kept else "")
        final_status = "failed"
    elif status == "failed":
        undo, final_status = rollback(landed, gate["before"], fix_id), "failed"
        try:
            if RESTART_AFTER_ROLLBACK:
                subprocess.run([f"{WORKSPACE}/venv/bin/python3",
                                f"{WORKSPACE}/skills/safe_restart.py"], timeout=900)
        except Exception as e:
            undo += f"; restart after the undo failed: {e}"
        _note_state(f"{fix_id} ({track}) went live and then failed ({reason}); {undo}.")
    else:
        final_status = status
        if landed:
            heal_box.git(WORKSPACE, "update-ref", "-d", f"refs/heals/{fix_id}")       # it's in the live history now
            try:
                from skills.secrets_mask import mask_text
                para = mask_text(" ".join(state_para.split()))[:2500]
            except Exception:
                para = ""
            _note_state(f"{fix_id} ({track}, {landed[:7]}, {final_status}): {para or what}")
    try:
        svc = subprocess.check_output(["systemctl", "is-active", "chip"], text=True,
                                      timeout=10).strip()
    except Exception:
        svc = "unknown"
    fix_index.set_fields(fix_id, gate_status=final_status,
                         gate_report=json.dumps(gate or {})[:20000],
                         cost_usd=round(cost, 4), iterations=iterations,
                         summary=what[:500])
    fix_index.set_status(fix_id, final_status if final_status in ("failed", "no change") else "done",
                         note=reason[:300], log_path=os.path.basename(log_path))
    try:
        open(log_path, "a").write(f"\nFINAL: {final_status} — {reason}"
                                  + (f" — {undo}" if undo else "") + f" — ${cost:.2f}\n")
    except Exception:
        pass

    if final_status == "failed":
        try:
            phases = json.loads((fix_index.get(fix_id) or {}).get("phases") or "[]")
        except Exception:
            phases = []
        last = phases[-1]["note"] if phases else "no phase registered"
        text = (f"{fix_id} failed: {what} The gate stopped it ({reason}); {undo}. "
                f"Last phase: {last}. Details: 'fix: status {fix_id}'.")
    elif final_status == "no change":
        text = (f"{fix_id}: no change. The healer changed no file: {what} "
                f"Details: 'fix: status {fix_id}'.")
    else:
        text = (f"{fix_id} done: {what} Status: {final_status}. Commit: {commit or 'none'}."
                + ("" if svc == "active" else f" chip.service is {svc}.")
                + f" Details: 'fix: status {fix_id}'.")
    run_cap = _cap("HEAL_RUN_CAP_USD", PER_RUN_CAP_USD)
    if cost > run_cap + 0.01:
        # Claude Code checks --max-budget-usd between turns, so one long turn can
        # run past it (18 Dec 2026: FIX-0023, $8.38 on a $6 budget). Said, not hidden.
        text += f" It cost ${cost:.2f}, past its ${run_cap:.2f} budget."
    try:
        from skills import outbox
        # The result goes to Chip as a turn (coordinator.drain_outbox), with
        # what Chip said it would do once this landed — so the next step runs
        # without the admin having to prompt for it.
        if outbox.notify("heal_result", text, urgent=True, source="self_heal",
                         fix_id=fix_id, status=final_status, commit=commit,
                         cost=round(cost, 2), owner=spec.get("requested_by"),
                         followup=(spec.get("followup") or "")) == "failed":
            _signal_send(f"[Chip] {text}")
    except Exception as e:
        print(f"self_heal: outbox failed ({e}) — sending directly")
        _signal_send(f"[Chip] {text}")

    # Serialized execution: hand off to whatever was approved while we ran.
    try:
        if fix_index.pending_approved() and not fix_index.running():
            ok, detail = _launch_unit()
            nxt = fix_index.pending_approved()[0]
            from skills import outbox
            outbox.notify("heal_queue",
                          f"Started queued heal {nxt}." if ok else
                          f"Queued heal {nxt} failed to launch: {detail}",
                          urgent=not ok, source="self_heal")
    except Exception as e:
        print(f"self_heal: could not chain next job: {e}")


def _git_head(full=False):
    try:
        return subprocess.check_output(["git", "-C", WORKSPACE, "rev-parse",
                                        *([] if full else ["--short"]), "HEAD"],
                                       text=True, timeout=10).strip()
    except Exception:
        return None


def _parse_result(output):
    """The healer's last 'RESULT: ... | STATUS: ... | COMMIT: ...' line."""
    import re as _re
    for line in reversed((output or "").splitlines()):
        if line.strip().upper().startswith("RESULT:"):
            parts = {k.strip().upper(): v.strip() for k, v in
                     (p.split(":", 1) for p in line.split("|") if ":" in p)}
            status = parts.get("STATUS", "").lower()
            status = next((w for w in ("verified live", "built, not verified", "failed")
                           if w in status), "")
            commit = parts.get("COMMIT", "")
            commit = "" if commit.lower() in ("", "none", "n/a") else commit[:12]
            what = parts.get("RESULT", "").rstrip(".") + "."
            return what, status, commit
    return "", "", ""


def _first_sentence(output):
    text = " ".join((output or "").split())
    if not text:
        return ""
    end = text.find(". ")
    return (text[:end + 1] if 0 < end < 220 else text[:200] + "…")


if __name__ == "__main__":
    if "--run" in sys.argv:
        sys.exit(run_job())
    print(status())
