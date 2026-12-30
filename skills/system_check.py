"""
skills/system_check.py — is the system whole? (15 Dec 2026)
==========================================================
A partial upgrade can install half of a package set (one library newer than the program
that loads it) and break it until the next upgrade, and any package can do that, so the
checks cover the whole system. Code only, no model. Two kinds of check:

  system-wide, any package:
    held back (apt list --upgradable), split sets (a binary left at an older source
    version while a sibling from the same source is newer AND an apt candidate at the
    newer version exists: +b1 rebuilds, binaries a newer source dropped and +rpt
    builds have no such candidate), dpkg --audit, failed units, reboot needed (the
    newest /lib/modules of the running flavour is not uname -r), old libraries still
    mapped by ANY process of Chip's units (Chromium is a child of chip-browser), disk.

  essential components: each one exercised, not just installed (ESSENTIAL below).

    venv/bin/python3 skills/system_check.py            # every check, one line each
    venv/bin/python3 skills/system_check.py --json
    venv/bin/python3 skills/system_check.py --daily    # job system_check, 07:00

--daily compares with data/logs/system/state.json and sends ONE outbox message when an
upgrade report (scripts/apt_upgrade.py) is waiting or a check newly fails or recovers;
otherwise one routine digest line. A failure is not re-sent every day.
"""
import glob
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from chip_config import WORKSPACE  # noqa: E402

SYSTEM_DIR = os.getenv("CHIP_SYSTEM_DIR") or f"{WORKSPACE}/data/logs/system"
STATE_PATH = os.path.join(SYSTEM_DIR, "state.json")
VENV_PY = f"{WORKSPACE}/venv/bin/python3"
CHIP_UNITS = ["chip", "chip-browser", "signal-cli-daemon", "pdf_watcher"]   # all run as the service user
ACTIVE_UNITS = CHIP_UNITS + ["ollama", "docker", "tailscaled"]
SIGNAL_SOCKET = "/run/signal-cli/signal.sock"
BROWSER_SOCKET = "/run/chip/browser.sock"
BROWSER_DROPIN = "/etc/systemd/system/chip-browser.service.d/harden.conf"
ROOT_FREE_MIN = 2 * 1024 ** 3
BOOT_FREE_MIN = 100 * 1024 ** 2
SPLIT_PREFIX = "split set: "
VENV_MODULES = ["anthropic", "numpy", "yfinance", "playwright", "fpdf", "pypdf", "PIL",
                "xlsxwriter", "docling", "sqlite3"]


def sh(cmd, timeout=60, **kw):
    """(returncode, stdout+stderr). Never raises; a timeout is rc 124."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s"
    except Exception as e:
        return 127, f"{type(e).__name__}: {e}"


def result(name, ok, line, kind="component"):
    return {"name": name, "ok": bool(ok), "line": str(line).strip()[:300], "kind": kind}


# ─── system-wide ──────────────────────────────────────────────────────────────

def held_back(run=sh):
    """Package names apt could upgrade but hasn't (after an upgrade: held back)."""
    rc, out = run(["apt", "list", "--upgradable"], timeout=60)
    return sorted({ln.split("/", 1)[0] for ln in out.splitlines() if "/" in ln and "[upgradable" in ln})


def version_lt(a, b, run=sh):
    rc, _ = run(["dpkg", "--compare-versions", a, "lt", b], timeout=10)
    return rc == 0


def installed(run=sh):
    """{package: (version, source, source_version)} for installed packages."""
    rc, out = run(["dpkg-query", "-W", "-f", "${Package}\t${Version}\t${source:Package}\t"
                   "${source:Version}\t${db:Status-Abbrev}\n"], timeout=60)
    pkgs = {}
    for ln in out.splitlines():
        p = ln.split("\t")
        if len(p) >= 5 and p[4].startswith("ii") and p[1]:
            pkgs[p[0].split(":")[0]] = (p[1], p[2] or p[0], p[3] or p[1])
    return pkgs


