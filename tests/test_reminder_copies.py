"""add_reminder refuses near-copies (3 Dec 2026): the same person at the same minute
set twice within minutes (two tool calls for one request), and a copy of one that
just fired (a thank-you re-created it). Standalone, no pytest; a temp reminder file,
invented fixtures. Exits non-zero on failure."""
import os
import sys
import tempfile
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from skills import remind  # noqa: E402

D = tempfile.mkdtemp(prefix="remind_copies_")
remind.REMINDERS_FILE = os.path.join(D, "reminders.json")
remind._LOCK_FILE = remind.REMINDERS_FILE + ".lock"
PHONE, NAME = "+15550000001", "Sam"
results = []


def check(ok, what):
    results.append(ok)
    print(f"  {'PASS' if ok else 'FAIL'}  {what}")


def active():
    return [r for r in remind.load_reminders() if remind.is_active(r)]


at = (datetime.now() + timedelta(days=3)).replace(hour=9, minute=0, second=0, microsecond=0)
a = remind.add_reminder(at, PHONE, NAME, NAME,
                        "Just a heads-up that your hay order is due at the feed store this "
                        "Friday, March 8 at 9:00 AM — make sure to pay it in time!")
b = remind.add_reminder(at, PHONE, NAME, NAME,
                        "Hi Sam, just a heads up that your hay order is due at the feed store "
                        "in one week, by March 8 — don't let it sneak up on you!")
check(a is None and b and b["reason"] == "same_minute" and len(active()) == 1,
      "a paraphrase for the same person and minute, set moments later, is declined")
check("not set twice" in remind.describe_skip(b), "the tool result says why")

c = remind.add_reminder(at, PHONE, NAME, NAME, "Move the heifers to the north trap before the rain.")
check(c is None and len(active()) == 2, "a different reminder at the same minute is kept")

for k in (1, 2):
    remind.add_reminder(at + timedelta(minutes=30 * k), PHONE, NAME, NAME,
                        f"It's {9 + k // 2}:{'30' if k % 2 else '00'} — time to check the brisket.")
check(len(active()) == 4, "a series with the same words at different times is kept")

def _fired(rs):
    rs.append({"fire_at": (datetime.now() - timedelta(minutes=3)).isoformat(),
               "recipient_phone": PHONE, "recipient_name": NAME, "sender_name": NAME,
               "message": "Ten minutes are up — take the cornbread out of the oven.",
               "fired": True, "created_at": (datetime.now() - timedelta(minutes=13)).isoformat()})
remind.modify_reminders(_fired)
soon = datetime.now() + timedelta(minutes=10)
d = remind.add_reminder(soon, PHONE, NAME, NAME, "Ten minutes are up — take your cornbread out of the oven!")
check(d and d["reason"] == "just_fired" and "again=true" in remind.describe_skip(d),
      "a copy of a reminder that fired 3 minutes ago is declined")
e = remind.add_reminder(soon, PHONE, NAME, NAME, "Ten minutes are up — take your cornbread out of the oven!",
                        again=True)
check(e is None, "again=true (a real snooze) sets it")
f = remind.add_reminder(soon, PHONE, NAME, "Chip", "[follow-up] check the cornbread",
                        rtype="followup", context="check the cornbread")
check(f is None, "follow-ups are never checked")

if not all(results):
    sys.exit(1)
print("\nall checks passed")
