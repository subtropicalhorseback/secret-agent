"""
skills/herd/drafts.py — herd notes from the household, held for the admin's OK
==============================================================================
The others in the household can text Chip what they see or do with the
animals as it happens, and the admin approves before anything goes in the
herd book.

  - herd_log from anyone but the admin's own phone becomes a draft here. The
    entry is checked by the same code as a real write (a log_event that is
    rolled back), so "needs a dose" reaches the sender at the chute, not the
    admin hours later. Each draft gets an id H<n>.
  - Once the newest unlisted draft is QUIET_MIN old (or the oldest is
    MAX_WAIT_MIN old, so steady logging can't hold it back), the coordinator's
    60 s beat sends him ONE message listing what is waiting: the same entry
    on several tags is one line.
  - His whole-message reply, from his own Signal message only and only while
    drafts are waiting: approve all (the last list only) · approve H7 H9 ·
    drop H10 · H8 dose 2 ml (edit a field; still waits) · herd drafts.
    Approving writes through store.log_event again (checked again), and each
    sender then gets one line saying what became of their notes (his edits shown).
Nothing is deleted; a draft ends logged, dropped or refused, with who decided.
Single-id forms always carry the H, so "approve 3" stays a heal decision.
"""
import json
import os
import re
import sqlite3
from datetime import date, datetime, timedelta

from skills.herd import store

QUIET_MIN = 30
MAX_WAIT_MIN = 120
MSG_CAP = 2400
FIELDS = ("date", "tag", "kind", "value", "unit", "product", "dose", "note")


def _admin():
    from chip_config import ADMIN_NAME
    return ADMIN_NAME


def _now():
    return datetime.now()


def _conn():
    """None while there is no herd book (the beat must never create it)."""
    if not os.path.exists(store.db_path()):
        return None
    return store.connect()


def _waiting():
    """Pending drafts, read-only: the beat and every admin message look here
    first, so nothing opens the book for writing unless there is work."""
    c = store._read_only()
    if c is None:
        return []
    try:
        return c.execute("SELECT * FROM drafts WHERE status='pending' ORDER BY id").fetchall()
    except sqlite3.Error:
        return []
    finally:
        c.close()


def _label(conn, tag):
    a = store.get(conn, tag)
    return f"tag {tag}" + (f" {a['name']}" if a is not None and a["name"] else "")


def _check(conn, e, today=None):
    """The entry as the book would hold it, or HerdError. Nothing is kept."""
    try:
        row = dict(store.log_event(conn, e, "draft-check", today))
    finally:
        conn.rollback()
    return {k: row[k] for k in FIELDS}


def _what(p):
    """The entry without its animal: '2030-01-15 treatment Acme Wormer, 3 ml'."""
    return store.event_line(p)


def make(conn, e, who, phone="", today=None):
    """Check one herd_log entry and hold it. Returns (id, line) or raises HerdError."""
    p = _check(conn, e, today)
    line = f"{_label(conn, p['tag'])}: {_what(p)}"
    cur = conn.execute("INSERT INTO drafts (created_at, who, phone, payload, line, first_line) "
                       "VALUES (?,?,?,?,?,?)",
                       (_now().isoformat(timespec="seconds"), who or "someone", phone or "",
                        json.dumps(p, ensure_ascii=False), line, line))
    conn.commit()
    return cur.lastrowid, line


def _pending(conn):
    return conn.execute("SELECT * FROM drafts WHERE status='pending' ORDER BY id").fetchall()


def _clock(iso):
    t = datetime.fromisoformat(iso)
    return t.strftime("%-I:%M %p").replace(":00 ", " ").lower()