def candidates(names, run=sh):
    """{package: candidate version} from one apt-cache policy call."""
    if not names:
        return {}
    rc, out = run(["apt-cache", "policy"] + sorted(names), timeout=120)
    cand, cur = {}, None
    for ln in out.splitlines():
        m = re.match(r"^(\S+?)(?::\w+)?:$", ln)
        if m:
            cur = m.group(1)
            continue
        m = re.match(r"^\s+Candidate:\s+(\S+)", ln)
        if m and cur:
            cand[cur] = m.group(1)
    return cand


def split_sets(pkgs=None, run=sh):
    """Binaries left behind their own source:
    [(package, installed, candidate, sibling, sibling_version, source)].
    A binary counts only if a sibling from the same source is at a NEWER source version and
    apt offers this binary at (or past) that version."""
    pkgs = installed(run) if pkgs is None else pkgs
    by_src = {}
    for name, (ver, src, sver) in pkgs.items():
        by_src.setdefault(src, []).append((name, ver, sver))
    lagging = []
    for src, rows in by_src.items():
        svers = sorted({r[2] for r in rows})
        if len(svers) < 2:
            continue
        newest = svers[0]
        for v in svers[1:]:
            if version_lt(newest, v, run):
                newest = v
        sib = next(r for r in rows if r[2] == newest)
        for name, ver, sver in rows:
            if sver != newest and version_lt(sver, newest, run):
                lagging.append((name, ver, sib[0], newest, src))
    cand = candidates([x[0] for x in lagging], run)
    out = []
    for name, ver, sib, newest, src in lagging:
        c = cand.get(name)
        if c and c not in ("(none)", ver) and not version_lt(c, newest, run):
            out.append((name, ver, c, sib, newest, src))
    return out


def dpkg_audit(run=sh):
    rc, out = run(["dpkg", "--audit"], timeout=60)
    return out.strip()


def failed_units(run=sh):
    rc, out = run(["systemctl", "--failed", "--no-legend", "--plain"], timeout=20)
    return [ln.split()[0] for ln in out.splitlines() if ln.strip()]


def _kver(name):
    m = re.match(r"(\d+(?:\.\d+)*)", name)
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def reboot_needed(modules_dir="/lib/modules", running=None):
    """(needed, newest, running): the newest installed kernel of the running flavour
    (the part after '+', e.g. rpt-rpi-2712) is not the one running."""
    running = running or os.uname().release
    flavour = running.split("+", 1)[1] if "+" in running else ""
    try:
        names = [n for n in os.listdir(modules_dir)
                 if os.path.isdir(os.path.join(modules_dir, n))
                 and (n.split("+", 1)[1] if "+" in n else "") == flavour]
    except OSError:
        return False, running, running
    newest = max(names, key=_kver) if names else running
    return newest != running and _kver(newest) > _kver(running), newest, running


def kernel_count(modules_dir="/lib/modules", running=None):
    running = running or os.uname().release
    flavour = running.split("+", 1)[1] if "+" in running else ""
    try:
        return len([n for n in os.listdir(modules_dir) if (n.split("+", 1)[1] if "+" in n else "") == flavour])
    except OSError:
        return 0


def unit_pids(unit, run=sh, cgroup_root="/sys/fs/cgroup"):
    """Every pid in the unit's cgroup, children included."""
    rc, cg = run(["systemctl", "show", "-p", "ControlGroup", "--value", unit], timeout=10)
    cg = cg.strip()
    if rc != 0 or not cg:
        return []
    try:
        with open(os.path.join(cgroup_root, cg.lstrip("/"), "cgroup.procs")) as f:
            return [int(x) for x in f.read().split() if x.strip().isdigit()]
    except OSError:
        return []


