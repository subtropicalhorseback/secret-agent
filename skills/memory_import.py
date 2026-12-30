"""
skills/memory_import.py — apply the admin's response to a memory review
=======================================================================
29 Nov 2026. Chip's memory was collated into a reference PDF with
open questions (numbered A1, A2, …) and every statement tagged with the fact ids behind it.
The admin works through it elsewhere and sends back a response document. This
turns that response into exact memory changes, shows them, and applies them
only on a yes.

    propose(text)  -> a saved proposal: ops + a plain summary (nothing changed)
    apply(pid)     -> the ops, applied once (status flips + fact_history rows)

Response lines code reads as written (the format the admin was given):
    fix #123: <corrected statement>       drop #456 [, #457 …] [reason]
    add: <new fact>  /  add [B]: <fact>   keep A3   /   ok #789
    A1: <answer to question A1>           (free text: one model call per part
                                           turns answers into ops on that part's ids)
Code checks every op: the id exists and is the user's; an id replaced since the
review is followed to its current version (superseded_by); an id retired since
is skipped and said so; facts added after the review are listed as not covered.
"""
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from chip_config import ADMIN_NAME, WORKSPACE  # noqa: E402

REVIEW_DIR = os.getenv("CHIP_MEMORY_REVIEW_DIR") or f"{WORKSPACE}/data/archive/memory_review_20261129"
IMPORT_DIR = os.getenv("CHIP_MEMORY_IMPORT_DIR") or f"{WORKSPACE}/data/memory/imports"
REVIEW_CUTOFF = "2026-11-29T19:00:00"     # facts saved after this are not in the review
TAG = re.compile(r"\{\{\s*([0-9]{4}-[0-9]{2}-[0-9]{2})?\s*·?\s*([0-9,\s]*)\}\}")

RESPONSE_FORMAT = """Write the response as plain lines, one change per line:
  A1: <your answer to open question A1>          (any question, A1-H7)
  keep A3                                        (question A3: the current line is right)
  fix #123: <the corrected statement>            (#123 = a fact id from the grey tags)
  drop #456                                      (or: drop #456, #457 — no longer true / not worth keeping)
  add: <a new fact>                              (or add [B]: … to file it under part B)
  ok #789                                        (confirm a fact as correct; optional)
Anything else on a line is ignored. One fact per line; full sentences."""


def _context_db():
    from skills import tool_calling
    return tool_calling.CONTEXT_DB


def _groups():
    """{letter: (title, markdown)} from the archived review parts."""
    out = {}
    d = os.path.join(REVIEW_DIR, "out")
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if re.fullmatch(r"[A-Z]\.md", f):
            md = open(os.path.join(d, f), encoding="utf-8").read()
            m = re.match(r"#\s+(.+)", md)
            out[f[0]] = ((m.group(1).strip() if m else f[0]), md)
    return out


def questions(md):
    """Numbered open questions of one part, in order."""
    qs, inq = [], False
    for line in md.splitlines():
        if line.startswith("### "):
            inq = line[4:].strip().lower().startswith("open questions")
        elif line.startswith("## ") or line.startswith("# "):
            inq = False
        elif inq:
            m = re.match(r"^\s*(?:\d+\.|-)\s+(?:\*\*[A-Z]\d+\*\*\s*)?(.+)", line)
            if m:
                qs.append(m.group(1).strip())
    return qs


def part_ids(md):
    ids = set()
    for m in TAG.finditer(md):
        ids |= {int(x) for x in re.findall(r"\d+", m.group(2) or "")}
    return ids


def parse_lines(text):
    """Deterministic lines -> ops; answers to questions kept for the model."""
    ops, answers, ignored = [], {}, 0
    for raw in (text or "").splitlines():
        line = raw.strip().lstrip("•-*").strip()
        if not line:
            continue
        m = re.match(r"^(?:fix|correct|update)\s+#?(\d+)\s*[:\-–—]\s*(.+)$", line, re.I) or \
            re.match(r"^#(\d+)\s*[:\-–—]\s*(.+)$", line)
        if m:
            ops.append({"kind": "replace", "ids": [int(m.group(1))], "text": m.group(2).strip(), "src": line})
            continue
        m = re.match(r"^(?:drop|delete|retire|remove)\s+((?:#?\d+\s*(?:,|and)?\s*)+)(.*)$", line, re.I)
        if m:
            ids = [int(x) for x in re.findall(r"\d+", m.group(1))]
            ops.append({"kind": "retire", "ids": ids, "text": m.group(2).strip(" :-–—"), "src": line})
            continue
        m = re.match(r"^add(?:\s*\[([A-Z])\])?\s*[:\-–—]\s*(.+)$", line, re.I)
        if m:
            ops.append({"kind": "add", "ids": [], "text": m.group(2).strip(), "part": m.group(1), "src": line})
            continue
        m = re.match(r"^(?:ok|confirm(?:ed)?)\s+((?:#?\d+\s*,?\s*)+)$", line, re.I)
        if m:
            ops.append({"kind": "confirm", "ids": [int(x) for x in re.findall(r"\d+", m.group(1))],
                        "text": "", "src": line})
            continue
        m = re.match(r"^(?:keep|confirm)\s+([A-H]\d{1,2})\b", line, re.I)
        if m:
            answers[m.group(1).upper()] = "Keep: the current statement is right."
            continue
        m = re.match(r"^\*{0,2}([A-H]\d{1,2})\*{0,2}\s*[:\-–—.)]\s*(.+)$", line)
        if m:
            answers[m.group(1).upper()] = m.group(2).strip()
            continue
        ignored += 1
    return ops, answers, ignored


