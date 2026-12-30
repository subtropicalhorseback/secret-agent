#!/usr/bin/env python3
"""
skills/browser_service.py — Chip's live browser (chip-browser.service)
=======================================================================
Built 19 Nov 2026 from the Live Browser Spec (Tab 2, Chip_Audit_2026-11-19.txt).
Design-intent deviations from the draft, each deliberate:

- System Chromium via executable_path, not Playwright's bundle: this Pi runs
  a 16K-page kernel (getconf PAGESIZE → 16384) and the Pi-patched
  /usr/bin/chromium is the build that works there. (The spec itself flagged
  this exact verification.)
- Isolation via systemd hardening instead of a separate chipbrowser user (no
  second Playwright install, no socket permission dance). 29 Dec 2026: an
  allowlist — the unit sees the data disk and /run as empty except this code, the
  venv, its own profiles and /run/chip; no home folder; its own user namespace,
  so /proc/<Chip's pid>/root is no way around it (deploy/chip-browser.service).
  Chromium's own sandbox is on. isolation() re-tests all of it on every ask;
  skills/system_check.py asks daily. This module imports nothing of Chip's: the
  unit can't read config/, and doesn't need to.
- Routing: the whole Pi egresses through Mullvad again (restored this
  morning), so "route=mullvad" is the box default and "route=home" is the
  spec's whole-box fallback (mullvad: off). The browser-only SOCKS route
  proxy is deferred — it needs a second Tailscale node auth from the admin and an
  answer to the Mullvad device-limit question. Profiles stay split per route
  (mullvad/ vs direct/) exactly as specced, so cookies never link the two.

Tabs (20 Nov 2026, One Voice spec C.2): up to several workers share one
Chromium, one TAB each. Every op names its tab (default "main"). The route is
a property of the whole browser — the home-route lease marks this unit's
cgroup — so a route change is refused while any other tab is open; the
coordinator's gateway (skills/gateway.py) makes the home route exclusive so
this refusal is a backstop, never the normal path. Per-tab locks, so one slow
page no longer stalls every other tab; a context lock guards route changes.

Otherwise as drafted: 10-min idle timeout (per tab),
DOM snapshot with element refs, coordinate-mode actions for the cursor
fallback, headed Chromium under Xvfb with x11vnc + noVNC bound to the
Tailscale interface for watch/take-over, downloads refused, visit log.

Protocol: newline-delimited JSON over /run/chip/browser.sock.
Ops: open(url, route) · read() · act(ref, action, text?) · screenshot() ·
     click_xy(x,y) · type_text(text) · key(key) · scroll(dy) ·
     status() · close()
"""
import asyncio
import base64
import json
import os
import pwd
import sqlite3
import subprocess
import time
from datetime import datetime

