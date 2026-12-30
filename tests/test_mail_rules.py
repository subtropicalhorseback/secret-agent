"""Mail delivery and his rules (21 Dec 2026): action goes live, heads-up waits for the 4 pm
digest (live when dated today or tomorrow), quiet is logged for Sunday 15:00's roll-up;
rules from his plain words (quiet / digest / flag / unquiet / remove) and the mail_rule
tool, gated to his own untainted turn; the 3 Dec hold/mute/keep questions are retired.
Standalone, no pytest, Gmail and the model stubbed, invented mail. Exits non-zero on failure."""
import json
import os
import sys
import tempfile
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="mail_rules_")
for k, v in {"CHIP_GOOGLE_DB": "google.db", "CHIP_WORKLOG_DIR": "wl",
             "CHIP_SCHOOL_MAIL_STATE": "mail.json"}.items():
    os.environ[k] = os.path.join(T, v)

import chip_config  # noqa: E402
from skills import school_mail as sm  # noqa: E402

FAILS = []
ADMIN = chip_config.ADMIN_PHONE


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:300]}")


MAIL, INBOX, READ = {}, [], {}
API_CALLS = []


class NoWrites:
    """Any Gmail call other than the stubbed reads is recorded (there must be none)."""
    def __getattr__(self, name):
        def f(*a, **k):
            API_CALLS.append(name)
            return {}
        return f


def mail(mid, frm, subject, label, ask="", due="", flagged=False):
    MAIL[mid] = {"id": mid, "from": frm, "subject": subject, "text": "body", "body": "body",
                 "snippet": f"snippet {mid}", "flagged": flagged, "why": "", "labels": ["INBOX"],
                 "attachments": [], "date": "", "headers": []}
    READ[mid] = {"label": label, "summary": f"summary {mid}", "ask": ask, "due": due, "why": "test"}
    INBOX.append(mid)


ASKED = []


def fake_model(it, today):
    ASKED.append(it["id"])
    return READ[it["id"]]


def fake_new_ids(st):
    out = list(INBOX)
    INBOX.clear()
    return out


sm.new_message_ids = fake_new_ids
sm._item = lambda mid, full=False: dict(MAIL[mid])
sm._model_label = fake_model
sm._own = lambda a: False
sm._to_receipts = lambda it: False
sm._api = lambda: NoWrites()
sm.offer_allowed = lambda owner: True

PERSON = "Pat Doe <pat@school.example.invalid>"
NEWS = "Campus News <news@campus.example.invalid>"
OFFICE = "Program Office <office@program.example.invalid>"
t0 = time.mktime(datetime(2030, 12, 9, 10, 0).timetuple())        # a Monday

print("migration")
json.dump({"history_id": "5", "asks": {"1": {"key": "x"}}, "asked_keys": ["x"], "next_ask": 2,
           "muted": {"x": 1}, "muted_names": {"x": "X"},
           "rules": {"old@campus.example.invalid": {"rule": "mute", "name": "Old Sender", "by": "command",
                                                    "set_at": "2030-12-01T09:00"}}},
          open(os.environ["CHIP_SCHOOL_MAIL_STATE"], "w"))
st = sm._migrate(sm.load_state())
check("the 3 Dec questions are cleared", not ({"asks", "asked_keys", "next_ask", "muted", "muted_names"} & set(st)))
check("an old rule carries over in the new words",
      st["rules"]["old@campus.example.invalid"]["label"] == "quiet"
      and st["rules"]["old@campus.example.invalid"]["field"] == "address", st["rules"])
sm.save_state({"history_id": "5"})

print("delivery")
mail("a1", PERSON, "Signed form?", "action", ask="send the signed form", due="2030-12-13")
mail("h1", "Registrar <reg@school.example.invalid>", "Grades posted", "heads_up")
mail("h2", "Parking <park@school.example.invalid>", "Garage closed tomorrow", "heads_up", due="2030-12-10")
mail("q1", NEWS, "Weekly news 1", "quiet")
mail("q2", NEWS, "Weekly news 2", "quiet")
text, live = sm.poll_once(now=t0)
check("action and a heads-up dated tomorrow go live; the rest wait",
      [it["id"] for it in live] == ["a1", "h2"], [it["id"] for it in live])
