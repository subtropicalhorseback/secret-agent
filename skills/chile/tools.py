"""chile_status — read-only (spec 7.7): the next lessons with their status,
delivery outcomes and hold reasons, for Chip to answer "how are the lessons
going". Loaded by the skill loader from this package; never writes."""
import glob
import os
from datetime import date

CHIP_TOOLS = [{"name": "chile_status",
               "description": ("The Chile curriculum: the next lessons (default 10) with build status, "
                               "delivery outcomes (Signal, Drive) and hold reasons. Read-only."),
               "input_schema": {"type": "object", "properties": {"n": {"type": "integer"}}}}]


def status_lines(n=10, today=None, conn=None):
    from skills.chile import build as chile_build, calendar as cal, syllabus
    from skills.grounded import store
    syl = syllabus.load()
    c = conn or store.connect()
    today = today or date.today()
    days = cal.lesson_days(syl["course"])
    upcoming = [(i, d) for i, d in enumerate(days, 1) if d >= today][:max(1, min(int(n or 10), 30))]
    lines = []
    for i, d in upcoming:
        info = syllabus.lesson(i, syl)
        row = chile_build.latest(c, i)
        if row is None:
            state = "not built yet"
        else:
            dl = c.execute("SELECT channel, status FROM deliveries WHERE draft_id=? ORDER BY delivery_id",
                           (row["draft_id"],)).fetchall() if row["draft_id"] else []
            state = f"{row['status']} v{row['version']}" + (f" ({row['reason']})" if row["reason"] else "") + \
                    (" · " + ", ".join(f"{x['channel']} {x['status']}" for x in dl) if dl else "")
        lines.append(f"{i:3d} {d:%a %d %b}: {info['topic'][:60]} — {state}")
    if lines:
        try:
            path, why = todays_lesson_pdf(today, syl, conn=c)
            lines.append(f"Today's lesson PDF: {os.path.basename(path)}" if path
                         else f"Today's lesson PDF: none ({why})")
        except Exception as e:
            lines.append(f"Today's lesson PDF: unknown ({type(e).__name__})")
    return "\n".join(lines) or "The course has finished."


def todays_lesson_pdf(today=None, data=None, doc_dir=None, conn=None):
    """(path, None) for the lesson PDF dated today in Chip's documents folder, the
    file the shared folder got; else (None, why). Lessons up to the syllabus's
    interim_last_lesson are made by the daily lesson job as
    YYYYMMDD_HHMMSS_chile-curriculum-lesson-<n>-<slug>.pdf; when one was made twice
    the newest is the one uploaded. Later lessons belong to the pipeline: their PDF
    is the build the pipeline put in the shared folder (delivered_pipeline_pdf,
    FIX-0023), in data/chile/pdf. Read-only."""
    from skills.chile import syllabus
    today = today or date.today()
    syl = data or syllabus.load()
    info = syllabus.lesson_today(today, syl)
    if info is None:
        return None, f"{today:%a %d %b} is not a lesson day"
    n = int(info["n"])
    last = int((syl.get("course") or {}).get("interim_last_lesson") or 0)
    if last and n > last:
        return delivered_pipeline_pdf(n, conn)
    if doc_dir is None:
        from skills import google_tools
        doc_dir = google_tools.output_dir()
    hits = sorted(glob.glob(os.path.join(glob.escape(doc_dir),
                                         f"{today:%Y%m%d}_*_chile-curriculum-lesson-{n}-*.pdf")))
    hits = [h for h in hits if os.path.isfile(h) and not os.path.islink(h)]
    if not hits:
        return None, f"lesson {n}'s PDF dated {today:%Y-%m-%d} is not in the documents folder (not made yet?)"
    return hits[-1], None


def pipeline_pdf_dir():
    from skills.chile import build as chile_build
    return os.path.realpath(chile_build.pdf_dir())


def delivered_pipeline_pdf(n, conn=None):
    """(path, None) for the build of pipeline lesson n its readers got: the version
    the pipeline put in the shared folder (a drive delivery with status sent; the latest
    such delivery if there are several). Never a shadow, held, failed or undelivered
    build, and only while the file still matches the sha256 recorded at build. Else
    (None, why). Read-only."""
    import hashlib
    from skills.chile import build as chile_build
    from skills.grounded import store
    c = conn or store.connect()
    try:
        row = c.execute(
            "SELECT l.version, l.pdf_path, l.pdf_sha256 FROM chile_lessons l "
            "JOIN deliveries d ON d.draft_id = l.draft_id "
            "WHERE l.n=? AND l.status IN ('delivered', 'delivered_partial') "
            "AND COALESCE(l.reason, '') != ? AND l.pdf_path IS NOT NULL "
            "AND d.channel='drive' AND d.status='sent' "
            "ORDER BY d.delivery_id DESC LIMIT 1", (n, chile_build.SHADOW)).fetchone()
        last = chile_build.latest(c, n) if row is None else None
    finally:
        if conn is None:
            c.close()
    if row is None:
        state = ("not built" if last is None else f"{last['status']} v{last['version']}"
                 + (f", {last['reason']}" if last["reason"] else ""))
        return None, f"lesson {n} is the pipeline's and has not been delivered to the shared folder ({state})"
    root = pipeline_pdf_dir()
    path = row["pdf_path"]
    real = os.path.realpath(path)
    if os.path.islink(path) or not os.path.isfile(real) or os.path.commonpath([real, root]) != root:
        return None, f"lesson {n} v{row['version']}: its PDF is not in the pipeline's folder"
    h = hashlib.sha256()
    with open(real, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    if not row["pdf_sha256"] or h.hexdigest() != row["pdf_sha256"]:
        return None, f"lesson {n} v{row['version']}: the PDF no longer matches the file the shared folder got"
    return real, None


async def chip_tool(name, tool_input, *, sender, tier, session):
    import asyncio
    if name != "chile_status":
        return f"unknown tool {name}"
    return await asyncio.to_thread(status_lines, (tool_input or {}).get("n", 10))