def ask_browser(op, path=None, timeout=20):
    """One request to chip-browser's socket. Never raises: {"ok": False, "error": ...}."""
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(path or BROWSER_SOCKET)
        s.sendall((json.dumps({"op": op}) + "\n").encode())
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        s.close()
        return json.loads(buf.split(b"\n")[0] or b"{}")
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def deleted_libs(units=CHIP_UNITS, run=sh, proc="/proc", pids_of=None):
    """{unit: sorted files under /usr mapped but deleted on disk} (an upgrade replaced them)."""
    pids_of = pids_of or (lambda u: unit_pids(u, run))
    out = {}
    for u in units:
        files, denied = set(), False
        for pid in pids_of(u):
            try:
                with open(os.path.join(proc, str(pid), "maps")) as f:
                    for ln in f:
                        if ln.rstrip().endswith("(deleted)"):
                            path = ln.split(None, 5)[-1].rsplit(" (deleted)", 1)[0].strip()
                            if path.startswith("/usr/"):
                                files.add(path)
            except PermissionError:
                denied = True
            except OSError:
                continue
        if denied and u == "chip-browser":       # its own user namespace (29 Dec 2026): only it can read its maps
            r = ask_browser("isolation")
            files |= set(r.get("old_libraries", [])) if r.get("ok") else {"(couldn't ask the browser service)"}
        if files:
            out[u] = sorted(files)
    return out


def disk():
    """(ok, line): free space on / and /boot/firmware above their floors, kernels installed."""
    parts = []
    ok = True
    for path, floor in (("/", ROOT_FREE_MIN), ("/boot/firmware", BOOT_FREE_MIN)):
        try:
            u = shutil.disk_usage(path)
        except OSError:
            continue
        free = u.free
        ok = ok and free >= floor
        parts.append(f"{path} {free / 1024 ** 3:.1f} GB free ({100 * u.used // u.total}% used)")
    parts.append(f"{kernel_count()} kernels installed (old ones are never removed for you)")
    return ok, "; ".join(parts)


# ─── essential components ─────────────────────────────────────────────────────

def _tiny_pdf(path):
    from fpdf import FPDF
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("helvetica", size=12)
    pdf.cell(0, 10, "chip system check")
    pdf.output(path)


def check_libreoffice():
    from skills import documents
    d = tempfile.mkdtemp(prefix="chip_syscheck_lo_")
    try:
        src = os.path.join(d, "check.txt")
        open(src, "w").write("chip system check\n")
        out = documents.soffice_convert(src, "pdf", d, timeout=120)
        ok = bool(out) and os.path.exists(out) and os.path.getsize(out) > 500
        return result("LibreOffice", ok, "converts a text file to PDF" if ok else f"no PDF: {out}")
    except Exception as e:
        return result("LibreOffice", False, f"convert failed: {e}")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def check_poppler(run=sh):
    d = tempfile.mkdtemp(prefix="chip_syscheck_pdf_")
    try:
        pdf = os.path.join(d, "c.pdf")
        _tiny_pdf(pdf)
        rc1, o1 = run(["pdfinfo", pdf], timeout=30)
        rc2, o2 = run(["pdftotext", pdf, "-"], timeout=30)
        rc3, o3 = run(["pdftoppm", "-r", "30", "-png", "-singlefile", pdf, os.path.join(d, "p")], timeout=60)
        ok = rc1 == 0 and "Pages:" in o1 and rc2 == 0 and "system check" in o2 and rc3 == 0 \
            and os.path.exists(os.path.join(d, "p.png"))
        return result("poppler", ok, "pdfinfo, pdftotext, pdftoppm" if ok else
                      f"pdfinfo rc {rc1}, pdftotext rc {rc2}, pdftoppm rc {rc3}: {(o1 + o2 + o3)[-160:]}")
    except Exception as e:
        return result("poppler", False, f"{type(e).__name__}: {e}")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def check_chromium(run=sh):
    d = tempfile.mkdtemp(prefix="chip_syscheck_chromium_")
    try:
        rc, out = run(["chromium", "--headless=new", "--disable-gpu", "--no-first-run",
                       "--disable-background-networking", "--disable-component-update", "--disable-sync",
                       f"--user-data-dir={d}", "--dump-dom", "data:text/html,<p>chip-check-ok</p>"], timeout=90)
        rca, act = run(["systemctl", "is-active", "chip-browser"], timeout=10)
        ok = "chip-check-ok" in out and act.strip() == "active"
        return result("Chromium", ok, "renders a page headless; chip-browser active" if ok else
                      f"render {'ok' if 'chip-check-ok' in out else 'FAILED (' + out.strip()[-120:] + ')'}; "
                      f"chip-browser {act.strip()}")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def check_browser_isolation(dropin=None, ask=ask_browser):
    """What the browser unit can reach, tested by the unit itself at this moment (skills/browser_service.isolation)."""
    name = "Browser isolation"
    if not os.path.exists(dropin or BROWSER_DROPIN):
        return result(name, True, "the unit's isolation settings aren't installed yet")
    r = ask("isolation")
    if not r.get("ok"):
        return result(name, False, f"the browser service didn't answer: {r.get('error', '?')} (needs a restart?)")
    bad = (["it can reach " + ", ".join(r["reachable"])] if r.get("reachable") else []) + list(r.get("unsandboxed", []))
    return result(name, not bad, "; ".join(bad) or "no records, keys, sockets or other processes in reach; pages sandboxed")


