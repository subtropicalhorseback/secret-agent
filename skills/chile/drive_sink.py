"""The Chile pipeline's only way into Drive (spec 4.6, 7.8): google_tools.
pipeline_upload, whose gates are automatic (A1 start lesson, built status,
sha256 match, privacy_hits). Returns (status, ref): sent | held | failed."""


def upload(row, topic, conn=None, notify=None):
    from skills import google_tools as gt
    name = f"Chile Lesson {row['n']:03d} — {topic}.pdf"
    try:
        return "sent", gt.pipeline_upload(row["pdf_path"], name, row["n"], row["version"], conn=conn, notify=notify)
    except gt.PrivacyHold as e:
        return "held", str(e)
    except Exception as e:
        return "failed", f"{type(e).__name__}: {e}"[:300]