def _listing(conn, rows):
    """Lines for the admin, one per group of the same entry from the same person."""
    groups = {}
    for r in rows:
        p = json.loads(r["payload"])
        key = (r["who"], json.dumps({k: p[k] for k in FIELDS if k != "tag"}, sort_keys=True))
        groups.setdefault(key, []).append((r, p))
    out = []
    for (who, _), items in groups.items():
        ids = ", ".join(f"H{r['id']}" for r, _ in items)
        t0, t1 = _clock(items[0][0]["created_at"]), _clock(items[-1][0]["created_at"])
        when = t0 if t0 == t1 else f"{t0}-{t1}"
        animals = "; ".join(_label(conn, p["tag"]) for _, p in items)
        out.append(f"{ids} ({who}, {when}): {animals} — {_what(items[0][1])}")
    return out


def _message(conn, rows, head):
    lines = [head]
    for ln in _listing(conn, rows):
        if sum(len(x) + 1 for x in lines) + len(ln) > MSG_CAP:
            lines.append("(more waiting: say herd drafts)")
            break
        lines.append(ln)
    first = f"H{rows[0]['id']}"
    lines.append(f"Reply: approve all · approve {first} · drop {first} · {first} dose 2 ml")
    return "\n".join(lines)


def _list(conn, rows, head, now):
    stamp = now.isoformat(timespec="seconds")
    conn.executemany("UPDATE drafts SET listed_at=? WHERE id=?", [(stamp, r["id"]) for r in rows])
    conn.commit()
    return _message(conn, rows, head)


def announce(now=None):
    """The admin's one message about waiting drafts, when due; else None."""
    now = now or _now()
    new = [r for r in _waiting() if not r["listed_at"]]
    if not new:
        return None
    newest = max(datetime.fromisoformat(r["created_at"]) for r in new)
    oldest = min(datetime.fromisoformat(r["created_at"]) for r in new)
    if now - newest < timedelta(minutes=QUIET_MIN) and now - oldest < timedelta(minutes=MAX_WAIT_MIN):
        return None
    conn = _conn()
    if conn is None:
        return None
    try:
        rows = _pending(conn)
        return _list(conn, rows, f"Herd notes waiting for your OK ({len(rows)}):", now)
    finally:
        conn.close()


# ─── the admin's reply ───────────────────────────────────────────────────────

_IDS = r"h\d+(?:\s*(?:,|and|&)?\s*h\d+)*"
_VERB = {"approve": "approve", "approved": "approve", "ok": "approve", "log": "approve",
         "drop": "drop", "reject": "drop", "rejected": "drop"}


def parse_reply(text):
    """An action tuple when the WHOLE message is a herd-drafts decision and
    drafts are waiting (or a 'herd drafts' list request); else None."""
    t = re.sub(r"\s+", " ", (text or "").strip().lower())
    t = re.sub(r"[.!]+$", "", t).strip()
    if not t or len(t) > 120:
        return None
    if re.fullmatch(r"herd:? (?:drafts|notes)", t):
        return ("list",)
    rows = _waiting()
    if not rows:
        return None
    m = re.fullmatch(rf"({'|'.join(_VERB)}) all", t)
    if m:
        last = max(r["listed_at"] for r in rows)
        ids = [r["id"] for r in rows if last and r["listed_at"] == last]
        return (_VERB[m.group(1)], ids) if ids else None
    m = re.fullmatch(rf"({'|'.join(_VERB)}) ({_IDS})", t)
    if m:
        return (_VERB[m.group(1)], [int(x) for x in re.findall(r"h(\d+)", m.group(2))])
    m = re.fullmatch(r"h(\d+):? (date|tag|value|unit|product|dose|note) (.+)", t)
    if m and any(r["id"] == int(m.group(1)) for r in rows):
        # the value as he typed it (case kept), from the original text
        raw = re.sub(r"\s+", " ", text.strip())
        val = re.split(rf"(?i)\b{m.group(2)}\b\s*", raw, maxsplit=1)[-1].rstrip(".! ")
        return ("edit", int(m.group(1)), m.group(2), val)
    return None


def apply_reply(action, now=None, today=None):
    """Carry out a parsed reply; returns the one reply line(s) for the admin."""
    return apply(action, now, today)[0]


