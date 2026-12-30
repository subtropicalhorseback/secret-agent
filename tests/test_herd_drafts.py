"""Herd notes from the household held for the admin's OK (3 Dec 2026): the others'
herd_log becomes a draft checked at once; the admin writes directly; one waiting
message once they go quiet; his whole-message reply logs, drops or edits; the
reply branch sits before the confirmations branch and never takes a heal number.

Standalone, no pytest, no network: temp herd book, invented animals, people from
chip_config. Exits non-zero on failure.
"""
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="herd_drafts_")
os.environ["CHIP_HERD_DB"] = os.path.join(T, "herd.db")

import chip_config  # noqa: E402
from skills.herd import drafts, store, tools  # noqa: E402

FAILS = []
TODAY = date(2030, 3, 6)


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


ADMIN = chip_config.ADMIN_PHONE
others = [p for p in chip_config.USERS_FULL if p != ADMIN]
PARTNER = next((p for p in others if chip_config.USERS_FULL[p].get("tier") == "admin"), others[0])
CHILD = next((p for p in others if chip_config.USERS_FULL[p].get("tier") != "admin"), others[-1])
tools.WRITES_OK = lambda: True

c = store.connect()
for tag, name in (("41", "Juniper"), ("42", "Thistle"), ("43", "")):
    store.add_animal(c, {"tag": tag, "name": name, "species": "cattle", "sex": "heifer", "birth": "2029-04"},
                     "test", TODAY)
c.commit()
c.close()


def events():
    k = store.connect()
    try:
        return k.execute("SELECT count(*) FROM events").fetchone()[0]
    finally:
        k.close()


print("who writes, who drafts")
shot = {"date": "2030-03-06", "kind": "treatment", "product": "Example Vaccine 7", "dose": "5 ml"}
before = events()
r = tools.run("herd_log", dict(shot, tag="Juniper"), sender=PARTNER, today=TODAY)
check("the partner's herd_log is held as a draft, by name", r.startswith("Noted for") and "H1" in r
      and "tag 41 Juniper" in r and events() == before, r)
r = tools.run("herd_log", dict(shot, tag="42"), sender=PARTNER, today=TODAY)
check("a second note from the same person gets the next id", "H2" in r, r)
r = tools.run("herd_log", {"tag": "43", "date": "2030-03-06", "kind": "note", "note": "Limping, left front"},
              sender=CHILD, today=TODAY)
check("the child's note is a draft too", "H3" in r and events() == before, r)
r = tools.run("herd_log", {"tag": "41", "date": "2030-03-06", "kind": "treatment", "product": "Vaccine"},
              sender=CHILD, today=TODAY)
check("a draft is checked at once: a treatment without a dose is refused to the sender",
      r.startswith("Not noted") and "dose" in r, r)
r = tools.run("herd_add", {"tag": "44", "species": "cattle"}, sender=PARTNER, today=TODAY)
check("only the admin adds animals", r == tools.NOT_YOURS, r)
r = tools.run("herd_log", {"tag": "43", "date": "2030-03-05", "kind": "move", "note": "To the east pasture"},
              sender=ADMIN, today=TODAY)
check("the admin's own herd_log goes straight in", r.startswith("Logged") and events() == before + 1, r)
flags = {t["name"]: t.get("any_user") for t in tools.CHIP_TOOLS}
check("lookup and log are offered to every user, add and update are not",
      flags.get("herd_lookup") and flags.get("herd_log") and not flags.get("herd_add")
      and not flags.get("herd_update"), flags)

print("the waiting message")
k = store.connect()
k.execute("UPDATE drafts SET created_at=?", ("2030-03-06T09:40:00",))
k.commit()
k.close()
check("nothing is sent while notes keep coming", drafts.announce(datetime(2030, 3, 6, 9, 55)) is None)
msg = drafts.announce(datetime(2030, 3, 6, 10, 15))
check("one message once they go quiet, the same shot on two tags on one line",
      msg and "(3)" in msg and "H1, H2 (" in msg and "tag 41 Juniper; tag 42 Thistle" in msg
      and "Reply: approve all" in msg, msg)
check("listed once", drafts.announce(datetime(2030, 3, 6, 10, 16)) is None)

print("the admin's reply")
check("'approve 3' stays a heal decision", drafts.parse_reply("approve 3") is None)
check("an ordinary message is not a decision", drafts.parse_reply("how is Juniper doing?") is None)
late = tools.run("herd_log", dict(shot, tag="43"), sender=PARTNER, today=TODAY)
act = drafts.parse_reply("Approve all.")
check("'approve all' covers the last list only, not a note that came after it",
      act == ("approve", [1, 2, 3]), (act, late))
check("'drop H3' parses", drafts.parse_reply("drop H3") == ("drop", [3]))
act = drafts.parse_reply("H2 dose 2 ml")
check("an edit parses with the value as typed", act == ("edit", 2, "dose", "2 ml"), act)
res = drafts.apply_reply(act, today=TODAY)
check("an edit is checked and still waits", "H2 now:" in res and "2 ml" in res and "Still waiting" in res, res)
res, told = drafts.apply(drafts.parse_reply("drop H3"), today=TODAY)
check("drop, and the child hears it", res.startswith("Dropped: H3.") and list(told) == [CHILD]
      and "H3 dropped" in told[CHILD], (res, told))
res, told = drafts.apply(drafts.parse_reply("approve H1 and H2"), today=TODAY)
check("approve logs through the book's checks", res.startswith("Logged in the herd book: H1, H2.")
      and events() == before + 3 and "1 still waiting" in res, res)
check("the sender gets one line with the final wording, his edit marked",
      list(told) == [PARTNER] and "H1 logged" in told[PARTNER] and "2 ml (his edit)" in told[PARTNER]
      and "H1 logged: tag 41 Juniper" in told[PARTNER] and "Told" in res, (res, told))
k = store.connect()
src = k.execute("SELECT source FROM events ORDER BY id DESC LIMIT 1").fetchone()[0]
dose = k.execute("SELECT dose FROM events ORDER BY id DESC LIMIT 1").fetchone()[0]
k.close()
check("the event says whose note it was and who approved it",
      re.fullmatch(rf"draft:H2 from {re.escape(chip_config.name_by_phone(PARTNER))}, approved by "
                   rf"{re.escape(chip_config.ADMIN_NAME)}", src) and dose == "2 ml", (src, dose))
res = drafts.apply_reply(("approve", [1]), today=TODAY)
check("a decided note isn't decided twice", "already logged" in res, res)
check("'herd drafts' lists what still waits", "H4" in drafts.apply_reply(drafts.parse_reply("herd drafts")))

print("coordinator order")
src = open(os.path.join(ROOT, "coordinator.py"), encoding="utf-8").read()
i_herd = src.find("_hd.parse_reply(text)")
i_conf = src.find("_pc = _conf.pending(sender)")
i_heal = src.find("_pa = _sh.parse_approval(text)")
check("the herd reply branch runs before the confirmations and heal branches",
      0 < i_herd < i_conf < i_heal, (i_herd, i_conf, i_heal))
check("each sender's notice goes out as a relay",
      re.search(r"_hd\.apply, _hr\).*?recipient=_ph, kind=\"relay\"", src, re.S) is not None)
check("the waiting message goes out on the beat as a scheduled send",
      re.search(r"_hd\.announce\).*?kind=\"scheduled\"", src, re.S) is not None)

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("\nall checks passed")
