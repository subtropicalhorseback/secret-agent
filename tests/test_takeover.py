"""Take the wheel (skills/takeover.py): one-time links to drive Chip's browser.

Standalone, no pytest. Runs the real takeover server on 127.0.0.1 against a
fake VNC websocket upstream. No browser, no tailnet. Exits non-zero on failure.
"""
import asyncio
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from aiohttp import web, ClientSession, WSMsgType  # noqa: E402
from skills import takeover  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:300]}")


async def fake_upstream():
    """Speaks just enough RFB: a version banner, then echoes."""
    async def ws(request):
        w = web.WebSocketResponse(protocols=("binary",))
        await w.prepare(request)
        await w.send_bytes(b"RFB 003.008\n")
        async for msg in w:
            if msg.type == WSMsgType.BINARY:
                await w.send_bytes(b"echo:" + msg.data)
        return w
    app = web.Application(); app.router.add_get("/{tail:.*}", ws)
    r = web.AppRunner(app); await r.setup()
    site = web.TCPSite(r, "127.0.0.1", 0); await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return r, f"ws://127.0.0.1:{port}/"


async def main():
    up_runner, up_url = await fake_upstream()
    takeover.UPSTREAM_WS = up_url
    # the real app, bound to an ephemeral local port
    takeover._runner = web.AppRunner(takeover.make_app(), access_log=None)
    await takeover._runner.setup()
    site = web.TCPSite(takeover._runner, "127.0.0.1", 0); await site.start()
    port = site._server.sockets[0].getsockname()[1]
    takeover._bound = ("127.0.0.1", port)
    base = f"http://127.0.0.1:{port}"

    async with ClientSession() as http:
        print("tokens")
        r = await http.get(f"{base}/t/not-a-real-token")
        check("an unknown token gets the 'expired' page, 404", r.status == 404 and
              "expired" in await r.text())
        r = await http.get(f"{base}/t/not-a-real-token/vnc/core/rfb.js")
        check("no token, no noVNC files", r.status == 404)

        extended = []

        async def on_extend(secs):
            extended.append(secs)

        s = takeover.open_session("+15555550101", "browse-1", "press-and-hold",
                                  host="shop.example.com", on_extend=on_extend)
        check("the link carries the token and the bound address",
              takeover.link(s) == f"{base}/t/{s.token}", takeover.link(s))
        check("tokens are long and random", len(s.token) >= 30)

        print("page and files")
        r = await http.get(takeover.link(s))
        body = await r.text()
        check("the live page loads", r.status == 200 and "Hand back to Chip" in body
              and "Keep driving" in body and "Stop this task" in body, body[:200])
        check("the page is never cached", r.headers.get("Cache-Control") == "no-store")
        check("the library import is under the token path",
              f"import RFB from '/t/{s.token}/vnc/core/rfb.js'" in body)
        check("the page says what is needed", "press-and-hold" in body)
        r = await http.get(f"{base}/t/{s.token}/vnc/core/rfb.js")
        check("noVNC's library is served as JavaScript for a live token",
              r.status == 200 and "javascript" in r.headers.get("Content-Type", ""))
        r = await http.get(f"{base}/t/{s.token}/vnc/..%2F..%2F..%2Fetc%2Fpasswd")
        check("path traversal is refused", r.status == 404)

        print("the stream")
        async with http.ws_connect(f"{base}/t/{s.token}/vnc/websockify",
                                   protocols=("binary",)) as ws:
            first = await ws.receive(timeout=5)
            check("the VNC stream relays through the token path",
                  first.type == WSMsgType.BINARY and first.data.startswith(b"RFB 003.008"),
                  first)
            await ws.send_bytes(b"\x05\x01\x00\x10\x00\x20")   # a pointer event
            echo = await ws.receive(timeout=5)
            check("input reaches the upstream", echo.type == WSMsgType.BINARY
                  and echo.data == b"echo:\x05\x01\x00\x10\x00\x20", echo)

            print("controls")
            before = s.left()
            r = await http.post(f"{base}/t/{s.token}/extend", data={})
            j = await r.json()
            check("keep driving adds ten minutes", j.get("ok") and s.left() >= before + 590, j)
            check("keep driving renews whatever holds the route", extended == [600], extended)
            waiter = asyncio.ensure_future(takeover.wait(s))
            r = await http.post(f"{base}/t/{s.token}/done",
                                data={"note": "logged in", "keep_login": "1"})
            res = await asyncio.wait_for(waiter, 5)
            check("hand back resolves the worker's wait with the note",
                  res == {"action": "done", "note": "logged in", "keep_login": True}, res)
            closed = await ws.receive(timeout=5)
            check("the stream is closed when the session ends",
                  closed.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING), closed)
        r = await http.get(takeover.link(s))
        check("the link is dead after hand back", r.status == 404)

        print("stop, expiry, cap")
        s2 = takeover.open_session("+15555550101", "browse-2", "login")
        waiter = asyncio.ensure_future(takeover.wait(s2))
        await http.post(f"{base}/t/{s2.token}/stop", data={})
        res = await asyncio.wait_for(waiter, 5)
        check("stop resolves as stop", res.get("action") == "stop", res)

        s3 = takeover.open_session("+15555550101", "browse-3", "captcha")
        s3.expires = time.time() + 1
        res = await asyncio.wait_for(takeover.wait(s3), 10)
        check("an unused link times out", res == {"action": "timeout"}, res)
        r = await http.get(takeover.link(s3))
        check("an expired link is dead", r.status == 404)

        s4 = takeover.open_session("+15555550101", "browse-4", "drive")
        oks = []
        for _ in range(6):
            r = await http.post(f"{base}/t/{s4.token}/extend", data={})
            oks.append((await r.json()).get("ok"))
        check("driving time is capped", oks[:3] == [True, True, True] and oks[-1] is False, oks)
        s4.resolve({"action": "done"})

    await takeover._runner.cleanup()
    await up_runner.cleanup()

    print("no tailnet address at boot: the beat binds once it appears (15 Dec 2026)")
    takeover._runner, takeover._bound = None, None
    real_ip = takeover._tailnet_ip
    try:
        takeover._tailnet_ip = lambda: None
        check("no address: nothing bound, quietly", await takeover.ensure_started(port=0) is None
              and takeover._bound is None)
        takeover._tailnet_ip = lambda: "127.0.0.1"
        got = await takeover.ensure_started(port=0)
        check("the address appears: it binds", got == ("127.0.0.1", 0) and takeover._bound == got, got)
        again = await takeover.ensure_started(port=0)
        check("…and only once", again is got and takeover._runner is not None)
        await takeover._runner.cleanup()
        takeover._runner, takeover._bound = None, None
        takeover._tailnet_ip = lambda: "203.0.113.250"     # not an address this host has
        check("a bind error leaves it unbound, to try again next beat",
              await takeover.ensure_started(port=0) is None and takeover._bound is None
              and takeover._runner is None)
    finally:
        takeover._tailnet_ip = real_ip


asyncio.run(main())
if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
