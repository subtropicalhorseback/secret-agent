"""
skills/forms.py — a form Chip sends as a one-time link (27 Dec 2026)
====================================================================
A survey page instead of a questionnaire in chat. Chip writes the questions (radio buttons, checkboxes, short or
long text, numbers, 1-5 scales), prefilled from what it already knows; the person corrects
them on their phone and presses Send; the answers arrive as their next message.

Transport: the take-the-wheel server (skills/takeover.py) on the Pi's tailnet address, plain
HTTP inside WireGuard; routes /f/<token>. One random token per form; only its sha256 is stored,
so forms survive restarts (takeover's own sessions live in memory). A form takes ONE submit:
reloading the page is fine, a second POST is refused, an expired form says so. Nothing is
deleted.

The submission becomes a turn with origin "form" (never "signal"): its text holds question
wording Chip wrote, so it must never satisfy a gate that matches the person's own words
(email_me, yes/confirmations, heal approvals, Drive phrases, command prefixes). Only
provenance.memory_edit_allowed(allow_form=True) admits it: memory tools and skills that opt in
(the job search, resumes) can save what the person answered.

A skill can own a form's purpose: forms.register_handler("job_profile", fn) gets the
structured answers by code before the turn (no model transcription), and its one-line result
goes into the turn. Such forms are made by the skill's code with forms.create(), never by the
send_form tool.

DB: data/memory/chip_forms.db (CHIP_FORMS_DB for tests).
"""
import asyncio
import hashlib
import html
import json
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)

TYPES = ("single", "multi", "text", "long", "number", "scale")
MAX_QUESTIONS = 30
MAX_OPTIONS = 12
MAX_LABEL = 300
MAX_TITLE = 120
MAX_INTRO = 1000
MAX_TEXT = 2000
MAX_BODY = 64 * 1024
DEFAULT_HOURS = 48
MAX_HOURS = 168
OTHER = "__other__"

HANDLERS = {}        # purpose -> fn(owner, answers, spec) -> one result line
_ON_SUBMIT = None    # the coordinator's callback: fn(packet) puts it on the message queue


def db_path():
    return os.getenv("CHIP_FORMS_DB") or os.path.join(_ROOT, "data", "memory", "chip_forms.db")


