"""
skills/takeover.py — take the wheel: the admin drives Chip's browser from a phone
==================================================================================
Added 20 Nov 2026.

Some steps only the human can do in person — a press-and-hold check, a login,
a payment confirmation. For those, Chip sends a one-time link. It opens a page
served by the Pi over the tailnet: the live browser view, plus controls to
hand back, keep driving, or stop the task.

Transport: plain HTTP on the Pi's tailnet address. The tailnet carries it
inside WireGuard, encrypted end to end between the phone and the Pi; nothing
listens on any other interface.

Access: one random token per handoff, valid for one session, 10 minutes by
default (extendable from the page). The raw VNC stream (websockify) listens
on localhost only; this server proxies its websocket for live tokens only,
and closes it the moment the session ends.

Input: the page is built on noVNC's core RFB library with its own input layer
(viewOnly on, so noVNC's gestures are off). Stock noVNC maps a touch-and-hold
to a RIGHT click; here a finger held down is a LEFT button held for exactly as
long as the finger is down — the human doing the hold, with the right button.
Typing goes through a text box on the page, straight to the browser as key
events: a password typed there never reaches Chip's model.
"""
import asyncio
import html
import json
import os
import secrets
import subprocess
import time

from aiohttp import web, ClientSession, WSMsgType

NOVNC_DIR = "/usr/share/novnc"
UPSTREAM_WS = os.getenv("CHIP_VNC_WS", "ws://127.0.0.1:6081/")
PORT = int(os.getenv("CHIP_TAKEOVER_PORT", "6080"))
DEFAULT_MINUTES = 10
EXTEND_MINUTES = 10
MAX_TOTAL_MINUTES = 45

SESSIONS = {}          # token -> Session
_runner = None
_bound = None          # (host, port) actually bound


class Session:
    def __init__(self, owner, tab, kind, host="", minutes=DEFAULT_MINUTES,
                 keep_login_default=False, on_extend=None, label=""):
        self.token = secrets.token_urlsafe(24)
        self.owner = owner
        self.tab = tab
        self.kind = kind
        self.host = host
        self.label = label or host or "the site"
        self.created = time.time()
        self.expires = self.created + minutes * 60
        self.keep_login_default = keep_login_default
        self.on_extend = on_extend          # async callable(seconds) — e.g. renew the home lease
        self.future = asyncio.get_running_loop().create_future()
        self.sockets = set()
        self.closed = False

    def left(self):
        return max(0, int(self.expires - time.time()))

    def resolve(self, result):
        if not self.future.done():
            self.future.set_result(result)
        self.closed = True
        for ws in list(self.sockets):
            asyncio.ensure_future(ws.close())


def _tailnet_ip():
    try:
        return subprocess.check_output(["tailscale", "ip", "-4"], text=True,
                                       timeout=10).strip().split()[0]
    except Exception:
        return None


def link(session):
    host = (_bound or (None, None))[0] or _tailnet_ip() or "127.0.0.1"
    return f"http://{host}:{(_bound or (None, PORT))[1]}/t/{session.token}"


def open_session(owner, tab, kind, host="", minutes=DEFAULT_MINUTES,
                 keep_login_default=False, on_extend=None, label=""):
    s = Session(owner, tab, kind, host, minutes, keep_login_default, on_extend, label)
    SESSIONS[s.token] = s
    return s


async def wait(session):
    """Until the admin hands back, stops, or the (extendable) deadline passes."""
    try:
        while not session.future.done():
            left = session.expires - time.time()
            if left <= 0:
                session.resolve({"action": "timeout"})
                break
            try:
                await asyncio.wait_for(asyncio.shield(session.future), timeout=min(left, 30))
            except asyncio.TimeoutError:
                continue
        return session.future.result()
    finally:
        session.closed = True
        for ws in list(session.sockets):
            await ws.close()
        asyncio.get_running_loop().call_later(120, SESSIONS.pop, session.token, None)