OPS_SCHEMA = {
    "type": "object",
    "properties": {"ops": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "question": {"type": "string"},
            "kind": {"type": "string", "enum": ["replace", "retire", "add", "no_change"]},
            "ids": {"type": "array", "items": {"type": "integer"}},
            "text": {"type": "string"},
            "why": {"type": "string"}},
        "required": ["question", "kind", "ids", "text", "why"],
        "additionalProperties": False}}},
    "required": ["ops"], "additionalProperties": False}


def _model_ops(letter, title, md, answers, json_call=None):
    """One call per part: the admin's answers -> ops on that part's fact ids."""
    qs = questions(md)
    lines = []
    for qid, ans in sorted(answers.items(), key=lambda kv: int(kv[0][1:])):
        n = int(qid[1:])
        q = qs[n - 1] if 0 < n <= len(qs) else "(question not found)"
        lines.append(f"{qid}. QUESTION: {q}\n    ANSWER: {ans}")
    prompt = (
        "You turn a person's answers to open questions about their stored memory into exact changes.\n"
        "Below is one part of their memory (each line ends with {{date · ids}}: the stored fact ids behind it), "
        "then the questions with their answers.\n\n"
        "For each answer give ops: 'replace' (ids of the stored facts the answer corrects, and ONE corrected "
        f"complete sentence about {ADMIN_NAME}), 'retire' (ids no longer true or not worth keeping), 'add' (a new fact "
        "sentence, ids empty) or 'no_change' (the answer confirms what is stored). Use only ids that appear "
        "in this part. Add nothing that is not in the answer. Keep numbers, names and dates exactly as the "
        "person gave them. Facts are complete third-person sentences, readable with no other context.\n\n"
        f"PART {letter}: {title}\n{md}\n\nANSWERS\n" + "\n".join(lines))
    if json_call:
        out = json_call(prompt, OPS_SCHEMA)
    else:
        from skills import llm
        out = llm.claude_json(prompt, OPS_SCHEMA, model=llm.OPUS, effort="medium", max_tokens=8000)
    return out.get("ops", [])


def _resolve(conn, fid, user):
    """Follow superseded_by to the fact that stands now. Returns (id|None, note)."""
    seen = set()
    cur = fid
    while cur and cur not in seen:
        seen.add(cur)
        row = conn.execute("SELECT user, coalesce(status,'active'), superseded_by FROM facts WHERE id=?",
                           (cur,)).fetchone()
        if not row:
            return None, f"#{fid}: no such fact"
        owner, status, nxt = row
        if (owner or "") != user:
            return None, f"#{fid}: not this user's fact"
        if status == "active":
            return cur, ("" if cur == fid else f"#{fid} was replaced since the review; using #{cur}")
        if status == "superseded" and nxt:
            cur = nxt
            continue
        return None, f"#{fid}: already {status} since the review — skipped"
    return None, f"#{fid}: replacement chain loops — skipped"


