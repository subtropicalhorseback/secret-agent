"""
skills/grounded/deliver.py — delivery status only from a confirmation (5.6, I5)
==============================================================================
Signal: outbox.deliver_file, then poll the receipt (5 s steps, up to 180 s).
If Chip isn't consuming the outbox, direct_send with the attachment instead.
The outcome goes to `deliveries`; a failed or unknown result also sends an
urgent note saying plainly the document was NOT delivered. Shadow runs record
'shadow' and send nothing.
"""
import time

from skills.grounded import store


def _record(conn, draft_id, channel, status, ref=None):
    conn.execute("INSERT INTO deliveries (draft_id, channel, status, ref, at) VALUES (?,?,?,?,?)",
                 (draft_id, channel, status, ref, store.now()))
    conn.commit()


def deliver_signal(conn, draft_id, path, caption, recipient=None, key=None, shadow=False,
                   poll=5, timeout=180, sleep=time.sleep, what="document"):
    from skills import outbox
    key = key or draft_id
    if shadow:
        _record(conn, draft_id, "signal", "shadow", key)
        return "shadow"
    if outbox.chip_consuming():
        outbox.deliver_file(path, caption, recipient, key)
        status, waited = None, 0
        while waited <= timeout:
            status = outbox.read_receipt(key)
            if status:
                break
            sleep(poll)
            waited += poll
        status = status or "unknown"
    else:
        status = "sent_direct" if outbox.direct_send(caption, recipient, attachments=[path]) else "failed"
    _record(conn, draft_id, "signal", status, key)
    if status in ("failed", "unknown"):
        outbox.notify("grounded_delivery", f"The {what} was NOT delivered to Signal ({status}). "
                      f"It is saved at {path}.", urgent=True, source="grounded.deliver")
    return status


def record_drive(conn, draft_id, status, ref=None):
    _record(conn, draft_id, "drive", status, ref)