def check_repair_box():
    """Repairs run in it or not at all (skills/heal_box.py)."""
    from skills import heal_box
    ok, detail = heal_box.self_test()
    return result("Repair box", ok, detail)


def check_signal_cli(run=sh):
    rc, out = run(["/usr/local/bin/signal-cli", "--version"], timeout=90)
    jvm_ok = rc == 0 and "signal-cli" in out
    daemon_ok, ver = False, ""
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(15)
        s.connect(SIGNAL_SOCKET)
        s.sendall(b'{"jsonrpc":"2.0","method":"version","id":"syscheck"}\n')
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        s.close()
        r = json.loads(buf.split(b"\n")[0] or b"{}")
        daemon_ok = "result" in r
        ver = str((r.get("result") or {}).get("version", ""))
    except Exception as e:
        ver = f"socket: {e}"
    ok = jvm_ok and daemon_ok
    return result("Java + signal-cli", ok, f"{out.strip().splitlines()[0] if jvm_ok else 'signal-cli --version FAILED'}; "
                  f"daemon {'answers ' + ver if daemon_ok else 'NOT answering (' + ver + ')'}")


def check_ffmpeg(run=sh):
    d = tempfile.mkdtemp(prefix="chip_syscheck_ff_")
    try:
        wav = os.path.join(d, "t.wav")
        rc, out = run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                       "sine=frequency=440:duration=0.2", "-y", wav], timeout=60)
        ok = rc == 0 and os.path.exists(wav) and os.path.getsize(wav) > 1000
        return result("ffmpeg", ok, "encodes a test tone" if ok else f"rc {rc}: {out[-160:]}")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def check_display_stack(run=sh):
    """Take the wheel's pieces: Xvfb starts on a spare display; x11vnc and websockify run."""
    xvfb_ok, note = False, ""
    disp = next((n for n in range(97, 110) if not os.path.exists(f"/tmp/.X11-unix/X{n}")
                 and not os.path.exists(f"/tmp/.X{n}-lock")), None)
    if disp is None:
        note = "no spare display"
    else:
        try:
            p = subprocess.Popen(["Xvfb", f":{disp}", "-screen", "0", "64x64x16", "-nolisten", "tcp"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            time.sleep(1.5)
            xvfb_ok = p.poll() is None
            if not xvfb_ok:
                note = (p.stderr.read() or b"").decode(errors="replace")[-120:]
            p.terminate()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        except Exception as e:
            note = str(e)
    rc1, o1 = run(["x11vnc", "-version"], timeout=20)
    rc2, o2 = run(["websockify", "--help"], timeout=20)
    ok = xvfb_ok and rc1 == 0 and rc2 == 0
    return result("Xvfb, x11vnc, websockify", ok, "all three start" if ok else
                  f"Xvfb {'ok' if xvfb_ok else 'FAILED ' + note}; x11vnc rc {rc1}; websockify rc {rc2}")


def check_docker_pihole(run=sh):
    rc, out = run(["docker", "ps", "--format", "{{.Names}}"], timeout=30)
    names = set(out.split())
    missing = [n for n in ("pihole", "dns-relay") if n not in names]
    rc2, ans = run(["docker", "exec", "pihole", "dig", "+short", "+time=5", "+tries=1", "debian.org",
                    "@127.0.0.1"], timeout=30)
    resolves = rc2 == 0 and bool(re.search(r"\d+\.\d+\.\d+\.\d+", ans))
    ok = rc == 0 and not missing and resolves
    return result("Docker + Pi-hole", ok, "pihole and dns-relay running; a name resolves" if ok else
                  f"docker rc {rc}; missing {missing or 'none'}; resolve {'ok' if resolves else 'FAILED'}")


def check_tailscale(run=sh):
    rc, out = run(["tailscale", "status", "--json"], timeout=30)
    try:
        state = json.loads(out).get("BackendState")
    except Exception:
        state = f"unreadable (rc {rc})"
    return result("Tailscale", state == "Running", f"backend {state}")


def check_ollama():
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=15) as r:
            tags = json.loads(r.read())
        names = [m.get("name", "") for m in tags.get("models", [])]
        ok = any(n.startswith("nomic-embed-text") for n in names)
        return result("Ollama", ok, "lists nomic-embed-text" if ok else f"models: {names[:5]}")
    except Exception as e:
        return result("Ollama", False, f"API: {e}")


def check_venv(run=sh):
    code = ("import importlib,sys\nbad=[]\nfor m in %r:\n    try: importlib.import_module(m)\n"
            "    except Exception as e: bad.append(f'{m}: {type(e).__name__}: {e}'[:120])\n"
            "print('BAD:'+' | '.join(bad) if bad else 'OK')\n") % VENV_MODULES
    rc, out = run([VENV_PY, "-c", code], timeout=240)
    ok = rc == 0 and out.strip().endswith("OK")
    return result("Python venv", ok, f"{len(VENV_MODULES)} modules import" if ok else out.strip()[-250:])


def check_clis(run=sh):
    bad = []
    for cmd in (["git", "--version"], ["curl", "--version"], ["sqlite3", "--version"]):
        rc, _ = run(cmd, timeout=20)
        if rc != 0:
            bad.append(cmd[0])
    return result("git, curl, sqlite3", not bad, "each runs" if not bad else f"failed: {', '.join(bad)}")


def check_raid(mdstat="/proc/mdstat"):
    try:
        text = open(mdstat).read()
    except OSError:
        return result("RAID", True, "no /proc/mdstat (no software RAID)")
    degraded = re.findall(r"\[[U_]*_[U_]*\]", text)
    arrays = re.findall(r"^(md\d+) : (\w+)", text, re.M)
    ok = not degraded and all(s == "active" for _, s in arrays)
    return result("RAID", ok, ", ".join(f"{a} {s}" for a, s in arrays) + ("" if ok else f" DEGRADED {degraded}"))


def check_units(run=sh):
    rc, out = run(["systemctl", "is-active"] + ACTIVE_UNITS, timeout=20)
    states = out.split()
    down = [u for u, s in zip(ACTIVE_UNITS, states) if s != "active"]
    return result("Chip's units", not down and len(states) == len(ACTIVE_UNITS),
                  "all active" if not down else f"not active: {', '.join(down)}")


def check_disk():
    ok, line = disk()
    return result("Disk", ok, line)


# Owner-only paths (29 Dec 2026): the nightly backups, Chip's logs (who/when/route; the heal logs keep work orders)
# and the work/web logs. A group- or world-readable file here is a failure.
PRIVATE_GLOBS = ["syncthing/running_backups", "syncthing/running_backups/*", "coordinator.log*", "*.log",
                 "data/patches", "data/patches/**", "data/logs", "data/logs/**", "data/worklog", "data/worklog/*",
                 "data/weblog", "data/weblog/*", "backups"]
PRIVATE_SKIP = {"data/logs/nomic_embed.log.1"}   # root-owned leftover from June; the admin's to remove


def check_private_files(root=None):
    root = root or os.environ.get("CHIP_WORKSPACE") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    loose = []
    for g in PRIVATE_GLOBS:
        for p in glob.glob(os.path.join(root, g), recursive=True):
            rel = os.path.relpath(p, root)
            if rel in PRIVATE_SKIP:
                continue
            try:
                if os.stat(p).st_mode & 0o044:
                    loose.append(rel)
            except OSError:
                pass
    loose = sorted(set(loose))
    return result("Private files", not loose,
                  "backups and logs owner-only" if not loose else
                  f"{len(loose)} readable by others: {', '.join(loose[:5])}")


ESSENTIAL = [  # (name, check) — each exercises the component, not just its package
    ("LibreOffice", check_libreoffice),
    ("poppler", check_poppler),
    ("Chromium", check_chromium),
    ("Browser isolation", check_browser_isolation),
    ("Repair box", check_repair_box),
    ("Java + signal-cli", check_signal_cli),
    ("ffmpeg", check_ffmpeg),
    ("Xvfb, x11vnc, websockify", check_display_stack),
    ("Docker + Pi-hole", check_docker_pihole),
    ("Tailscale", check_tailscale),
    ("Ollama", check_ollama),
    ("Python venv", check_venv),
    ("git, curl, sqlite3", check_clis),
    ("RAID", check_raid),
    ("Disk", check_disk),
    ("Chip's units", check_units),
    ("Private files", check_private_files),
]


def system_wide(run=sh):
    """The system-wide checks as results (pass/fail) plus info (never a failure)."""
    out = []
    audit = dpkg_audit(run)
    out.append(result("dpkg", not audit, "nothing half-configured" if not audit else audit[:250], "system"))
    # One result PER SOURCE (15 Dec 2026): a split that stays (camera libraries kept back for
    # weeks) must not hide the next one, which is then "newly failing" by its own name.
    by_src = {}
    for p, v, c, sib, sv, src in split_sets(run=run):
        by_src.setdefault(src, []).append(f"{p} {v} (apt has {c}; {sib} is at {sv})")
    if not by_src:
        out.append(result("split package sets", True, "none", "system"))
    for src in sorted(by_src):
        rows = by_src[src]
        out.append(result(f"{SPLIT_PREFIX}{src}", False,
                          "; ".join(rows[:3]) + (f" (+{len(rows) - 3} more)" if len(rows) > 3 else ""), "system"))
    failed = failed_units(run)
    out.append(result("failed units", not failed, "none" if not failed else ", ".join(failed), "system"))
    return out


def info(run=sh):
    """What the report mentions but never counts as broken."""
    need, newest, running = reboot_needed()
    return {"held_back": held_back(run), "reboot_needed": need, "kernel_newest": newest,
            "kernel_running": running, "old_libraries": deleted_libs(run=run)}


def run_all(names=None, run=sh):
    """Every check (or only `names`), in order, as result dicts."""
    out = []
    for r in system_wide(run):
        if names is None or r["name"] in names:
            out.append(r)
    for name, fn in ESSENTIAL:
        if names is not None and name not in names:
            continue
        try:
            out.append(fn())
        except Exception as e:
            out.append(result(name, False, f"check crashed: {type(e).__name__}: {e}"))
    return out


# ─── the daily job ────────────────────────────────────────────────────────────

def _load_state():
    try:
        with open(STATE_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(st):
    os.makedirs(SYSTEM_DIR, exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, STATE_PATH)


def pending_reports():
    out = []
    for p in sorted(glob.glob(os.path.join(SYSTEM_DIR, "upgrade_*.json"))):
        try:
            d = json.load(open(p))
        except Exception:
            continue
        if not d.get("reported"):
            out.append((p, d))
    return out


def upgrade_lines(rep, now_failing):
    """The upgrade part of the 07:00 message."""
    lines = []
    ch = rep.get("changes") or []
    when = rep.get("started", "")[:16].replace("T", " ")
    if rep.get("apt_rc") not in (0, None):
        lines.append(f"Upgrade {when}: apt FAILED (rc {rep.get('apt_rc')}): {rep.get('apt_tail', '')[-200:]}")
    lines.append(f"Upgrade {when}: {len(ch)} package(s) changed"
                 + (": " + ", ".join(f"{c['package']} {c['old'] or 'new'} → {c['new'] or 'removed'}"
                                     for c in ch[:8]) + (f" (+{len(ch) - 8} more)" if len(ch) > 8 else "")
                    if ch else "."))
    broke = rep.get("broken") or []
    still = [b for b in broke if b in now_failing]
    healed = [b for b in broke if b not in now_failing]
    if still:
        lines.append("Broke in the upgrade, still broken: " + "; ".join(still))
    if healed:
        lines.append("Broke in the upgrade, working again now: " + "; ".join(healed))
    if rep.get("recovered_during"):
        lines.append("Failed right after, passed on the re-run: " + ", ".join(rep["recovered_during"]))
    if rep.get("split"):
        lines.append("Split sets left: " + "; ".join(rep["split"][:4]))
    if rep.get("held_back"):
        hb = rep["held_back"]
        lines.append(f"Held back ({len(hb)}): " + ", ".join(hb[:8]) + (" …" if len(hb) > 8 else ""))
    if rep.get("restarted"):
        lines.append("Restarted (old libraries): " + ", ".join(rep["restarted"]))
    if rep.get("skipped_restarts"):
        lines.append("Not restarted: " + "; ".join(rep["skipped_restarts"]))
    if rep.get("reboot_needed"):
        lines.append(f"Reboot needed for kernel {rep.get('kernel_newest')} (running {rep.get('kernel_running')}); "
                     "your call.")
    for rb in (rep.get("rollback") or [])[:3]:
        lines.append(f"Rollback if needed: {rb}")
    return lines


def daily(now=None, checks=None, tell=None):
    """The 07:00 job. Returns the text sent (urgent) or the digest line."""
    now = now or datetime.now()
    if tell is None:
        from skills import outbox
        tell = lambda text, urgent: outbox.notify("system_check", text, urgent=urgent, source="system_check")  # noqa: E731
    res = checks if checks is not None else run_all()
    prev = _load_state().get("results", {})
    cur = {r["name"]: r for r in res}
    failing = {n for n, r in cur.items() if not r["ok"]}
    newly = sorted(n for n in failing if prev.get(n, {}).get("ok", True))
    recovered = sorted(n for n, p in prev.items() if not p.get("ok", True)
                       and (cur.get(n, {}).get("ok") or (n.startswith(SPLIT_PREFIX) and n not in cur)))
    reports = pending_reports()
    lines = []
    for _, rep in reports:
        lines += upgrade_lines(rep, {f"{n}: {cur[n]['line']}" for n in failing} | failing)
    reported_broken = {b.split(":", 1)[0] for _, rep in reports for b in (rep.get("broken") or [])}
    news = [n for n in newly if n not in reported_broken]
    if news:
        lines.append("Newly failing: " + "; ".join(f"{n}: {cur[n]['line']}" for n in news))
    if recovered:
        lines.append("Working again: " + ", ".join(recovered))
    state = {"at": now.isoformat(timespec="seconds"), "results": cur}
    if lines:
        text = "System check (07:00):\n" + "\n".join(lines)
        tell(text, True)
    else:
        text = (f"System check: all {len(res)} checks pass." if not failing else
                f"System check: {len(failing)} still failing (already reported): {', '.join(sorted(failing))}.")
        tell(text, False)
    for p, rep in reports:
        rep["reported"] = now.isoformat(timespec="seconds")
        with open(p, "w") as f:
            json.dump(rep, f, indent=1)
    _save_state(state)
    return text


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--daily" in argv:
        print(daily())
        return 0
    res = run_all()
    inf = info()
    if "--json" in argv:
        print(json.dumps({"results": res, "info": inf}, indent=1))
        return 0
    for r in res:
        print(f"{'ok  ' if r['ok'] else 'FAIL'}  {r['name']}: {r['line']}")
    print(f"info  held back: {len(inf['held_back'])} ({', '.join(inf['held_back'][:6])}"
          f"{' …' if len(inf['held_back']) > 6 else ''})")
    print(f"info  reboot needed: {'yes, ' + inf['kernel_newest'] if inf['reboot_needed'] else 'no'} "
          f"(running {inf['kernel_running']})")
    print(f"info  old libraries still loaded: "
          + (", ".join(f"{u} ({len(f)})" for u, f in inf["old_libraries"].items()) or "none"))
    return 0 if all(r["ok"] for r in res) else 1


if __name__ == "__main__":
    sys.exit(main())