def propose(text, user=None, json_call=None, source=""):
    """Build and save a proposal. Nothing in memory changes."""
    user = user or ADMIN_NAME.lower()
    ops, answers, ignored = parse_lines(text)
    groups = _groups()
    notes = []
    by_part = {}
    for qid, ans in answers.items():
        by_part.setdefault(qid[0], {})[qid] = ans
    for letter, ans in sorted(by_part.items()):
        if letter not in groups:
            notes.append(f"answers for part {letter} skipped: no such part")
            continue
        title, md = groups[letter]
        allowed = part_ids(md)
        try:
            for op in _model_ops(letter, title, md, ans, json_call):
                if op["kind"] == "no_change":
                    continue
                bad = [i for i in op["ids"] if i not in allowed]
                if bad:
                    notes.append(f"{op['question']}: ids {bad} are not in part {letter} — op dropped")
                    continue
                ops.append({"kind": op["kind"], "ids": op["ids"], "text": op["text"].strip(),
                            "src": f"{op['question']}: {ans.get(op['question'], '')[:200]}",
                            "why": op.get("why", "")})
        except Exception as e:
            notes.append(f"part {letter}: could not read the answers ({type(e).__name__}) — none applied")
    conn = sqlite3.connect(_context_db())
    try:
        final = []
        for op in ops:
            if op["kind"] == "add":
                if len(op["text"]) > 5:
                    final.append(op)
                continue
            ids, kept = [], []
            for fid in op["ids"]:
                cur, note = _resolve(conn, fid, user)
                if note:
                    notes.append(note)
                if cur:
                    kept.append(cur)
            if not kept:
                continue
            if op["kind"] == "replace" and len(op["text"]) <= 5:
                notes.append(f"{op['src'][:60]}: replace with no text — skipped")
                continue
            was = {i: (conn.execute("SELECT content FROM facts WHERE id=?", (i,)).fetchone() or [""])[0][:160]
                   for i in sorted(set(kept))}
            final.append(dict(op, ids=sorted(set(kept)), was=was))
        newer = conn.execute("SELECT id, substr(content,1,100) FROM facts WHERE user=? AND confirmed=1 AND "
                             "coalesce(status,'active')='active' AND created_at > ? ORDER BY id",
                             (user, REVIEW_CUTOFF)).fetchall()
    finally:
        conn.close()
    pid = datetime.now().strftime("%Y%m%d-%H%M%S")
    prop = {"id": pid, "user": user, "source": source, "created": datetime.now().isoformat(timespec="seconds"),
            "ops": final, "notes": notes, "ignored_lines": ignored,
            "not_covered": [{"id": i, "text": t} for i, t in newer], "applied_at": None}
    os.makedirs(IMPORT_DIR, exist_ok=True)
    json.dump(prop, open(os.path.join(IMPORT_DIR, f"{pid}.json"), "w"), indent=1)
    return prop


def summary(prop, limit=40):
    k = {}
    for op in prop["ops"]:
        k[op["kind"]] = k.get(op["kind"], 0) + 1
    head = (f"Memory import {prop['id']}: {k.get('replace', 0)} to replace, {k.get('retire', 0)} to retire, "
            f"{k.get('add', 0)} to add, {k.get('confirm', 0)} confirmed.")
    lines = [head]
    for op in prop["ops"][:limit]:
        ids = ", ".join(f"#{i}" for i in op["ids"])
        was = "; ".join(f"#{i} was: {t}" for i, t in (op.get("was") or {}).items())
        if op["kind"] == "replace":
            lines.append(f"- replace {ids} with: {op['text'][:160]}" + (f"\n    ({was})" if was else ""))
        elif op["kind"] == "retire":
            lines.append(f"- retire {ids}" + (f" ({op['text'][:80]})" if op["text"] else "")
                         + (f"\n    ({was})" if was else ""))
        elif op["kind"] == "add":
            lines.append(f"- add: {op['text'][:160]}")
    if len(prop["ops"]) > limit:
        lines.append(f"…and {len(prop['ops']) - limit} more (full list in data/memory/imports/{prop['id']}.json)")
    if prop["notes"]:
        lines.append("Notes: " + "; ".join(prop["notes"][:12]))
    if prop["not_covered"]:
        lines.append(f"{len(prop['not_covered'])} facts saved after the review aren't covered by it and stay as they are.")
    if prop.get("ignored_lines"):
        lines.append(f"{prop['ignored_lines']} line(s) in the response weren't changes and were ignored.")
    return "\n".join(lines)


def load(pid):
    return json.load(open(os.path.join(IMPORT_DIR, f"{os.path.basename(pid)}.json")))