check("the action line names what to do and when", "Action: send the signed form (due Fri Dec 13)" in (text or ""), text)
check("the batch says what waits", "Also 1 for the 4 pm digest, 2 quiet." in (text or ""), text)
check("the reminder offer is for the action's date", "Reply yes." in (text or "") and "Signed form?" in (text or ""), text)
st = sm.load_state()
check("the heads-up is held for the digest", [h["id"] for h in st.get("held", [])] == ["h1"], st.get("held"))
check("quiet mail is logged, by my call", [(q["id"], q["by"]) for q in st.get("quiet", [])]
      == [("q1", "chip"), ("q2", "chip")], st.get("quiet"))
check("the action is logged for the week", [a["id"] for a in st.get("actions", [])] == ["a1"])
check("Gmail was only read", API_CALLS == [], API_CALLS)
mail("q3", NEWS, "Weekly news 3", "quiet")
text, live = sm.poll_once(now=t0 + 600)
check("a poll with only quiet mail sends nothing", text is None and live == [], text)

print("the 4 pm digest")
at_1500 = time.mktime(datetime(2030, 12, 9, 15, 0).timetuple())
at_1605 = time.mktime(datetime(2030, 12, 9, 16, 5).timetuple())
check("no digest before 4 pm", sm.roundup_due(at_1500) is False)
check("a digest is due after 4 pm with mail held", sm.roundup_due(at_1605) is True)
dig = sm.roundup(now=at_1605) or ""
check("the digest lists each held email and counts the quiet",
      dig.startswith("Mail digest (1 heads-up):") and "Grades posted" in dig and "summary h1" in dig
      and "Quiet since the last digest: 3" in dig, dig)
check("one digest a day", sm.roundup_due(at_1605 + 60) is False)

print("his rules from plain words")
res = sm.cmd_rule("quiet", "campus news", "quiet campus news")
check("one sender seen: an address rule", "no pings" in res and "inbox" in res, res)
check("…stored with his words", any(r["words"] == "quiet campus news" for r in sm.load_state()["rules"].values()))
mail("q4", NEWS, "Weekly news 4", "action", ask="register now")
ASKED.clear()
text, live = sm.poll_once(now=t0 + 1200)
check("his quiet rule beats the model, with no model call", text is None and ASKED == [], (text, ASKED))
check("…and it's logged as his rule", sm.load_state()["quiet"][-1]["by"] == "rule")
mail("x1", "Ann Lee <ann@one.example.invalid>", "Hi", "heads_up")
mail("x2", "Ann Lee <ann@two.example.invalid>", "Hi again", "heads_up")
sm.poll_once(now=t0 + 1300)
res = sm.cmd_rule("quiet", "ann lee")
check("two senders on different domains: asks which", res.startswith("Which one?"), res)
res = sm.cmd_rule("flag", "ann lee")
check("'flag' over several senders covers them all (over-flagging is safe)", "always pinged" in res
      and "2 senders" in res, res)
mail("y1", "Help Desk <help@desk.example.invalid>", "Ticket 1", "quiet")
mail("y2", "Help Desk Bot <bot@desk.example.invalid>", "Ticket 2", "quiet")
sm.poll_once(now=t0 + 1400)
res = sm.cmd_rule("quiet", "desk")
check("several senders on one domain the words name: one rule for the category", "no pings" in res
      and "2 senders" in res, res)
res = sm.cmd_rule("flag", "Zorblat Advisors")
check("a sender not seen yet: the rule waits for it", "waits for it" in res, res)
check("a value under 4 characters is refused", "too short" in sm.cmd_rule("quiet", "ab"))
res = sm.cmd_rule("unquiet", "campus news")
check("'unquiet' sets never-quiet", "never quiet" in res, res)
mail("q5", NEWS, "Weekly news 5", "quiet")
text, live = sm.poll_once(now=t0 + 1500)
check("…so Chip's own quiet call becomes a heads-up for the digest",
      text is None and sm.load_state()["held"][-1]["id"] == "q5", sm.load_state().get("held"))
