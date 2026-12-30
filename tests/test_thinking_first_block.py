"""A reply whose first block is thinking (6 Dec 2026): two Signal PDF summaries crashed on
"'ThinkingBlock' object has no attribute 'text'" because the code read resp.content[0].text.
Every such read now goes through skills.llm.text_of. Standalone, no pytest, no network
(the Anthropic client is stubbed), invented fixtures. Exits non-zero on failure."""
import os
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace as NS

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from skills import llm, remind  # noqa: E402

results = []


def check(ok, what, detail=""):
    results.append(bool(ok))
    print(f"  {'PASS' if ok else 'FAIL'}  {what}" + (f"  [{detail}]" if not ok and detail else ""))


def reply(text):
    """A message whose first block is a thinking block, as adaptive thinking returns it."""
    return NS(content=[NS(type="thinking", thinking="(reasoning)", signature="sig"),
                       NS(type="text", text=text)],
              usage=NS(input_tokens=10, output_tokens=5), stop_reason="end_turn")


class FakeClient:
    def __init__(self, text):
        self.messages = NS(create=lambda **kw: reply(text))


print("llm.text_of")
check(llm.text_of(reply('{"title": "a-b"}')) == '{"title": "a-b"}', "skips a leading thinking block")
check(llm.text_of(NS(content=[NS(type="thinking", thinking="x")])) == "", "no text block = empty, no crash")

print("remind: both Sonnet calls survive a thinking block first")
D = tempfile.mkdtemp(prefix="thinking_first_")
remind.REMINDERS_FILE = os.path.join(D, "reminders.json")
remind._LOCK_FILE = remind.REMINDERS_FILE + ".lock"
real = remind.anthropic.Anthropic
try:
    remind.anthropic.Anthropic = lambda **kw: FakeClient('{"recipient_name": "Sam", "topic": "feed"}')
    got = remind.parse_reminder_sync("remind me to feed at 5", "Sam", "+15550000001")
    check(isinstance(got, dict) and got.get("topic") == "feed", "parse_reminder_sync parses the text block", got)
    remind.anthropic.Anthropic = lambda **kw: FakeClient("Time to feed.")
    from datetime import datetime
    msg = remind.build_message_sync("Sam", "Sam", "feed", datetime(2026, 12, 7, 17, 0), 0)
    check(msg == "Time to feed.", "build_message_sync returns the text block", msg)
finally:
    remind.anthropic.Anthropic = real

print("no first-block reads left in the tree")
out = subprocess.run(["grep", "-rn", "--include=*.py", r"content\[0\]\.text",
                      "skills", "scripts", "coordinator.py", "dream_cycle.py", "dispatcher.py"],
                     cwd=ROOT, capture_output=True, text=True).stdout
hits = [ln for ln in out.splitlines() if not re.search(r"\.bak", ln.split(":")[0])
        and "Never resp.content[0].text" not in ln]
check(not hits, "every reply read goes through llm.text_of", hits)

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
