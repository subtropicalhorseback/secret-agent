"""
skills/chile/deliver.py — weekdays at 09:00 (spec 7.8; amendment A2)
====================================================================
Today's lesson from the calendar (no lesson day → noop). Any earlier lesson
built late goes out first, in number order. A [dated] lesson is refreshed
first (7.9). Signal through the outbox with a receipt; Drive through the
pipeline's gated upload, only from drive_from_lesson on (A1). Both outcomes
go to deliveries; the lesson is delivered, or delivered_partial when one
channel failed. No built version → nothing to either channel, and one hold
line (once). The lesson markdown is persisted and ingested into the vault
under domain chile.
"""
import os
from datetime import date

from skills.chile import build as chile_build, drive_sink, refresh, syllabus
from skills.grounded import deliver as gdeliver, persist


def due(conn, today, syl):
    """Built, undelivered lessons whose day has come, in number order."""
    today_n = syllabus.cal.lesson_for(today, syl["course"])
    rows = []
    for r in conn.execute("SELECT n FROM chile_lessons GROUP BY n ORDER BY n"):
        row = chile_build.latest(conn, r["n"])
        if row and row["status"] == "built" and chile_build.is_final(row) and row["deliver_on"] <= str(today):
            rows.append(dict(row))
    return today_n, rows


def deliver_one(conn, run, row, syl, shadow=False, notify=None, upload=None, signal=None, ingest_fn=None,
                vpn_down=False):
    info = syllabus.lesson(row["n"], syl)
    caption = f"Chile lesson {row['n']}: {info['topic']}"
    s_status = (signal or gdeliver.deliver_signal)(conn, row["draft_id"], row["pdf_path"], caption,
                                                   key=f"chile-{row['n']}-v{row['version']}", shadow=shadow,
                                                   what=f"Chile lesson {row['n']}")
    d_status = "skipped"
    if info["drive"]:
        if shadow:
            d_status = "shadow"
            gdeliver.record_drive(conn, row["draft_id"], "shadow")
        elif vpn_down:                     # never the home route: Drive waits for the VPN
            d_status, ref = "failed", "VPN down"
            gdeliver.record_drive(conn, row["draft_id"], "failed", ref)
        else:
            d_status, ref = (upload or drive_sink.upload)(row, info["topic"], conn=conn, notify=notify)
            gdeliver.record_drive(conn, row["draft_id"], d_status if d_status in ("sent", "held", "failed")
                                  else "failed", ref)
    ok_signal = s_status in ("sent", "sent_direct", "shadow")
    ok_drive = d_status in ("sent", "skipped", "shadow")
    if d_status == "held":
        status = "held_privacy" if not ok_signal else "delivered_partial"
    else:
        status = "delivered" if ok_signal and ok_drive else ("delivered_partial" if ok_signal or ok_drive
                                                             else row["status"])
    if not shadow:
        conn.execute("UPDATE chile_lessons SET status=? WHERE n=? AND version=?", (status, row["n"], row["version"]))
        conn.commit()
        md = conn.execute("SELECT md_path FROM drafts WHERE draft_id=?", (row["draft_id"],)).fetchone()
        if md and md[0] and os.path.exists(md[0]):
            text = open(md[0]).read()
            path = persist.write_file(os.path.join(chile_build.lessons_dir(), f"{row['n']}.md"), text)
            persist.ingest(path, caption, text, "chile", ingest_fn=ingest_fn)
    return status, s_status, d_status


def run_delivery(conn, run, today=None, shadow=False, notify=None, vpn_down=None, **kw):
    from skills import outbox, web_utils
    if vpn_down is None:
        vpn_down = web_utils.vpn_down()
    syl = kw.pop("syl", None) or syllabus.load()
    today = today or date.today()
    today_n, rows = due(conn, today, syl)
    if today_n is None and not rows:
        return "noop", []
    results = []
    for row in rows:
        if row["dated"] and not vpn_down:     # can't re-check sources without the VPN: deliver as built
            new = refresh.refresh(conn, run, row, syl, shadow=shadow, **{k: v for k, v in kw.items()
                                                                          if k in ("http_get", "calls", "search",
                                                                                   "maker")})
            if new is None:
                results.append((row["n"], "held_refresh"))
                continue
            row = new
        results.append((row["n"],) + deliver_one(conn, run, row, syl, shadow=shadow, notify=notify,
                                                 vpn_down=vpn_down,
                                                 **{k: v for k, v in kw.items() if k in ("upload", "signal",
                                                                                         "ingest_fn")}))
    if today_n and not any(r[0] == today_n for r in results):
        last = chile_build.latest(conn, today_n)
        if not shadow and (last is None or not last["hold_noted"]):
            reason = last["reason"] if last is not None and last["reason"] else "not built"
            (notify or outbox.notify)("chile_hold", f"Chile lesson {today_n} held ({reason}); retrying tonight.",
                                      urgent=True, source="chile_deliver")
            if last is not None:
                conn.execute("UPDATE chile_lessons SET hold_noted=1 WHERE n=? AND version=?",
                             (today_n, last["version"]))
                conn.commit()
        results.append((today_n, "held"))
    return "done", results