WORKSPACE    = (os.environ.get("CHIP_WORKSPACE")
                or os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SOCK_PATH    = "/run/chip/browser.sock"
PROFILE_DIR  = f"{WORKSPACE}/data/browser_profiles"
VISIT_DB     = f"{PROFILE_DIR}/visits.db"
CHROMIUM     = "/usr/bin/chromium"
DISPLAY      = ":99"
VNC_PORT     = 5900
NOVNC_PORT   = 6081   # websocket only, localhost only — reached through take-the-wheel
IDLE_SECS    = 600
INTERACTIVE  = ("a", "button", "input", "select", "textarea",
                "[role='button']", "[role='link']", "[role='tab']",
                "[role='menuitem']", "[onclick]")


def _visit_db():
    os.makedirs(PROFILE_DIR, exist_ok=True)
    c = sqlite3.connect(VISIT_DB)
    c.execute("""CREATE TABLE IF NOT EXISTS visits (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, user TEXT,
        url TEXT, route TEXT, outcome TEXT)""")
    return c


def log_visit(user, url, route, outcome="opened"):
    try:
        c = _visit_db()
        c.execute("INSERT INTO visits (ts,user,url,route,outcome) VALUES (?,?,?,?,?)",
                  (datetime.now().isoformat(), user, url, route, outcome))
        c.commit(); c.close()
    except Exception as e:
        print(f"visit log: {e}")


CACHE_DIRS = ("Default/Cache", "Default/Code Cache", "Default/GPUCache",
              "Default/Service Worker/CacheStorage", "GrShaderCache", "ShaderCache",
              "GraphiteDawnCache")
COOKIE_UNUSED_DAYS = 30


def _du(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def housekeep_profiles(profile_root=None, days=COOKIE_UNUSED_DAYS):
    """Weekly tidy of the closed browser profiles: delete cache folders
    (Chromium rebuilds them) and drop cookies from sites unused for `days`.
    Cookies still in use — a login, a check already passed — are kept. Must
    only run while no browser context is open."""
    import shutil
    root = profile_root or PROFILE_DIR
    out = {}
    for prof in ("mullvad", "direct"):
        pdir = os.path.join(root, prof)
        if not os.path.isdir(pdir):
            continue
        before = _du(pdir)
        for rel in CACHE_DIRS:
            shutil.rmtree(os.path.join(pdir, rel), ignore_errors=True)
        dropped, sites = 0, []
        cdb = os.path.join(pdir, "Default", "Cookies")
        if os.path.exists(cdb):
            # Chromium time: microseconds since 1601-01-01.
            cutoff = int((time.time() + 11644473600 - days * 86400) * 1_000_000)
            c = sqlite3.connect(cdb, timeout=10)
            try:
                sites = [r[0] for r in c.execute(
                    "SELECT DISTINCT host_key FROM cookies WHERE last_access_utc < ?", (cutoff,))]
                dropped = c.execute("DELETE FROM cookies WHERE last_access_utc < ?",
                                    (cutoff,)).rowcount
                c.commit()
            finally:
                c.close()
        out[prof] = {"mb_before": round(before / 1e6, 1), "mb_after": round(_du(pdir) / 1e6, 1),
                     "cookies_dropped": dropped, "sites_dropped": len(sites)}
    return out


# ─── what this process can reach (29 Dec 2026, triage F-04) ─────────────────
# Names only, never contents. Each is something a hijacked page must not get at.
def _closed_paths():
    home = pwd.getpwuid(os.getuid()).pw_dir
    ws = WORKSPACE
    return [(n, os.path.join(ws, n)) for n in (
        ".env", "config/users.json", "config/google_token.json", "data/memory", "data/documents", "data/archive",
        "syncthing", "agents", "backups", "docker/signal", "coordinator.log")] + [
        ("home folder", os.path.join(home, ".claude")), ("ssh keys", os.path.join(home, ".ssh")),
        ("Signal socket", "/run/signal-cli/signal.sock"), ("docker socket", "/run/docker.sock"),
        ("containerd socket", "/run/containerd/containerd.sock"), ("system bus", "/run/dbus/system_bus_socket"),
        ("user bus", f"/run/user/{os.getuid()}/bus")]


def _cgroup_pids():
    try:
        rel = open("/proc/self/cgroup").read().strip().rsplit("::", 1)[-1].lstrip("/")
        with open(os.path.join("/sys/fs/cgroup", rel, "cgroup.procs")) as f:
            return {int(p) for p in f.read().split()}
    except Exception:
        return {os.getpid()}


def isolation(paths=None, proc="/proc", ours=None):
    """{"reachable": [names], "unsandboxed": [...], "old_libraries": [...]}: tested now, not remembered. The paths
    above; other processes' view of the disk or their environment through /proc; a Chromium started without its
    sandbox, or a page renderer that isn't in a namespace of its own; and /usr files an upgrade has replaced under
    this unit (system_check can't read them from outside)."""
    reachable = [n for n, p in (paths or _closed_paths()) if os.access(p, os.R_OK)]
    ours = _cgroup_pids() if ours is None else ours
    own_depth, others, unsandboxed, old = 1, 0, set(), set()

    def nspid(pid):
        with open(f"{proc}/{pid}/status") as f:
            return next((len(ln.split()) - 1 for ln in f if ln.startswith("NSpid:")), 1)
    try:
        own_depth = nspid(os.getpid())
    except Exception:
        pass
    for e in os.listdir(proc):
        if not e.isdigit():
            continue
        if int(e) not in ours:
            try:
                os.listdir(f"{proc}/{e}/root")
                others += 1
            except OSError:
                pass
            continue
        try:
            argv = open(f"{proc}/{e}/cmdline", "rb").read().split(b"\0")
            if b"--no-sandbox" in argv:
                unsandboxed.add("a browser process runs with --no-sandbox")
            elif b"--type=renderer" in argv and nspid(e) <= own_depth:
                unsandboxed.add("a page renderer isn't in its own namespace")
        except OSError:
            pass
        try:
            with open(f"{proc}/{e}/maps") as f:
                for ln in f:
                    if ln.rstrip().endswith("(deleted)") and "/usr/" in ln:
                        old.add("/usr/" + ln.rstrip()[:-len(" (deleted)")].split("/usr/", 1)[1])
        except OSError:
            pass
    if others:
        reachable.append(f"{others} other process(es) through /proc")
    return {"reachable": reachable, "unsandboxed": sorted(unsandboxed), "old_libraries": sorted(old)}


class RouteConflict(Exception):
    pass


class Tab:
    def __init__(self, page, user="?"):
        self.page = page
        self.refs = []          # ref index -> locator index
        self.user = user
        self.last = time.time()
        self.lock = asyncio.Lock()


class BrowserService:
    def __init__(self):
        self.pw = None
        self.ctx = None
        self.route = None
        self.tabs = {}          # tab id -> Tab
        self.spare = []         # pages the persistent context opened on its own
        self.pinned = None      # tab the admin is driving: kept in front
        self.ctx_lock = asyncio.Lock()
        self.last_activity = time.time()
        self.display_procs = []

    # ── display stack (Xvfb + x11vnc + noVNC on the tailnet) ─────────────
    def start_display(self):
        try:                      # a private /tmp starts empty, and Xvfb only makes this folder as root
            os.makedirs("/tmp/.X11-unix", exist_ok=True)
            os.chmod("/tmp/.X11-unix", 0o1777)
        except OSError:
            pass                  # the shared one, made at boot
        cmds = [
            ["Xvfb", DISPLAY, "-screen", "0", "1280x960x24", "-nolisten", "tcp"],
            ["x11vnc", "-display", DISPLAY, "-localhost", "-forever",
             "-shared", "-nopw", "-quiet", "-rfbport", str(VNC_PORT)],
            # Localhost only (20 Nov 2026). This used to listen on the tailnet
            # address with no password, so any tailnet device could watch or
            # drive the browser at any time. The only way in now is a live
            # one-time take-the-wheel link (skills/takeover.py, in chip.service).
            ["websockify", f"127.0.0.1:{NOVNC_PORT}", f"localhost:{VNC_PORT}"],
        ]
        for cmd in cmds:
            try:
                self.display_procs.append(subprocess.Popen(
                    cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
                time.sleep(0.6)
            except Exception as e:
                print(f"display stack ({cmd[0]}): {e}")
        os.environ["DISPLAY"] = DISPLAY
        print(f"🖥️ display up — stream on 127.0.0.1:{NOVNC_PORT} (take-the-wheel links only)")

    # ── browser lifecycle ────────────────────────────────────────────────
    async def ensure(self, route):
        """Caller holds ctx_lock. Opens the context for `route`; refuses to
        switch routes while any tab is open (cookies must never cross)."""
        from playwright.async_api import async_playwright
        if self.pw is None:
            self.pw = await async_playwright().start()
        if self.ctx and self.route != route:
            if self.tabs:
                raise RouteConflict(
                    f"route change {self.route} -> {route} refused: "
                    f"{len(self.tabs)} tab(s) open ({', '.join(self.tabs)})")
            await self.close_ctx()
        if self.ctx is None:
            prof = f"{PROFILE_DIR}/{'direct' if route == 'home' else 'mullvad'}"
            os.makedirs(prof, exist_ok=True)
            self.ctx = await self.pw.chromium.launch_persistent_context(
                prof, executable_path=CHROMIUM, headless=False,
                viewport={"width": 1280, "height": 900},
                accept_downloads=False,
                # en-US to match the household (the system default reported
                # en-GB first). Plain configuration, not disguise.
                locale="en-US",
                # Playwright adds --no-sandbox by itself unless told otherwise (29 Dec 2026)
                chromium_sandbox=True,
                args=["--disable-dev-shm-usage", "--lang=en-US"])
            self.spare = list(self.ctx.pages)
            self.route = route
        self.last_activity = time.time()

    async def get_tab(self, tab_id, route=None, create=False, user="?"):
        async with self.ctx_lock:
            t = self.tabs.get(tab_id)
            if t is not None and route and route != self.route:
                raise RouteConflict(f"tab {tab_id} is on {self.route}, asked for {route}")
            if t is None and create:
                await self.ensure(route or "mullvad")
                page = self.spare.pop() if self.spare else await self.ctx.new_page()
                t = Tab(page, user)
                self.tabs[tab_id] = t
                if self.pinned in self.tabs and self.pinned != tab_id:
                    # A new tab steals focus in a headed browser; give the
                    # admin's tab the screen back.
                    try:
                        await self.tabs[self.pinned].page.bring_to_front()
                    except Exception:
                        pass
            if t is not None:
                t.last = self.last_activity = time.time()
            return t

    async def close_tab(self, tab_id):
        async with self.ctx_lock:
            t = self.tabs.pop(tab_id, None)
            if t is not None:
                try:
                    await t.page.close()
                except Exception:
                    pass
            if not self.tabs:
                # Last tab gone: close the context too, so the next route
                # starts clean and no cookies linger in memory.
                await self.close_ctx()
            return t is not None

    async def close_ctx(self):
        try:
            if self.ctx:
                await self.ctx.close()
        except Exception:
            pass
        self.ctx = None
        self.route = None
        self.tabs = {}
        self.spare = []

    async def idle_reaper(self):
        while True:
            await asyncio.sleep(60)
            for tid, t in list(self.tabs.items()):
                if time.time() - t.last > IDLE_SECS:
                    print(f"⌛ idle timeout — closing tab {tid}")
                    await self.close_tab(tid)
            if self.ctx and not self.tabs and time.time() - self.last_activity > IDLE_SECS:
                async with self.ctx_lock:
                    await self.close_ctx()

    # ── ops ──────────────────────────────────────────────────────────────
    async def op_open(self, req, t):
        route = self.route
        url = req["url"]
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        resp = await t.page.goto(url, timeout=30000,
                                 wait_until="domcontentloaded")
        await t.page.wait_for_timeout(1500)
        log_visit(t.user, url, route)
        # The HTTP status is the cheapest signal that a page was blocked rather
        # than merely unhelpful (403/429 vs a 200 with no results); the run
        # artifact records it per step. None for same-document navigations.
        return {"ok": True, "title": await t.page.title(),
                "url": t.page.url, "route": route,
                "status": resp.status if resp else None}

    async def op_read(self, req, t):
        els, out = [], []
        loc = t.page.locator(", ".join(INTERACTIVE))
        count = min(await loc.count(), 120)
        for i in range(count):
            el = loc.nth(i)
            try:
                if not await el.is_visible():
                    continue
                tag  = await el.evaluate("e => e.tagName.toLowerCase()")
                text = (await el.inner_text(timeout=400))[:80] if tag not in ("input", "select") \
                       else (await el.get_attribute("placeholder") or
                             await el.get_attribute("name") or "")[:80]
                text = " ".join(text.split())
                els.append(i)
                out.append(f"[{len(els)-1}] <{tag}> {text}")
            except Exception:
                continue
        t.refs = els
        body = ""
        if req.get("settle"):       # opt-in (the job search's posting pages): a JS-built page fills in late
            try:
                await t.page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
        # Default 5000 keeps fetch_page() (research:/archive:) as it was; the
        # browse loop asks for more and does its own budgeting + paging, so
        # read_more has something left to page through (browse.py).
        cap = int(req.get("max_chars") or 5000)
        try:
            body = (await t.page.inner_text("body", timeout=3000))[:cap]
        except Exception:
            pass
        return {"ok": True, "title": await t.page.title(), "url": t.page.url,
                "elements": "\n".join(out[:120]), "text": body}

    async def op_links(self, req, t):
        """The page's links as [absolute href, visible text] (the job search reads a career page's
        posting links this way; 27 Dec 2026). Read only: nothing is clicked."""
        cap = max(1, min(int(req.get("max_links") or 600), 1500))
        try:                        # a JS-built list (Oracle Recruiting) fills in after the open's settle
            await t.page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            pass
        # A card whose anchor is an empty overlay (Oracle Recruiting's job cards) takes the anchor's
        # aria-label/title, else the first line of the nearest small ancestor (the card) as its text.
        links = await t.page.eval_on_selector_all(
            "a[href]",
            "(els, cap) => els.slice(0, cap).map(e => {"
            " const sq = s => (s || '').replace(/\\s+/g, ' ').trim();"
            " let t = sq(e.innerText || e.textContent);"
            " if (!t) t = sq(e.getAttribute('aria-label') || e.getAttribute('title'));"
            " for (let p = e.parentElement, i = 0; !t && p && i < 4; p = p.parentElement, i++) {"
            "  const all = p.innerText || '';"
            "  if (all.length > 600) break;"
            "  const first = all.split('\\n').map(sq).filter(Boolean)[0];"
            "  if (first) t = first; }"
            " return [e.href, t.slice(0, 160)]; })", cap)
        return {"ok": True, "title": await t.page.title(), "url": t.page.url, "links": links}

    async def op_act(self, req, t):
        ref, action = int(req["ref"]), req["action"]
        if ref < 0 or ref >= len(t.refs):
            return {"ok": False, "error": f"stale ref {ref} — call read again"}
        el = t.page.locator(", ".join(INTERACTIVE)).nth(t.refs[ref])
        try:
            if action == "click":
                await el.click(timeout=8000)
            elif action == "type":
                await el.fill(req.get("text", ""), timeout=8000)
            elif action == "select":
                await el.select_option(label=req.get("text", ""), timeout=8000)
            elif action == "scroll":
                await el.scroll_into_view_if_needed(timeout=8000)
            else:
                return {"ok": False, "error": f"unknown action {action}"}
            await t.page.wait_for_timeout(1200)
            return {"ok": True, "title": await t.page.title(), "url": t.page.url}
        except Exception as e:
            return {"ok": False, "error": str(e)[:200]}

    async def op_screenshot(self, req, t):
        png = await t.page.screenshot(type="jpeg", quality=60)
        return {"ok": True, "image_b64": base64.b64encode(png).decode(),
                "media_type": "image/jpeg", "url": t.page.url}

    async def op_cursor(self, req, t):
        op = req["op"]
        try:
            if op == "click_xy":
                await t.page.mouse.click(float(req["x"]), float(req["y"]))
            elif op == "type_text":
                await t.page.keyboard.type(req.get("text", ""), delay=25)
            elif op == "key":
                await t.page.keyboard.press(req.get("key", "Enter"))
            elif op == "scroll":
                await t.page.mouse.wheel(0, float(req.get("dy", 600)))
            await t.page.wait_for_timeout(900)
            return {"ok": True, "url": t.page.url}
        except Exception as e:
            return {"ok": False, "error": str(e)[:200]}

    async def op_status(self, req):
        return {"ok": True,
                "open": bool(self.ctx),
                "tabs": {tid: t.page.url for tid, t in self.tabs.items()},
                "url": next((t.page.url for t in self.tabs.values()), None),
                "route": self.route,
                "pinned": self.pinned,
                "stream": f"127.0.0.1:{NOVNC_PORT} (take-the-wheel links only)",
                "idle_secs": int(time.time() - self.last_activity)}

    async def op_close(self, req):
        """Close the whole browser. Refused while other tabs are open unless
        forced — a worker closes its own tab with tab_close."""
        async with self.ctx_lock:
            others = [tid for tid in self.tabs if tid != req.get("tab")]
            if others and not req.get("force"):
                return {"ok": False, "error": f"other tabs open: {', '.join(others)}"}
            await self.close_ctx()
        return {"ok": True}

    # ── server ───────────────────────────────────────────────────────────
    async def handle(self, reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=120)
            req  = json.loads(line.decode())
            op   = req.get("op", "")
            tab_id = str(req.get("tab") or "main")
            if op == "status":
                resp = await self.op_status(req)
            elif op == "isolation":
                resp = dict(await asyncio.to_thread(isolation), ok=True)
            elif op == "close":
                resp = await self.op_close(req)
            elif op == "tab_close":
                if self.pinned == tab_id:
                    self.pinned = None
                resp = {"ok": await self.close_tab(tab_id)}
            elif op in ("pin", "unpin"):
                t = self.tabs.get(tab_id)
                if op == "pin" and t is not None:
                    self.pinned = tab_id
                    await t.page.bring_to_front()
                    resp = {"ok": True}
                elif op == "unpin":
                    if self.pinned == tab_id:
                        self.pinned = None
                    resp = {"ok": True}
                else:
                    resp = {"ok": False, "error": f"no tab {tab_id}"}
            elif op == "housekeeping":
                # Only with the browser closed: deleting cache under a live
                # Chromium can corrupt the profile.
                async with self.ctx_lock:
                    if self.ctx is not None:
                        resp = {"ok": False, "busy": True, "error": "browser in use"}
                    else:
                        resp = {"ok": True, "profiles": await asyncio.to_thread(
                            housekeep_profiles, None, int(req.get("days") or COOKIE_UNUSED_DAYS))}
            elif op == "forget_site":
                # Clear one site's login (cookies) from the current profile.
                import re as _re
                host = str(req.get("host") or "").lower().strip(".")
                if not host or not self.ctx:
                    resp = {"ok": False, "error": "no host or no browser"}
                else:
                    base = ".".join(host.split(".")[-2:])
                    await self.ctx.clear_cookies(domain=_re.compile(r"(^|\.)" + _re.escape(base) + r"$"))
                    resp = {"ok": True, "cleared": base}
            elif op in ("open", "read", "links", "act", "screenshot",
                        "click_xy", "type_text", "key", "scroll"):
                t = await self.get_tab(tab_id, route=req.get("route"),
                                       create=(op == "open"),
                                       user=req.get("user", "?"))
                if t is None:
                    resp = {"ok": False, "error": f"no page open in tab {tab_id}"}
                else:
                    async with t.lock:
                        t.last = self.last_activity = time.time()
                        if op == "open":
                            resp = await self.op_open(req, t)
                        elif op == "read":
                            resp = await self.op_read(req, t)
                        elif op == "links":
                            resp = await self.op_links(req, t)
                        elif op == "act":
                            resp = await self.op_act(req, t)
                        elif op == "screenshot":
                            resp = await self.op_screenshot(req, t)
                        else:
                            resp = await self.op_cursor(req, t)
            else:
                resp = {"ok": False, "error": f"unknown op {op}"}
        except RouteConflict as e:
            resp = {"ok": False, "error": f"route conflict: {e}", "route_conflict": True}
        except Exception as e:
            resp = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}"}
        try:
            writer.write((json.dumps(resp) + "\n").encode())
            await writer.drain()
            writer.close()
        except Exception:
            pass

    async def main(self):
        os.makedirs("/run/chip", exist_ok=True)
        if os.path.exists(SOCK_PATH):
            os.remove(SOCK_PATH)
        iso = await asyncio.to_thread(isolation)
        print("🔒 isolation ok" if not iso["reachable"] else
              f"⚠️ isolation: this unit can reach {', '.join(iso['reachable'])}")
        self.start_display()
        server = await asyncio.start_unix_server(self.handle, path=SOCK_PATH)
        os.chmod(SOCK_PATH, 0o660)
        asyncio.get_event_loop().create_task(self.idle_reaper())
        print(f"🌐 chip-browser online — socket {SOCK_PATH}")
        async with server:
            await server.serve_forever()


if __name__ == "__main__":
    # Owner-only files (29 Dec 2026): logs, worklog, weblog, documents made here are 0600 (system_check "Private files").
    os.umask(0o077)
    asyncio.run(BrowserService().main())