def apply(action, now=None, today=None):
    """(reply for the admin, {sender phone: one notice}) — the others hear
    what became of their notes once they are settled."""
    now = now or _now()
    conn = _conn()
    if conn is None:
        return "There is no herd book yet.", {}
    try:
        if action[0] == "list":
            rows = _pending(conn)
            if not rows:
                return "No herd notes are waiting.", {}
            return _list(conn, rows, f"Herd notes waiting for your OK ({len(rows)}):", now), {}
        if action[0] == "edit":
            return _edit(conn, *action[1:], today=today), {}
        return _decide(conn, action[0], action[1], now, today)
    finally:
        conn.close()


def _notices(conn, ids):
    """One line per sender about the notes just decided, the final wording shown."""
    from chip_config import ADMIN_PHONE
    by = _admin()
    per = {}
    for hid in ids:
        r = _row(conn, hid)
        if r is None or r["status"] == "pending" or not r["phone"] or r["phone"] == ADMIN_PHONE:
            continue
        edited = " (his edit)" if r["first_line"] and r["first_line"] != r["line"] else ""
        what = {"logged": "logged", "dropped": "dropped", "refused": "could not be logged"}[r["status"]]
        extra = f" ({r['result']})" if r["status"] == "refused" else ""
        per.setdefault(r["phone"], []).append(f"H{hid} {what}: {r['line']}{edited}{extra}")
    return {ph: f"{by} has gone through your herd notes. " + " ".join(f"{x}." for x in xs)
            for ph, xs in per.items()}


def _row(conn, hid):
    return conn.execute("SELECT * FROM drafts WHERE id=?", (hid,)).fetchone()


def _decide(conn, verb, ids, now, today):
    stamp, by = now.isoformat(timespec="seconds"), _admin()
    done, out = [], []
    for hid in ids:
        r = _row(conn, hid)
        if r is None:
            out.append(f"H{hid}: no such note.")
            continue
        if r["status"] != "pending":
            out.append(f"H{hid} was already {r['status']}.")
            continue
        if verb == "drop":
            conn.execute("UPDATE drafts SET status='dropped', decided_at=?, decided_by=? WHERE id=?",
                         (stamp, by, hid))
            conn.commit()
            done.append(f"H{hid}")
            continue
        p = json.loads(r["payload"])
        try:
            e = store.log_event(conn, p, f"draft:H{hid} from {r['who']}, approved by {by}", today)
            conn.execute("UPDATE drafts SET status='logged', decided_at=?, decided_by=?, result=? WHERE id=?",
                         (stamp, by, f"event {e['id']}", hid))
            conn.commit()
            done.append(f"H{hid}")
        except store.HerdError as ex:
            conn.rollback()
            conn.execute("UPDATE drafts SET status='refused', decided_at=?, decided_by=?, result=? WHERE id=?",
                         (stamp, by, str(ex), hid))
            conn.commit()
            out.append(f"H{hid} not logged: {ex}")
    head = ""
    if done:
        head = ("Logged in the herd book: " if verb == "approve" else "Dropped: ") + ", ".join(done) + "."
    left = len(_pending(conn))
    tail = f" {left} still waiting." if left else ""
    notices = _notices(conn, ids)
    told = ""
    if notices:
        from chip_config import name_by_phone
        told = " Told " + " and ".join(name_by_phone(ph, "them") for ph in notices) + "."
    return " ".join(x for x in [head] + out if x) + tail + told, notices


def _edit(conn, hid, field, value, today=None):
    r = _row(conn, hid)
    if r is None or r["status"] != "pending":
        return f"H{hid} isn't waiting."
    p = json.loads(r["payload"])
    p[field] = value
    try:
        p = _check(conn, p, today)
    except store.HerdError as ex:
        return f"H{hid} unchanged: {ex}"
    line = f"{_label(conn, p['tag'])}: {_what(p)}"
    conn.execute("UPDATE drafts SET payload=?, line=? WHERE id=?", (json.dumps(p, ensure_ascii=False), line, hid))
    conn.commit()
    return f"H{hid} now: {line}. Still waiting: approve H{hid}, or approve all."