def _live(request):
    s = SESSIONS.get(request.match_info.get("token", ""))
    if s is None or s.closed or s.left() <= 0:
        return None
    return s


def _headers(resp):
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


GONE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<body style="font:16px system-ui;padding:2em;background:#111;color:#ddd">
<p>This link has finished or expired. You can close this tab.</p></body>"""


async def page(request):
    s = _live(request)
    if s is None:
        return _headers(web.Response(text=GONE, content_type="text/html", status=404))
    t = s.token
    what = {"press-and-hold": "a press-and-hold check", "captcha": "a human check",
            "login": "a login", "payment": "a payment confirmation",
            "drive": "you"}.get(s.kind, "a step only you can do")
    keep = "checked" if s.keep_login_default else ""
    body = f"""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<title>Chip — take the wheel</title>
<style>
 body{{margin:0;background:#111;color:#ddd;font:15px system-ui;display:flex;flex-direction:column;height:100vh}}
 #bar{{padding:6px 8px;background:#222;display:flex;flex-wrap:wrap;gap:6px;align-items:center}}
 #bar b{{color:#fff}} button{{font:15px system-ui;padding:8px 10px;border-radius:6px;border:0;background:#3a3a3a;color:#fff}}
 button.go{{background:#1f6f3f}} button.stop{{background:#7a2626}}
 #wrap{{position:relative;flex:1;overflow:hidden}} #screen{{position:absolute;inset:0}}
 #pad{{position:absolute;inset:0;touch-action:none;cursor:crosshair}}
 #keys{{padding:6px 8px;background:#1a1a1a;display:flex;gap:6px;flex-wrap:wrap}}
 #keys input[type=text],#keys input[type=password]{{flex:1;min-width:8em;font:16px system-ui;padding:8px;border-radius:6px;border:0}}
 #status{{font-size:13px;color:#aaa}}
</style></head><body>
<div id=bar><span>Chip needs <b>{html.escape(what)}</b> on {html.escape(s.label)}.</span>
 <span id=status>connecting…</span>
 <button class=go onclick="act('done')">Hand back to Chip</button>
 <button onclick="act('extend')">Keep driving +10 min</button>
 <button class=stop onclick="act('stop')">Stop this task</button>
 <label><input type=checkbox id=keep {keep}> keep me logged in afterwards</label>
 <input id=note placeholder="note for Chip (optional)" style="flex:1;min-width:10em;padding:6px;border-radius:6px;border:0">
</div>
<div id=wrap><div id=screen></div><div id=pad></div></div>
<div id=keys><input id=txt type=password autocomplete=off autocapitalize=off spellcheck=false
 placeholder="type here, then Send (goes straight to the page)"><button onclick="toggleShow()">👁</button>
 <button onclick="sendText()">Send</button><button onclick="key(0xff0d)">Enter</button>
 <button onclick="key(0xff09)">Tab</button><button onclick="key(0xff08)">⌫</button>
 <button onclick="wheel(8)">▲</button><button onclick="wheel(16)">▼</button></div>
<script type=module>
import RFB from '/t/{t}/vnc/core/rfb.js';
const T = {json.dumps(t)};
const rfb = new RFB(document.getElementById('screen'),
  (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/t/' + T + '/vnc/websockify');
rfb.scaleViewport = true; rfb.viewOnly = true;   // our own input layer below
const st = document.getElementById('status');
rfb.addEventListener('connect', () => st.textContent = 'live');
rfb.addEventListener('disconnect', () => st.textContent = 'disconnected');
const canvas = () => document.querySelector('#screen canvas');
function at(e) {{ const c = canvas(), r = c.getBoundingClientRect();
  return [Math.max(0, Math.min(c.width - 1, Math.round((e.clientX - r.left) * c.width / r.width))),
          Math.max(0, Math.min(c.height - 1, Math.round((e.clientY - r.top) * c.height / r.height)))]; }}
const ptr = (x, y, m) => {{ if (rfb._sock) RFB.messages.pointerEvent(rfb._sock, x, y, m); }};
let down = false, last = [0, 0];
const pad = document.getElementById('pad');
// A finger (or mouse button) held down = LEFT button held, for exactly as long.
pad.addEventListener('pointerdown', e => {{ e.preventDefault(); pad.setPointerCapture(e.pointerId);
  last = at(e); down = true; ptr(...last, 0); ptr(...last, 1); }});
pad.addEventListener('pointermove', e => {{ last = at(e); ptr(...last, down ? 1 : 0); }});
const up = e => {{ if (!down) return; down = false; last = at(e); ptr(...last, 0); }};
pad.addEventListener('pointerup', up); pad.addEventListener('pointercancel', up);
pad.addEventListener('contextmenu', e => e.preventDefault());
pad.addEventListener('wheel', e => {{ e.preventDefault(); const p = at(e);
  const m = e.deltaY < 0 ? 8 : 16; ptr(...p, m); ptr(...p, 0); }}, {{passive: false}});
window.wheel = m => {{ const c = canvas(); const p = [c.width >> 1, c.height >> 1]; ptr(...p, m); ptr(...p, 0); }};
const keysym = ch => {{ const c = ch.codePointAt(0); return c < 0x100 ? c : 0x01000000 + c; }};
window.key = ks => {{ if (!rfb._sock) return; RFB.messages.keyEvent(rfb._sock, ks, 1); RFB.messages.keyEvent(rfb._sock, ks, 0); }};
window.sendText = () => {{ const f = document.getElementById('txt'); for (const ch of f.value) key(keysym(ch)); f.value = ''; }};
window.toggleShow = () => {{ const f = document.getElementById('txt'); f.type = f.type === 'password' ? 'text' : 'password'; }};
window.act = async a => {{
  const body = new URLSearchParams({{note: document.getElementById('note').value,
                                    keep_login: document.getElementById('keep').checked ? '1' : ''}});
  const r = await fetch('/t/' + T + '/' + a, {{method: 'POST', body}});
  const j = await r.json().catch(() => ({{}}));
  if (a === 'extend') {{ st.textContent = j.ok ? 'extended' : (j.error || 'could not extend'); return; }}
  rfb.disconnect(); document.body.innerHTML = '<p style="padding:2em">' +
    (a === 'done' ? 'Handed back to Chip. You can close this tab.' : 'Task stopped. You can close this tab.') + '</p>';
}};
setInterval(async () => {{ const r = await fetch('/t/' + T + '/state').catch(() => null);
  if (!r || !r.ok) {{ st.textContent = 'link ended'; return; }}
  const j = await r.json(); if (st.textContent !== 'disconnected') st.textContent = 'live · ' + Math.ceil(j.left / 60) + ' min left'; }}, 15000);
</script></body></html>"""
    return _headers(web.Response(text=body, content_type="text/html"))


async def state(request):
    s = _live(request)
    if s is None:
        return _headers(web.json_response({"ok": False}, status=404))
    return _headers(web.json_response({"ok": True, "left": s.left(), "kind": s.kind}))


async def action(request):
    s = _live(request)
    if s is None:
        return _headers(web.json_response({"ok": False, "error": "link ended"}, status=404))
    form = await request.post()
    what = request.match_info["what"]
    note = str(form.get("note", ""))[:500]
    keep = bool(form.get("keep_login"))
    if what == "extend":
        if (s.expires + EXTEND_MINUTES * 60) - s.created > MAX_TOTAL_MINUTES * 60:
            return _headers(web.json_response({"ok": False, "error": "at the time limit"}))
        if s.on_extend is not None:
            try:
                await s.on_extend(EXTEND_MINUTES * 60)
            except Exception as e:
                return _headers(web.json_response({"ok": False, "error": f"could not extend: {e}"}))
        s.expires += EXTEND_MINUTES * 60
        return _headers(web.json_response({"ok": True, "left": s.left()}))
    if what in ("done", "stop"):
        s.resolve({"action": what, "note": note, "keep_login": keep})
        return _headers(web.json_response({"ok": True}))
    return _headers(web.json_response({"ok": False, "error": "unknown action"}, status=400))


async def vnc(request):
    """noVNC's static files, and the websocket — for live tokens only."""
    s = _live(request)
    if s is None:
        return _headers(web.Response(text=GONE, content_type="text/html", status=404))
    tail = request.match_info.get("tail", "")
    if tail == "websockify":
        return await _ws_proxy(request, s)
    path = os.path.realpath(os.path.join(NOVNC_DIR, tail))
    if not path.startswith(os.path.realpath(NOVNC_DIR) + os.sep) or not os.path.isfile(path):
        return _headers(web.Response(status=404))
    ctype = "text/javascript" if path.endswith(".js") else None
    return _headers(web.FileResponse(path, headers={"Content-Type": ctype} if ctype else None))


async def _ws_proxy(request, s):
    ws = web.WebSocketResponse(protocols=("binary",), max_msg_size=0)
    await ws.prepare(request)
    s.sockets.add(ws)
    try:
        async with ClientSession() as cs:
            async with cs.ws_connect(UPSTREAM_WS, protocols=("binary",),
                                     max_msg_size=0) as up:
                async def pump(src, dst):
                    async for msg in src:
                        if msg.type == WSMsgType.BINARY:
                            await dst.send_bytes(msg.data)
                        elif msg.type == WSMsgType.TEXT:
                            await dst.send_str(msg.data)
                        elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR, WSMsgType.CLOSED):
                            break
                a = asyncio.ensure_future(pump(ws, up))
                b = asyncio.ensure_future(pump(up, ws))
                done, pending = await asyncio.wait({a, b}, return_when=asyncio.FIRST_COMPLETED)
                for p in pending:
                    p.cancel()
    except Exception as e:
        print(f"⚠️ takeover ws proxy: {type(e).__name__}: {e}")
    finally:
        s.sockets.discard(ws)
        await ws.close()
    return ws


def make_app():
    app = web.Application()
    app.add_routes([
        web.get("/t/{token}", page),
        web.get("/t/{token}/state", state),
        web.post("/t/{token}/{what:done|extend|stop}", action),
        web.get("/t/{token}/vnc/{tail:.*}", vnc),
    ])
    try:                      # forms Chip sends (skills/forms.py, 27 Dec 2026): same server
        from skills import forms
        forms.add_routes(app)
    except Exception as e:
        print(f"⚠️ form pages not served: {type(e).__name__}: {e}")
    return app


async def start(host=None, port=None):
    """Bind to the tailnet address only. Returns the (host, port) bound, or
    None if there is no tailnet address (the feature is then unavailable)."""
    global _runner, _bound
    host = host or _tailnet_ip()
    port = PORT if port is None else port
    if not host:
        print("⚠️ take-the-wheel unavailable: no tailnet address")
        return None
    _runner = web.AppRunner(make_app(), access_log=None)
    await _runner.setup()
    await web.TCPSite(_runner, host, port).start()
    _bound = (host, port)
    print(f"🛞 take-the-wheel listening on the tailnet address, port {port}")
    return _bound


_late_error = None


async def ensure_started(port=None):
    """From the coordinator's 60-s beat: bind once a tailnet address exists.
    15 Dec 2026: after a reboot Chip started before Tailscale had an address
    ("NoState"), and take-the-wheel stayed off until the next restart. Quiet
    while there is no address; a bind error is printed once, not every minute."""
    global _runner, _late_error
    if _bound is not None:
        return _bound
    host = _tailnet_ip()
    if not host:
        return None
    try:
        return await start(host=host, port=port)
    except Exception as e:
        if _runner is not None and _bound is None:
            try:
                await _runner.cleanup()
            except Exception:
                pass
            _runner = None
        if str(e) != _late_error:
            _late_error = str(e)
            print(f"⚠️ take-the-wheel bind failed: {e}")
        return None


async def stop():
    if _runner:
        await _runner.cleanup()
