"""Forms (skills/forms.py, 27 Dec 2026): Chip sends a one-time form link; the answers come back as the
person's next turn with origin "form", which only opted-in gates accept.

Standalone, no pytest, no tailnet: temp forms DB, the real take-the-wheel app on 127.0.0.1, people from
chip_config. Exits non-zero on failure.
"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="forms_")
for k, v in {"CHIP_WORKLOG_DIR": "wl", "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf",
             "CHIP_OUTBOX_DIR": "outbox", "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db",
             "CHIP_FORMS_DB": "forms.db", "CHIP_SKILLS_DISABLED": "skills_off.json"}.items():
    os.environ[k] = os.path.join(T, v)

from aiohttp import web, ClientSession  # noqa: E402

import chip_config  # noqa: E402
from skills import forms as F  # noqa: E402
from skills import provenance, send_gate, takeover  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


ADMIN = chip_config.ADMIN_PHONE
SPEC = {"title": "Trip <planning>", "intro": "Two things & one more.",
        "questions": [
            {"type": "single", "label": "Which week?", "options": ["First", "Second"], "prefill": "Second",
             "required": True, "key": "week"},
            {"type": "multi", "label": "Bring", "options": ["Tent", "Stove", "Map"], "other": True,
             "prefill_many": ["Tent", "Nope"]},
            {"type": "number", "label": "Budget", "prefill": "1,200"},
            {"type": "scale", "label": "How keen", "points": 5, "min_label": "meh", "max_label": "very"},
            {"type": "long", "label": "Anything else <b>?", "prefill": "bring <snacks>"},
            {"type": "text", "label": "Name for it"}]}

print("spec")
clean = F.normalize(SPEC)
check("keys: a valid key is kept, others are q<n>", [q["key"] for q in clean["questions"]] ==
      ["week", "q2", "q3", "q4", "q5", "q6"], [q["key"] for q in clean["questions"]])
check("a prefill that isn't an option is dropped",
      clean["questions"][1]["prefill_many"] == ["Tent"], clean["questions"][1])
check("a number prefill keeps digits only", clean["questions"][2]["prefill"] == "1200")
for bad, why in [({"questions": [{"type": "text", "label": "x"}]}, "no title"),
                 ({"title": "x", "questions": []}, "no questions"),
                 ({"title": "x", "questions": [{"type": "dropdown", "label": "x"}]}, "bad type"),
                 ({"title": "x", "questions": [{"type": "single", "label": "x", "options": ["a"]}]},
                  "single with one option"),
                 ({"title": "x", "questions": [{"type": "text", "label": "q"}] * 31}, "too many")]:
    try:
        F.normalize(bad)
        check(f"refused: {why}", False)
    except F.FormError:
        check(f"refused: {why}", True)

print("create and store")
fid, token, exp = F.create(ADMIN, SPEC, hours=2)
raw = open(os.environ["CHIP_FORMS_DB"], "rb").read()
check("only the token's hash is stored", token.encode() not in raw and len(token) >= 30)
row = F.by_token(token)
check("found by token", row is not None and row["id"] == fid and row["owner"] == ADMIN)
check("expiry as asked", abs(row["expires"] - (row["created"] + 7200)) < 1)
_, _, exp2 = F.create(ADMIN, SPEC, hours=10000)
check("expiry capped at 7 days", exp2 - time.time() <= F.MAX_HOURS * 3600 + 5)

print("page")
page = F.render_form(row)
check("model text is escaped", "<planning>" not in page and "&lt;planning&gt;" in page
      and "<b>?" not in page and "&lt;snacks&gt;" in page, page[:300])
check("prefills shown", "value='Second' checked" in page and "value='Tent' checked" in page
      and "value='1200'" in page)
check("no script, no outside fetch", "<script" not in page and "http" not in page)
check("never-a-password footer", "Never type a password" in page)

print("server, submit, one send")
QUEUED = []
F.set_on_submit(QUEUED.append)
seen = []
F.register_handler("trip", lambda owner, ans, spec: seen.append((owner, ans)) or "saved 2 fields")
F.register_handler("boom", lambda owner, ans, spec: 1 / 0)


async def server_checks():
    runner = web.AppRunner(takeover.make_app(), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    takeover._bound = ("127.0.0.1", port)
    base = f"http://127.0.0.1:{port}"
    check("the link is the bound address + /f/<token>", F.url(token) == f"{base}/f/{token}", F.url(token))
    async with ClientSession() as http:
        r = await http.get(f"{base}/f/not-a-token")
        check("unknown token: 404", r.status == 404)
        r = await http.get(F.url(token))
        body = await r.text()
        check("the form loads, never cached, no framing", r.status == 200 and "Send to Chip" in body
              and r.headers.get("Cache-Control") == "no-store" and r.headers.get("X-Frame-Options") == "DENY")
        check("opening is recorded", F.by_token(token)["opened"] is not None)
        r = await http.get(F.url(token))
        check("a reload is fine", r.status == 200)
        # missing required + bad option
        r = await http.post(F.url(token), data={"q2": "Rope", "q6": "keep me"})
        body = await r.text()
        check("invalid: 400, says what's wrong, keeps what they typed", r.status == 400 and "needed" in body
              and "not one of the choices" in body and "value='keep me'" in body, body[-800:])
        check("nothing queued for an invalid send", not QUEUED)
        form = [("week", "First"), ("q2", "Tent"), ("q2", F.OTHER), ("q2" + F.OTHER, "rope"),
                ("q3", "$1,500"), ("q4", "4"), ("q5", "nothing"), ("q6", "")]
        r = await http.post(F.url(token), data=form)
        body = await r.text()
        check("valid: 200, 'Sent to Chip', answers shown", r.status == 200 and "Sent to Chip" in body
              and "Tent; Other: rope" in body, body[-600:])
        r = await http.post(F.url(token), data=form)
        check("a second send is refused (409)", r.status == 409 and "already sent" in await r.text())
        r = await http.get(F.url(token))
        check("after the send the page shows the answers read-only",
              r.status == 200 and "already sent" in (await r.text()) and "<form" not in (await r.text()))
        fid3, tok3, _ = F.create(ADMIN, SPEC, hours=1)
        c = sqlite3.connect(os.environ["CHIP_FORMS_DB"])
        c.execute("UPDATE forms SET expires=? WHERE id=?", (time.time() - 5, fid3))
        c.commit(); c.close()
        r = await http.get(F.url(tok3))
        check("expired: 410", r.status == 410 and "expired" in await r.text())
        r = await http.post(F.url(tok3), data=form)
        check("an expired form takes no send", r.status == 410)
        r = await http.post(F.url(token), data={"x": "y" * (F.MAX_BODY + 10)})
        check("an oversized body is refused (413)", r.status == 413)
    await runner.cleanup()

asyncio.run(server_checks())

print("the turn it becomes")
check("exactly one packet queued", len(QUEUED) == 1, QUEUED)
p = QUEUED[0] if QUEUED else {}
check("origin form, the owner as sender, a unique ts", p.get("origin") == "form" and p.get("sender") == ADMIN
      and p.get("ts") == f"form_F{fid}" and p.get("form_id") == fid)
txt = p.get("text", "")
check("fixed header, each question with its answer", txt.startswith(f"[Form F{fid} answered: Trip <planning>]")
      and "1. Which week?: First" in txt and "2. Bring: Tent; Other: rope" in txt and "3. Budget: 1500" in txt
      and "4. How keen: 4" in txt and "6. Name for it: (no answer)" in txt, txt)
check("undelivered until picked up", [r["id"] for r in F.undelivered()] == [fid])
F.mark_delivered(fid)
check("picked up -> never re-queued", F.undelivered() == [])

print("purpose handlers")
QUEUED.clear()
spec2 = {"title": "Trip", "questions": [{"type": "text", "label": "Where", "key": "where"}]}
fid4, tok4, _ = F.create(ADMIN, spec2, purpose="trip")
st, row4, _ = F.submit(tok4, {"where": "the coast"})
check("the handler gets the structured answers", st == "ok" and seen == [(ADMIN, {"where": "the coast"})], seen)
check("its result goes into the turn", "(Saved by code: saved 2 fields)" in QUEUED[-1]["text"])
fid5, tok5, _ = F.create(ADMIN, spec2, purpose="boom")
st, row5, _ = F.submit(tok5, {"where": "x"})
check("a failing handler: the answers still go, marked not saved", st == "ok" and
      "not saved (ZeroDivisionError" in QUEUED[-1]["text"])
F.set_on_submit(None)
fid6, tok6, _ = F.create(ADMIN, spec2)
F.submit(tok6, {"where": "y"})
check("with no callback (a restart) it waits for startup", fid6 in [r["id"] for r in F.undelivered()])

print("gates")
tok = send_gate.begin(ADMIN, "form_F99", False, "[Form F99 answered: x]", "form")
check("a form turn: memory edits that opt in are allowed", provenance.memory_edit_allowed(allow_form=True))
check("a form turn: Signal-only memory gates refuse", not provenance.memory_edit_allowed())
check("a form turn: Google writes refuse", not provenance.writes_allowed())
check("a form turn never counts as their Signal words (email_me's recent asks)",
      not [r for r in send_gate.recent_texts(ADMIN) if "Form F99" in r[2]])
send_gate.end(tok)
tok = send_gate.begin(ADMIN, 5, False, "hello", "signal")
check("a Signal turn: both still allowed", provenance.memory_edit_allowed()
      and provenance.memory_edit_allowed(allow_form=True))
send_gate.end(tok)
tok = send_gate.begin(ADMIN, 6, True, "note", "signal")
check("an internal turn: refused", not provenance.memory_edit_allowed(allow_form=True))
send_gate.end(tok)

print("the tool")
links = []
F.ADD_LINK = links.append
F.GATE = lambda: True
res = F.run("send_form", SPEC, ADMIN)
check("send_form makes a form and code adds the link", res.startswith("Form F") and len(links) == 1
      and "/f/" in links[0] and "tailnet only" in links[0], (res, links))
check("the tool's answer tells the model not to write the link", "Don't write the link" in res)
res = F.run("send_form", {"title": "x", "questions": []}, ADMIN)
check("a bad spec is refused with the reason", res.startswith("Not sent:") and len(links) == 1, res)
F.GATE = lambda: False
check("outside the person's own untainted turn: refused", F.run("send_form", SPEC, ADMIN) == F.REFUSED)

from skills import skill_loader, tool_calling  # noqa: E402
skill_loader.load(set(t["name"] for t in tool_calling.TOOL_DEFS))
check("the loader finds send_form", "send_form" in skill_loader.HANDLERS, skill_loader.ERRORS)
check("send_form is admin-tier only (not any_user)", "send_form" not in skill_loader.ANY_USER)

print("coordinator wiring (source)")
src = open(os.path.join(ROOT, "coordinator.py")).read()
check("startup connects forms and re-queues undelivered", "_forms.set_on_submit(message_queue.put_nowait)" in src
      and "_forms.undelivered()" in src)
check("the worker marks a form delivered", "_forms.mark_delivered(packet[\"form_id\"])" in src)
check("a waiting worker never takes a form turn as its answer",
      'if not packet.get("internal") and packet.get("origin") != "form":' in src)
check("the plain-language routers stay Signal-only", src.count('packet.get("origin") == "signal"') >= 5)
tsrc = open(os.path.join(ROOT, "skills", "tool_calling.py")).read()
check("memory_import stays Signal-only", "_memory_edit_ok(allow_form=False)" in tsrc)

if FAILS:
    print(f"\n{len(FAILS)} FAILED:")
    for f in FAILS:
        print("  -", f)
    sys.exit(1)
print("\nall passed")
