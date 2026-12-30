"""
skills/confirmations.py — high-impact actions wait for the admin's "yes"
=========================================================================
Added 22 Nov 2026. Sending an email, deleting a calendar event, inviting
people to an event, and writing flagged content into the shared Drive folder
do not run when the model asks. Instead:

  1. The tool stores the exact, code-built action (recipient, subject, body;
     or the event; or the file) and a code-rendered description of it.
  2. That description is folded onto the turn's one reply (send_gate.add_note)
     with "Reply yes within 10 minutes".
  3. The admin's next SIGNAL message decides: "yes" runs the stored action —
     exactly what was shown, never something re-derived by a model; anything
     else cancels (and that message is then handled normally). After 10
     minutes the action lapses. Every outcome is audited.

In-process only: a restart drops pending actions (they lapse, nothing runs).
"""
import time

TTL = 600
_PENDING = {}       # owner phone -> dict
BUSY = ("Not done: another action is already waiting for the admin's yes, and only one "
        "can wait at a time. Nothing new was queued; say so in your reply.")


def _span(seconds):
    m = round(seconds / 60)
    return f"{m // 60} hours" if m >= 120 and m % 60 == 0 else f"{m} minutes"


def request(owner, tool, summary, run, args_summary="", via_outbox=False, ttl=None):
    """Store an action awaiting "yes". `run` is a zero-arg callable that does
    exactly the shown action and returns a short result line. Returns False
    (and stores nothing) if one is already waiting: a second request would
    otherwise replace the first while both descriptions sit in the reply,
    and "yes" would run only the last.

    via_outbox: deliver the question as its own alert to `owner` (a scheduled
    job's turn, whose reply may go to someone else) instead of folding it
    onto the current turn's reply.

    ttl: seconds the yes may take (default TTL). A lesson held by the
    privacy check waits 3 hours, since its alert may be read later; while it waits, any other yes-action is refused (BUSY)."""
    from skills import provenance, send_gate
    if pending(owner) is not None:
        provenance.audit(tool, args_summary, "refused: another action is awaiting yes")
        return False
    trig = provenance.triggered_by()
    _PENDING[owner] = {"tool": tool, "summary": summary, "run": run, "triggered": trig,
                       "args": args_summary, "expires": time.time() + (ttl or TTL), "ttl": ttl or TTL}
    provenance.audit(tool, args_summary, "awaiting yes", triggered=trig)
    ask = f"{summary}\nReply yes within {_span(ttl or TTL)} to go ahead; anything else cancels."
    if via_outbox:
        from skills import outbox
        outbox.notify("google_confirm", ask, urgent=True, source="confirmations")
    else:
        send_gate.add_note(ask)
    return True


def pending(owner):
    p = _PENDING.get(owner)
    if p and time.time() > p["expires"]:
        _PENDING.pop(owner, None)
        from skills import provenance
        provenance.audit(p["tool"], p["args"], f"lapsed (no yes in {_span(p.get('ttl') or TTL)})", triggered=p.get("triggered"))
        return None
    return p


_YES = ("yes", "y", "yes please", "yep", "yeah", "go ahead", "do it", "send it",
        "yes go ahead", "yes, go ahead", "yes send it", "yes, send it", "yes, please")


def is_yes(text):
    # 20 Dec 2026: "go ahead" / "do it" / "send it" count too (Chip's own
    # out-of-steps note tells him to say "go ahead").
    return " ".join((text or "").strip().lower().rstrip(".!").split()) in _YES


def confirm(owner):
    """Run the stored action. Returns the result line."""
    from skills import provenance
    p = _PENDING.pop(owner, None)
    if p is None:
        return None
    try:
        result = p["run"]()
        provenance.audit(p["tool"], p["args"], f"done after yes: {result}", triggered=p.get("triggered"))
        return result
    except Exception as e:
        provenance.audit(p["tool"], p["args"], f"failed after yes: {type(e).__name__}: {e}",
                         triggered=p.get("triggered"))
        return f"That failed: {type(e).__name__}: {str(e)[:200]}"


def cancel(owner, why="cancelled"):
    from skills import provenance
    p = _PENDING.pop(owner, None)
    if p is not None:
        provenance.audit(p["tool"], p["args"], why, triggered=p.get("triggered"))
    return p