res = sm.cmd_rule("remove", "campus news")
check("'remove' puts the sender back to Chip's call", res.startswith("Removed"), res)
check("…and 'remove' of nothing says so", "already decide" in sm.cmd_rule("remove", "nobody here"))
check("the old words answer with the new ones", "mail: digest" in sm.cmd_rule("hold", "x"))
rules = sm.cmd_rules()
check("mail: rules lists his rules and the counts", "flag — " in rules and "Quiet in the last 7 days" in rules, rules)

print("the whole message as a rule")
check("'quiet campus news' (a sender seen) is a rule", sm.parse_rule_command("quiet campus news")
      == ("quiet", "campus news"))
check("'always flag Ann Lee' is a rule", sm.parse_rule_command("Always flag Ann Lee.") == ("always flag", "Ann Lee"))
check("'flag that for me' is not", sm.parse_rule_command("flag that for me") is None)
check("a sender never seen and no rule: left for normal handling", sm.parse_rule_command("quiet zebra farms") is None)
check("a long sentence is not", sm.parse_rule_command("quiet down, the kids are asleep in the back room") is None)

print("Sunday's roll-up")
sat = time.mktime(datetime(2030, 12, 14, 16, 0).timetuple())
sun_1400 = time.mktime(datetime(2030, 12, 15, 14, 0).timetuple())
sun_1505 = time.mktime(datetime(2030, 12, 15, 15, 5).timetuple())
check("not on Saturday", sm.weekly_due(sat) is False)
check("not before 15:00 Sunday", sm.weekly_due(sun_1400) is False)
check("due at 15:00 Sunday", sm.weekly_due(sun_1505) is True)
wk = sm.weekly(now=sun_1505) or ""
check("quiet mail grouped by sender with counts",
      "Campus News — 4 · your rule and my call" in wk, wk)
check("subjects shown, three at most", wk.count("\"Weekly news") == 3, wk)
check("the week's action mail is listed again", "Action mail this week (1):" in wk
      and "send the signed form (due Fri Dec 13)" in wk, wk)
check("it says how to change one", "unquiet <sender>" in wk and "always flag <sender>" in wk, wk)
check("one roll-up a Sunday", sm.weekly_due(sun_1505 + 60) is False)
later = time.mktime(datetime(2031, 1, 12, 15, 30).timetuple())
check("a week with nothing quiet and no action sends nothing", sm.weekly(now=later) is None)
q = sm.quieted(35)
check("'what did you quiet?' reads the log", q.startswith("Quiet in the last 35 days"), q)

print("the mail_rule tool")
sm.WRITES_OK = lambda: True
check("someone else's phone is refused", sm.run_tool({"action": "list"}, "+15550009999") == sm.NOT_YOURS)
check("list works for him", "Mail rules" in sm.run_tool({"action": "list"}, ADMIN))
res = sm.run_tool({"action": "set", "label": "quiet", "sender": "help desk bot", "words": "quiet the help desk bot"}, ADMIN)
check("set from his words", "no pings" in res, res)
sm.WRITES_OK = lambda: False
res = sm.run_tool({"action": "set", "label": "action", "sender": "campus news"}, ADMIN)
check("a turn that read mail or isn't his own message can't change a rule", res.startswith(sm.REFUSED), res)
check("…and the refusal gives him the exact words to send", '"always flag campus news"' in res, res)
check("'heads_up X' as a whole message is a digest rule", sm.parse_rule_command("heads_up campus news")
      == ("heads_up", "campus news") and sm.VERBS["heads_up"] == "heads_up")
check("…but can still read the quiet log", "Quiet in the last" in sm.run_tool({"action": "quieted", "days": 30}, ADMIN))
check("the tool is admin-only (not any_user) and declared once",
      [t["name"] for t in sm.CHIP_TOOLS] == ["mail_rule"] and not sm.CHIP_TOOLS[0].get("any_user"))
check("Gmail still only read", API_CALLS == [], API_CALLS)

print()
if FAILS:
    print("FAILED:\n  " + "\n  ".join(FAILS))
    sys.exit(1)
print("all checks passed")
