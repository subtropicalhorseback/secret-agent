"""
skills/brief_tools.py — the morning brief's read-only tools (spec 6.4)
=====================================================================
brief_history: recurrence counts, a reading series as a compact table, and
matching past sentences with their claim ids. brief_status: per run, status
and delivery, gaps by kind, validator outcomes (C4 log-only hits included),
rejected claims by reason, wall time per stage, and cost per stage and model.
brief_read (3 Dec 2026): the brief itself as delivered, Context notes
included, so a question about it is answered from its text. detail adds the editor's threads and
same-event merges and the gaps.
Admin-only (skill default); never writes.
"""
import json
from datetime import date, datetime, timedelta

S = {"type": "string"}
CHIP_TOOLS = [
    {"name": "brief_history",
     "description": ("Morning-brief history: how often an entity has come up, a reading series (e.g. "
                     "futures.<name>, ams.<name>, drought.d1, wx.high) as a table, and past brief "
                     "sentences matching an entity or interest. Read-only."),
     "input_schema": {"type": "object", "properties": {"entity": S, "interest": S, "series": S, "start": S,
                                                       "end": S, "limit": {"type": "integer"}}}},
    {"name": "brief_status",
     "description": ("The last morning-brief runs: status, delivery, gaps, validator outcomes, rejected "
                     "claims, wall time per stage and cost. Read-only."),
     "input_schema": {"type": "object", "properties": {"n": {"type": "integer"}}}},
    {"name": "brief_read",
     "description": ("The text of a morning brief as it was delivered (default: today's), every section "
                     "with its paragraphs, outlet tags and Context notes. Use it before discussing or "
                     "critiquing a brief. detail=true adds the editor's threads, same-event merges and the "
                     "run's gaps. Read-only."),
     "input_schema": {"type": "object", "properties": {"date": {"type": "string", "description": "YYYY-MM-DD"},
                                                       "detail": {"type": "boolean"}}}},
]

READ_CAP = 24000