def apply(pid):
    """Apply a saved proposal once. Returns a result line."""
    prop = load(pid)
    if prop.get("applied_at"):
        return f"Memory import {pid} was already applied at {prop['applied_at']}."
    user, now = prop["user"], datetime.now().isoformat(timespec="seconds")
    conn = sqlite3.connect(_context_db())
    done = {"replace": 0, "retire": 0, "add": 0, "confirm": 0, "skipped": 0}
    try:
        for op in prop["ops"]:
            if op["kind"] == "add":
                conn.execute("INSERT INTO facts (content, confirmed, created_at, valid_from, status, source, user) "
                             "VALUES (?, 1, ?, ?, 'active', 'review_import', ?)", (op["text"], now, now, user))
                conn.execute("INSERT INTO fact_history (fact_id, old_content, new_content, changed_at, change_type, "
                             "changed_by) VALUES (NULL, NULL, ?, ?, 'insert', 'review_import')", (op["text"], now))
                done["add"] += 1
                continue
            live = []
            for fid in op["ids"]:
                cur, _ = _resolve(conn, fid, user)
                if cur:
                    live.append(cur)
                else:
                    done["skipped"] += 1
            if op["kind"] == "confirm":
                done["confirm"] += len(live)
                continue
            if op["kind"] == "replace" and live:
                new = conn.execute("INSERT INTO facts (content, confirmed, created_at, valid_from, status, source, "
                                   "user) VALUES (?, 1, ?, ?, 'active', 'review_import', ?)",
                                   (op["text"], now, now, user)).lastrowid
                for fid in live:
                    old = conn.execute("SELECT content FROM facts WHERE id=?", (fid,)).fetchone()[0]
                    conn.execute("UPDATE facts SET status='superseded', superseded_by=?, updated_at=? WHERE id=?",
                                 (new, now, fid))
                    conn.execute("INSERT INTO fact_history (fact_id, old_content, new_content, changed_at, "
                                 "change_type, changed_by) VALUES (?,?,?,?,'supersede','review_import')",
                                 (fid, old, op["text"], now))
                done["replace"] += 1
            elif op["kind"] == "retire":
                for fid in live:
                    old = conn.execute("SELECT content FROM facts WHERE id=?", (fid,)).fetchone()[0]
                    conn.execute("UPDATE facts SET status='archived', updated_at=? WHERE id=?", (now, fid))
                    conn.execute("INSERT INTO fact_history (fact_id, old_content, new_content, changed_at, "
                                 "change_type, changed_by) VALUES (?,?,?,?,'archive','review_import')",
                                 (fid, old, op.get("text") or "retired in review", now))
                    done["retire"] += 1
        conn.commit()
    finally:
        conn.close()
    prop["applied_at"] = now
    prop["result"] = done
    json.dump(prop, open(os.path.join(IMPORT_DIR, f"{prop['id']}.json"), "w"), indent=1)
    return (f"Memory import {pid} applied: {done['replace']} replaced, {done['retire']} retired, "
            f"{done['add']} added" + (f", {done['skipped']} skipped (changed since)" if done["skipped"] else "")
            + ". Every change is in the history table.")


CONVERT_SCHEMA = {
    "type": "object",
    "properties": {
        "entries": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "title": {"type": "string"},
                "answered": {"type": "boolean"},
                "lines": {"type": "array", "items": {"type": "string"}}},
            "required": ["ref", "title", "answered", "lines"], "additionalProperties": False}}},
    "required": ["entries"], "additionalProperties": False}


def convert_review_response(text, json_call=None):
    """A free-form review document (entries with 'Chip: … (#ids)', another
    source's view, and the admin's answer after '-->') -> importer lines.
    Returns (lines_text, unanswered[(ref, title)])."""
    prompt = (
        "Below is a person's review of what their assistant (Chip) remembers about them. Each numbered entry "
        "quotes Chip's record (with fact ids like #107 or question numbers like A7), sometimes another source's "
        "view, and then — on a line starting '-->' — the person's own answer. Turn it into change lines:\n"
        "- An entry WITH a '-->' answer and fact ids: 'fix #<first id>: <one corrected, complete third-person "
        f"sentence about {ADMIN_NAME} that states the answer AND keeps every other detail Chip's record gives that the "
        "answer doesn't change>' and 'drop #<id>' only for cited ids that say nothing but the outdated point. "
        "If the answer adds to a record rather than correcting it, use 'add: <sentence>' and leave the record.\n"
        "- An entry with a '-->' answer, a question number and no fact ids: '<question>: <the answer>'.\n"
        "- An entry with a '-->' answer and neither: 'add: <one complete sentence>'.\n"
        "- The section of things the other source has that Chip doesn't (if present): 'add: <one complete "
        "sentence>' per item, keeping the dates and names given; an inline '-->' there is the person's own "
        "update to that item.\n"
        "- An entry WITHOUT a '-->' answer: answered=false and no lines (the person did not rule on it).\n"
        "Only the person's answers and the listed items count; never adopt the other source's view where the "
        "person did not answer. Keep numbers, names and dates exactly. Sentences must read on their own, with "
        "no reference to 'the review' or 'Claude'.\n\nREVIEW\n" + text)
    if json_call:
        out = json_call(prompt, CONVERT_SCHEMA)
    else:
        from skills import llm
        out = llm.claude_json(prompt, CONVERT_SCHEMA, model=llm.OPUS, effort="medium", max_tokens=12000)
    lines, unanswered = [], []
    for e in out.get("entries", []):
        if e.get("answered") or e.get("lines"):
            lines += [ln.strip() for ln in e.get("lines", []) if ln.strip()]
        else:
            unanswered.append((e.get("ref", ""), e.get("title", "")))
    return "\n".join(lines), unanswered