def connect(path=None):
    p = path or db_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    c = sqlite3.connect(p, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS forms (
        id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, title TEXT NOT NULL,
        spec TEXT NOT NULL, token_sha TEXT NOT NULL UNIQUE, purpose TEXT NOT NULL DEFAULT '',
        created REAL NOT NULL, expires REAL NOT NULL, opened REAL, submitted REAL,
        answers TEXT, result TEXT, delivered REAL)""")
    return c


def _sha(token):
    return hashlib.sha256(str(token).encode()).hexdigest()


def register_handler(purpose, fn):
    HANDLERS[purpose] = fn


def set_on_submit(fn):
    global _ON_SUBMIT
    _ON_SUBMIT = fn


# ─── the spec ─────────────────────────────────────────────────────────────────

class FormError(ValueError):
    pass


def _s(v, cap):
    return re.sub(r"\s+", " ", str(v or "")).strip()[:cap]


def normalize(spec):
    """A clean spec from what the model (or a skill) wrote; FormError says what's wrong."""
    if not isinstance(spec, dict):
        raise FormError("the form needs a title and questions")
    title = _s(spec.get("title"), MAX_TITLE)
    if not title:
        raise FormError("the form needs a title")
    qs = spec.get("questions")
    if not isinstance(qs, list) or not qs:
        raise FormError("the form needs at least one question")
    if len(qs) > MAX_QUESTIONS:
        raise FormError(f"at most {MAX_QUESTIONS} questions")
    out, keys = [], set()
    for i, q in enumerate(qs, 1):
        if not isinstance(q, dict):
            raise FormError(f"question {i} is not an object")
        typ = str(q.get("type") or "").lower()
        if typ not in TYPES:
            raise FormError(f"question {i}: type must be one of {', '.join(TYPES)}")
        label = _s(q.get("label"), MAX_LABEL)
        if not label:
            raise FormError(f"question {i} has no label")
        key = str(q.get("key") or f"q{i}").strip().lower()
        if not re.fullmatch(r"[a-z0-9_]{1,40}", key) or key in keys:
            key = f"q{i}"
        keys.add(key)
        item = {"key": key, "type": typ, "label": label, "required": bool(q.get("required"))}
        hint = _s(q.get("hint"), MAX_LABEL)
        if hint:
            item["hint"] = hint
        if typ in ("single", "multi"):
            opts = []
            for o in q.get("options") or []:
                o = _s(o, MAX_LABEL)
                if o and o not in opts:
                    opts.append(o)
            if len(opts) < (1 if typ == "multi" else 2):
                raise FormError(f"question {i} needs options")
            if len(opts) > MAX_OPTIONS:
                raise FormError(f"question {i}: at most {MAX_OPTIONS} options")
            item["options"] = opts
            item["other"] = bool(q.get("other"))
            if typ == "single":
                pre = _s(q.get("prefill"), MAX_LABEL)
                item["prefill"] = pre if pre in opts else ""
            else:
                many = q.get("prefill_many") or []
                if isinstance(many, str):
                    many = [many]
                item["prefill_many"] = [o for o in (_s(m, MAX_LABEL) for m in many) if o in opts]
        elif typ == "scale":
            n = q.get("points") or 5
            try:
                n = int(n)
            except (TypeError, ValueError):
                n = 5
            item["points"] = max(2, min(10, n))
            item["min_label"] = _s(q.get("min_label"), 60)
            item["max_label"] = _s(q.get("max_label"), 60)
            pre = str(q.get("prefill") or "").strip()
            item["prefill"] = pre if pre.isdigit() and 1 <= int(pre) <= item["points"] else ""
        elif typ == "number":
            pre = str(q.get("prefill") or "").strip().replace(",", "")
            try:
                float(pre)
                item["prefill"] = pre
            except ValueError:
                item["prefill"] = ""
        else:
            item["prefill"] = str(q.get("prefill") or "").strip()[:MAX_TEXT]
        out.append(item)
    return {"title": title, "intro": str(spec.get("intro") or "").strip()[:MAX_INTRO], "questions": out}


# ─── create / look up ─────────────────────────────────────────────────────────

def create(owner, spec, purpose="", hours=None, path=None, now=None):
    """Store a form; returns (form id, token, expires). The token is shown once (the link)."""
    clean = normalize(spec)
    now = now or time.time()
    try:
        hours = float(hours) if hours else DEFAULT_HOURS
    except (TypeError, ValueError):
        hours = DEFAULT_HOURS
    hours = max(1.0, min(MAX_HOURS, hours))
    token = secrets.token_urlsafe(24)
    c = connect(path)
    try:
        cur = c.execute("INSERT INTO forms (owner, title, spec, token_sha, purpose, created, expires) "
                        "VALUES (?,?,?,?,?,?,?)", (owner, clean["title"], json.dumps(clean), _sha(token),
                                                   purpose or "", now, now + hours * 3600))
        c.commit()
        return cur.lastrowid, token, now + hours * 3600
    finally:
        c.close()


def url(token):
    """The page's address: the take-the-wheel server's bound tailnet address."""
    from skills import takeover
    host, port = takeover._bound or (None, takeover.PORT)
    host = host or takeover._tailnet_ip() or "127.0.0.1"
    return f"http://{host}:{port}/f/{token}"


def by_token(token, path=None):
    c = connect(path)
    try:
        return c.execute("SELECT * FROM forms WHERE token_sha=?", (_sha(token),)).fetchone()
    finally:
        c.close()


def by_id(form_id, path=None):
    c = connect(path)
    try:
        return c.execute("SELECT * FROM forms WHERE id=?", (int(form_id),)).fetchone()
    finally:
        c.close()


def when(ts):
    d = datetime.fromtimestamp(ts)
    return d.strftime("%a %-d %b %-I:%M %p").replace("AM", "am").replace("PM", "pm")


# ─── answers ──────────────────────────────────────────────────────────────────

def _getall(data, key):
    try:
        return [str(v) for v in data.getall(key)]
    except (AttributeError, KeyError):
        v = data.get(key) if hasattr(data, "get") else None
        if v is None:
            return []
        return [str(x) for x in v] if isinstance(v, (list, tuple)) else [str(v)]


def validate(spec, data):
    """(answers {key: value}, errors {key: message}) from the posted fields."""
    answers, errors = {}, {}
    for q in spec["questions"]:
        k, typ = q["key"], q["type"]
        vals = _getall(data, k)
        other = (_getall(data, f"{k}{OTHER}") or [""])[0].strip()
        val = None
        if typ == "single":
            v = (vals or [""])[0]
            if v == OTHER and q.get("other"):
                if len(other) > MAX_TEXT:
                    errors[k] = "too long"
                val = f"Other: {other}" if other else None
                if not other:
                    errors[k] = "say what 'Other' is"
            elif v:
                if v not in q["options"]:
                    errors[k] = "not one of the choices"
                else:
                    val = v
        elif typ == "multi":
            picked = []
            for v in vals:
                if v == OTHER and q.get("other"):
                    if other:
                        picked.append(f"Other: {other[:MAX_TEXT]}")
                    else:
                        errors[k] = "say what 'Other' is"
                elif v in q["options"]:
                    if v not in picked:
                        picked.append(v)
                elif v:
                    errors[k] = "not one of the choices"
            val = picked or None
        elif typ == "scale":
            v = (vals or [""])[0].strip()
            if v:
                if v.isdigit() and 1 <= int(v) <= q["points"]:
                    val = int(v)
                else:
                    errors[k] = "pick a point on the scale"
        elif typ == "number":
            v = (vals or [""])[0].strip().replace(",", "").replace("$", "")
            if v:
                try:
                    f = float(v)
                    val = int(f) if f.is_integer() else f
                except ValueError:
                    errors[k] = "a number, please"
        else:
            v = (vals or [""])[0].strip()
            if len(v) > MAX_TEXT:
                errors[k] = f"at most {MAX_TEXT} characters"
            elif v:
                val = v
        if val is None and q.get("required") and k not in errors:
            errors[k] = "needed"
        answers[k] = val
    return answers, errors


def _fmt(v):
    if v is None or v == []:
        return "(no answer)"
    if isinstance(v, list):
        return "; ".join(str(x) for x in v)
    return str(v)


def turn_text(row):
    """The message the submission becomes: a fixed header, the result line, then each answer."""
    spec = json.loads(row["spec"])
    ans = json.loads(row["answers"] or "{}")
    lines = [f"[Form F{row['id']} answered: {row['title']}]",
             "(Their answers from the form you sent; what they chose or typed follows each question.)"]
    if row["result"]:
        lines.append(f"(Saved by code: {row['result']})")
    for i, q in enumerate(spec["questions"], 1):
        lines.append(f"{i}. {q['label']}: {_fmt(ans.get(q['key']))}")
    return "\n".join(lines)


def packet(row):
    return {"sender": row["owner"], "text": turn_text(row), "ts": f"form_F{row['id']}",
            "origin": "form", "form_id": row["id"]}


def submit(token, data, path=None, now=None):
    """(status, row, errors). status: ok | invalid | sent | expired | missing."""
    now = now or time.time()
    row = by_token(token, path)
    if row is None:
        return "missing", None, {}
    if row["submitted"]:
        return "sent", row, {}
    if row["expires"] < now:
        return "expired", row, {}
    spec = json.loads(row["spec"])
    answers, errors = validate(spec, data)
    if errors:
        return "invalid", row, errors
    c = connect(path)
    try:
        cur = c.execute("UPDATE forms SET submitted=?, answers=? WHERE id=? AND submitted IS NULL "
                        "AND expires>=?", (now, json.dumps(answers), row["id"], now))
        c.commit()
        if cur.rowcount != 1:
            row = c.execute("SELECT * FROM forms WHERE id=?", (row["id"],)).fetchone()
            return ("sent" if row["submitted"] else "expired"), row, {}
        result = ""
        fn = HANDLERS.get(row["purpose"]) if row["purpose"] else None
        if fn is not None:
            try:
                result = str(fn(row["owner"], answers, spec) or "")[:500]
            except Exception as e:
                result = f"not saved ({type(e).__name__}: {str(e)[:150]})"
            c.execute("UPDATE forms SET result=? WHERE id=?", (result, row["id"]))
            c.commit()
        row = c.execute("SELECT * FROM forms WHERE id=?", (row["id"],)).fetchone()
    finally:
        c.close()
    deliver(row)
    return "ok", row, {}


def deliver(row):
    """Hand the submission to the coordinator (its message queue). Without a callback (a
    restart in between, or a test) it waits for undelivered() at startup."""
    if _ON_SUBMIT is None:
        return False
    try:
        _ON_SUBMIT(packet(row))
        return True
    except Exception as e:
        print(f"⚠️ form F{row['id']} not queued: {e}")
        return False


def mark_delivered(form_id, path=None, now=None):
    c = connect(path)
    try:
        c.execute("UPDATE forms SET delivered=? WHERE id=? AND delivered IS NULL",
                  (now or time.time(), int(form_id)))
        c.commit()
    finally:
        c.close()


def undelivered(path=None):
    c = connect(path)
    try:
        return c.execute("SELECT * FROM forms WHERE submitted IS NOT NULL AND delivered IS NULL "
                         "ORDER BY id").fetchall()
    finally:
        c.close()


def _mark_opened(row, path=None):
    if row["opened"]:
        return
    c = connect(path)
    try:
        c.execute("UPDATE forms SET opened=? WHERE id=? AND opened IS NULL", (time.time(), row["id"]))
        c.commit()
    finally:
        c.close()


# ─── the page ─────────────────────────────────────────────────────────────────

e = html.escape

CSS = """
:root{color-scheme:light dark;--bg:#f7f7f5;--card:#fff;--ink:#1d1d1b;--muted:#6b6b66;--line:#dcdcd6;
--accent:#2f5d50;--err:#a33}
@media (prefers-color-scheme:dark){:root{--bg:#161615;--card:#22221f;--ink:#ecebe6;--muted:#a3a29b;
--line:#3a3a35;--accent:#7fb8a4;--err:#f08a8a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:17px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:640px;margin:0 auto;padding:20px 16px 48px}h1{font-size:1.35rem;margin:.2em 0 .4em}
.intro{color:var(--muted);white-space:pre-wrap;margin:0 0 1em}
fieldset{border:1px solid var(--line);border-radius:12px;background:var(--card);margin:0 0 14px;padding:14px}
legend{font-weight:600;padding:0 4px}.hint{color:var(--muted);font-size:.9rem;margin:.1em 0 .5em}
label.opt{display:flex;gap:10px;align-items:flex-start;padding:9px 4px;border-top:1px solid var(--line)}
label.opt:first-of-type{border-top:0}input[type=radio],input[type=checkbox]{width:22px;height:22px;
margin:1px 0 0;accent-color:var(--accent);flex:none}
input[type=text],input[type=number],textarea{width:100%;font:inherit;color:inherit;background:transparent;
border:1px solid var(--line);border-radius:8px;padding:9px}textarea{min-height:7em}
.other{margin-top:6px}.scale{display:flex;justify-content:space-between;gap:4px}
.scale label{display:flex;flex-direction:column;align-items:center;gap:4px;flex:1}
.ends{display:flex;justify-content:space-between;color:var(--muted);font-size:.85rem;margin-top:4px}
.err{color:var(--err);font-size:.9rem;margin-top:6px}button{width:100%;font:inherit;font-weight:600;
padding:14px;border:0;border-radius:12px;background:var(--accent);color:#fff}
@media (prefers-color-scheme:dark){button{color:#111}}
footer{color:var(--muted);font-size:.8rem;margin-top:18px;text-align:center}
dl{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:6px 14px}
dt{font-weight:600;margin-top:10px}dd{margin:2px 0 10px;white-space:pre-wrap}
"""

FOOTER = "A form from Chip, for you only. Never type a password or card number here."


def _shell(title, body):
    return ("<!doctype html><html lang=en><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{e(title)}</title><style>{CSS}</style></head><body><main>{body}"
            f"<footer>{e(FOOTER)}</footer></main></body></html>")


def _values(q, data):
    """What to show checked/filled: the posted values after an error, else the prefill."""
    k = q["key"]
    if data is not None:
        return _getall(data, k), (_getall(data, f"{k}{OTHER}") or [""])[0]
    if q["type"] == "multi":
        return list(q.get("prefill_many") or []), ""
    pre = q.get("prefill") or ""
    return ([pre] if pre != "" else []), ""


def _question(q, data, err):
    k, typ = q["key"], q["type"]
    vals, other = _values(q, data)
    req = " *" if q.get("required") else ""
    out = [f"<fieldset><legend>{e(q['label'])}{req}</legend>"]
    if q.get("hint"):
        out.append(f"<div class=hint>{e(q['hint'])}</div>")
    if typ in ("single", "multi"):
        kind = "radio" if typ == "single" else "checkbox"
        for o in q["options"]:
            chk = " checked" if o in vals else ""
            out.append(f"<label class=opt><input type={kind} name='{e(k)}' value='{e(o)}'{chk}>"
                       f"<span>{e(o)}</span></label>")
        if q.get("other"):
            chk = " checked" if OTHER in vals else ""
            out.append(f"<label class=opt><input type={kind} name='{e(k)}' value='{OTHER}'{chk}>"
                       f"<span>Other</span></label><input class=other type=text name='{e(k)}{OTHER}' "
                       f"maxlength={MAX_TEXT} value='{e(other)}' placeholder='Other (say what)'>")
    elif typ == "scale":
        out.append("<div class=scale>")
        for n in range(1, q["points"] + 1):
            chk = " checked" if str(n) in vals else ""
            out.append(f"<label><input type=radio name='{e(k)}' value='{n}'{chk}><span>{n}</span></label>")
        out.append("</div>")
        if q.get("min_label") or q.get("max_label"):
            out.append(f"<div class=ends><span>{e(q.get('min_label') or '')}</span>"
                       f"<span>{e(q.get('max_label') or '')}</span></div>")
    elif typ == "number":
        v = vals[0] if vals else ""
        out.append(f"<input type=text inputmode=decimal name='{e(k)}' value='{e(v)}'>")
    elif typ == "long":
        v = vals[0] if vals else ""
        out.append(f"<textarea name='{e(k)}' maxlength={MAX_TEXT}>{e(v)}</textarea>")
    else:
        v = vals[0] if vals else ""
        out.append(f"<input type=text name='{e(k)}' maxlength={MAX_TEXT} value='{e(v)}'>")
    if err:
        out.append(f"<div class=err>{e(err)}</div>")
    out.append("</fieldset>")
    return "".join(out)


def render_form(row, data=None, errors=None):
    spec = json.loads(row["spec"])
    errors = errors or {}
    parts = [f"<h1>{e(spec['title'])}</h1>"]
    if spec.get("intro"):
        parts.append(f"<p class=intro>{e(spec['intro'])}</p>")
    if errors:
        parts.append(f"<p class=err>Some answers need a look ({len(errors)}).</p>")
    parts.append("<form method=post>")
    parts.extend(_question(q, data, errors.get(q["key"])) for q in spec["questions"])
    parts.append(f"<button type=submit>Send to Chip</button></form>"
                 f"<p class=hint style='text-align:center'>One send. Good until {e(when(row['expires']))}.</p>")
    return _shell(spec["title"], "".join(parts))


def render_sent(row, just_now=False):
    spec = json.loads(row["spec"])
    ans = json.loads(row["answers"] or "{}")
    head = ("Sent to Chip. The answer comes on Signal." if just_now else
            "This form was already sent. Ask Chip for a new one to change anything.")
    items = "".join(f"<dt>{e(q['label'])}</dt><dd>{e(_fmt(ans.get(q['key'])))}</dd>"
                    for q in spec["questions"])
    return _shell(spec["title"], f"<h1>{e(spec['title'])}</h1><p class=intro>{e(head)}</p><dl>{items}</dl>")


def render_gone(expired=True):
    msg = ("This form has expired. Ask Chip for a new one." if expired else
           "This form link isn't valid. Ask Chip for a new one.")
    return _shell("Form", f"<h1>Form</h1><p class=intro>{e(msg)}</p>")


HEADERS = {"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
           "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'"}


def add_routes(app):
    from aiohttp import web

    def reply(body, status=200):
        return web.Response(text=body, status=status, content_type="text/html", headers=HEADERS)

    async def get_page(request):
        token = request.match_info.get("token", "")
        row = await asyncio.to_thread(by_token, token)
        if row is None:
            return reply(render_gone(False), 404)
        if row["submitted"]:
            return reply(render_sent(row))
        if row["expires"] < time.time():
            return reply(render_gone(True), 410)
        await asyncio.to_thread(_mark_opened, row)
        return reply(render_form(row))

    async def post_page(request):
        token = request.match_info.get("token", "")
        if (request.content_length or 0) > MAX_BODY:
            return reply(render_gone(False), 413)
        try:
            data = await request.post()
        except Exception:
            return reply(render_gone(False), 400)
        status, row, errors = await asyncio.to_thread(submit, token, data)
        if status == "missing":
            return reply(render_gone(False), 404)
        if status == "expired":
            return reply(render_gone(True), 410)
        if status == "sent":
            return reply(render_sent(row), 409)
        if status == "invalid":
            return reply(render_form(row, data, errors), 400)
        return reply(render_sent(row, just_now=True))

    app.add_routes([web.get("/f/{token}", get_page), web.post("/f/{token}", post_page)])


# ─── the tool ─────────────────────────────────────────────────────────────────

_Q = {"type": "object", "properties": {
    "type": {"type": "string", "enum": list(TYPES),
             "description": "single = radio buttons, multi = checkboxes, text = one line, long = a "
                            "paragraph, number, scale = 1..points"},
    "label": {"type": "string", "description": "the question, short"},
    "hint": {"type": "string", "description": "optional: one line under the question"},
    "key": {"type": "string", "description": "optional short id (a-z, 0-9, _)"},
    "options": {"type": "array", "items": {"type": "string"}, "description": "single/multi: the choices"},
    "other": {"type": "boolean", "description": "single/multi: add an 'Other' box"},
    "prefill": {"type": "string",
                "description": "what you already believe the answer is (single: one of the options; "
                               "text/long/number/scale: the value), so they only correct it"},
    "prefill_many": {"type": "array", "items": {"type": "string"},
                     "description": "multi: the options to pre-tick"},
    "required": {"type": "boolean"},
    "points": {"type": "integer", "description": "scale: number of points (default 5)"},
    "min_label": {"type": "string"}, "max_label": {"type": "string"}},
    "required": ["type", "label"]}

CHIP_TOOLS = [{
    "name": "send_form",
    "description": (
        "Send the person you're talking with a form to fill in on their phone: radio buttons, "
        "checkboxes, short or long text, numbers, 1-5 scales. Use it when you need several answers "
        "at once or they ask for a form or survey; don't run a questionnaire in chat. Prefill every "
        "question you can from what you already know, so they only correct it. Code adds the link "
        "to your reply (tailnet only, one send, good 48 hours by default): never write a link "
        "yourself. Their answers come back later as their next message, starting '[Form F<n> "
        "answered: ...]'. Never ask for passwords, card numbers or other secrets. Not for a job-search "
        "profile: job_search action profile_form makes that form, and its answers save straight into "
        "their profile."),
    "input_schema": {"type": "object", "properties": {
        "title": {"type": "string"},
        "intro": {"type": "string", "description": "optional: one or two lines at the top"},
        "questions": {"type": "array", "items": _Q},
        "expires_hours": {"type": "integer", "description": f"optional, 1-{MAX_HOURS}"}},
        "required": ["title", "questions"]},
}]

REFUSED = ("Not sent: a form goes only in a turn that starts with the person's own message and "
           "hasn't read outside content (web pages, mail). It can be sent in the next message.")


def _gate_ok():
    try:
        from skills import provenance
        return provenance.memory_edit_allowed(allow_form=True)
    except Exception:
        return False


GATE = _gate_ok          # tests replace it


def _add_link(line):
    from skills import send_gate
    return send_gate.add_note(line)


ADD_LINK = _add_link     # tests replace it


def run(name, a, sender, path=None):
    if name != "send_form":
        return f"unknown tool {name}"
    if not GATE():
        return REFUSED
    a = dict(a or {})
    try:
        fid, token, exp = create(sender, a, hours=a.get("expires_hours"), path=path)
    except FormError as ex:
        return f"Not sent: {ex}."
    ADD_LINK(f"Form: {url(token)} (tailnet only, one send, good until {when(exp)})")
    return (f"Form F{fid} made; code adds its link to the end of your reply. Say in one line what "
            f"it's for. Don't write the link or list the questions.")


async def chip_tool(name, tool_input, *, sender, tier, session):
    return await asyncio.to_thread(run, name, tool_input, sender)