def read(a, days_dir=None):
    """The day file up to its "Selected claims" section (what was delivered);
    with detail, the Editor and Gaps sections too (never the claim list)."""
    import os
    import re
    if days_dir is None:
        from skills.brief import pipeline
        days_dir = os.path.join(pipeline.data_dir(), "days")
    day = str(a.get("date") or date.today().isoformat()).strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return "Give the date as YYYY-MM-DD."
    path = os.path.join(days_dir, f"{day}.md")
    if not os.path.exists(path):
        have = sorted(f[:-3] for f in os.listdir(days_dir) if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.md", f)) \
            if os.path.isdir(days_dir) else []
        return f"No brief for {day}." + (f" Latest: {', '.join(have[-5:])}." if have else "")
    text = open(path, encoding="utf-8").read()
    parts = re.split(r"(?m)^(?=## )", text)
    brief, extra, seen_claims = [], [], False
    for part in parts:
        if part.startswith("## Selected claims"):
            seen_claims = True
            continue
        if not seen_claims:
            brief.append(part)
        elif a.get("detail") and part.startswith(("## Editor", "## Gaps")):
            extra.append(part)
    out = f"Morning brief, {day} (as delivered):\n\n" + "".join(brief).strip()
    if extra:
        out += "\n\n" + "".join(extra).strip()
    return out if len(out) <= READ_CAP else out[:READ_CAP] + f"\n[cut at {READ_CAP:,} characters]"



def history(a, conn=None):
    from skills.grounded import entities, store
    c = conn or store.connect()
    limit = max(1, min(int(a.get("limit") or 20), 100))
    end = a.get("end") or date.today().isoformat()
    start = a.get("start") or (date.fromisoformat(end) - timedelta(days=30)).isoformat()
    out = []
    if a.get("series"):
        # futures.<name> also lists its contract series, futures.<name>:<contract> (6 Dec 2026); unit = contract
        rows = c.execute("SELECT as_of, value, value_text, unit, source_id FROM readings WHERE (series=? OR "
                         "series LIKE ?) AND as_of BETWEEN ? AND ? ORDER BY as_of, unit",
                         (a["series"], a["series"] + ":%", start, end)).fetchall()
        out.append(f"{a['series']} ({len(rows)} readings):")
        out += [f"  {r['as_of']}  {r['value'] if r['value'] is not None else r['value_text']} {r['unit'] or ''}"
                f"  [{r['source_id']}]" for r in rows[-limit:]]
    if a.get("entity"):
        eid = entities.find(c, a["entity"])
        if eid:
            n = c.execute("SELECT COUNT(DISTINCT s.claim_id) FROM brief_claim_scores s JOIN claim_entities ce ON "
                          "ce.claim_id=s.claim_id JOIN runs r ON r.run_id=s.run_id WHERE ce.entity_id=? AND "
                          "s.eligible=1 AND r.run_date BETWEEN ? AND ?", (eid, start, end)).fetchone()[0]
            out.append(f"{a['entity']}: {n} eligible items {start} to {end}")
            rows = c.execute("SELECT ds.text, ds.claim_ids_json, r.run_date FROM draft_sentences ds JOIN drafts d ON "
                             "d.draft_id=ds.draft_id JOIN runs r ON r.run_id=d.run_id WHERE d.product='brief' AND "
                             "ds.text LIKE ? AND r.run_date BETWEEN ? AND ? ORDER BY r.run_date DESC LIMIT ?",
                             (f"%{a['entity']}%", start, end, limit)).fetchall()
            out += [f"  {r['run_date']}: {r['text']} (claims {json.loads(r['claim_ids_json'])})" for r in rows]
        else:
            out.append(f"{a['entity']}: not a known entity")
    if a.get("interest"):
        rows = c.execute("SELECT ds.text, ds.claim_ids_json, r.run_date FROM draft_sentences ds JOIN drafts d ON "
                         "d.draft_id=ds.draft_id JOIN runs r ON r.run_id=d.run_id WHERE d.product='brief' AND "
                         "ds.section_id=? AND r.run_date BETWEEN ? AND ? ORDER BY r.run_date DESC LIMIT ?",
                         (a["interest"], start, end, limit)).fetchall()
        out.append(f"{a['interest']}: {len(rows)} sentences")
        out += [f"  {r['run_date']}: {r['text']} (claims {json.loads(r['claim_ids_json'])})" for r in rows]
    return "\n".join(out) or "Name an entity, an interest or a series."


def status(a, conn=None, log_path=None):
    from skills.grounded import cost, store
    c = conn or store.connect()
    n = max(1, min(int(a.get("n") or 7), 30))
    runs = c.execute("SELECT * FROM runs WHERE product='brief' ORDER BY started_at DESC LIMIT ?", (n,)).fetchall()
    if not runs:
        return "No morning-brief runs yet."
    out = []
    for r in runs:
        rid = r["run_id"]
        dl = c.execute("SELECT de.channel, de.status FROM deliveries de JOIN drafts d ON d.draft_id=de.draft_id "
                       "WHERE d.run_id=?", (rid,)).fetchall()
        gaps = c.execute("SELECT kind, COUNT(*) n FROM gaps WHERE run_id=? GROUP BY kind", (rid,)).fetchall()
        val = c.execute("SELECT rule, mode, outcome, COUNT(*) n FROM validator_log WHERE run_id=? AND outcome != 'pass' "
                        "GROUP BY rule, mode, outcome", (rid,)).fetchall()
        rej = c.execute("SELECT reject_reason, COUNT(*) n FROM claims WHERE run_id=? AND status='rejected' "
                        "GROUP BY reject_reason", (rid,)).fetchall()
        steps = c.execute("SELECT stage, status, started_at, finished_at FROM run_steps WHERE run_id=? "
                          "ORDER BY started_at", (rid,)).fetchall()

        def secs(s):
            try:
                return int((datetime.fromisoformat(s["finished_at"]) - datetime.fromisoformat(s["started_at"]))
                           .total_seconds())
            except Exception:
                return None
        out.append(f"{r['run_date']} {r['status']} · delivery: "
                   + (", ".join(f"{x['channel']} {x['status']}" for x in dl) or "none")
                   + " · gaps: " + (", ".join(f"{g['kind']} {g['n']}" for g in gaps) or "none")
                   + " · validators: " + (", ".join(f"{v['rule']}({v['mode']}) {v['outcome']} {v['n']}" for v in val)
                                          or "all pass")
                   + " · rejected: " + (", ".join(f"{x['reject_reason']} {x['n']}" for x in rej) or "none")
                   + " · stages: " + ", ".join(f"{s['stage']} {secs(s)}s{'' if s['status'] == 'done' else ' ' + s['status']}"
                                               for s in steps)
                   + f" · cost: {cost.summary(rid, log_path)}")
    return "\n".join(out)


async def chip_tool(name, tool_input, *, sender, tier, session):
    import asyncio
    if name == "brief_history":
        return await asyncio.to_thread(history, dict(tool_input or {}))
    if name == "brief_status":
        return await asyncio.to_thread(status, dict(tool_input or {}))
    if name == "brief_read":
        return await asyncio.to_thread(read, dict(tool_input or {}))
    return f"unknown tool {name}"
