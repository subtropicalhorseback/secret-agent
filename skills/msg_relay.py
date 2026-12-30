"""
msg_relay.py - Chip Message Relay Skill
========================================
Registered intent: msg

Summarizes context and relays to named user(s).

Usage:
  !msg <name>                        -> summarize recent conversation, send to them
  !msg <name> about the garage plan    -> scoped summary of that topic
  !msg <child> the weekend chore list -> age-appropriate rewrite
  !msg all                           -> broadcast to all except sender
"""

from skills import llm as _llm  # model names live in skills/llm.py
import os
import re
import asyncio
import aiohttp
import anthropic
from dotenv import load_dotenv

import os as _os, sys as _sys
_cc = _os.path.dirname(_os.path.abspath(__file__))
while _cc != "/" and not _os.path.exists(_os.path.join(_cc, "chip_config.py")):
    _cc = _os.path.dirname(_cc)
if _cc not in _sys.path:
    _sys.path.insert(0, _cc)
from chip_config import WORKSPACE
load_dotenv(f"{WORKSPACE}/.env")

ANTHROPIC_KEY = os.getenv("ANTHROPIC_API_KEY")

from skills.registry import register

# Name -> phone lookup (inverse of USERS)
def get_phone(name_query):
    """(phone, name) for a household name or any alias of that person (25 Dec 2026, FIX-0027)."""
    import chip_config
    phone = chip_config.phone_by_name(name_query)
    if not phone:
        return None, None
    return phone, chip_config.name_by_phone(phone)


def split_recipient(clean_text):
    """(recipient words, the rest). The recipient may be a name, "all", or a several-word alias
    ("Mrs. Rivera"): the longest name or alias the text starts with wins; otherwise the first word."""
    import re
    import chip_config
    t = (clean_text or "").strip()
    names = {"all"}
    for p, u in chip_config.USERS_FULL.items():
        names.add(u.get("name", ""))
        names.update(chip_config.aliases(p))
    for n in sorted((n for n in names if n), key=len, reverse=True):
        m = re.match(re.escape(n).replace(r"\.", r"\.?").replace(r"\ ", r"\s+") + r"(?=$|[\s,:;.!?-])",
                     t, re.I)
        if m:
            return t[:m.end()], t[m.end():].lstrip(" ,:;-").strip()
    parts = t.split(None, 1)
    return (parts[0] if parts else ""), (parts[1].strip() if len(parts) > 1 else "")


def _names_note(person_phone, role):
    """One line telling the summarizer this person's other names are the SAME person."""
    import chip_config
    if not person_phone:
        return ""
    name = chip_config.name_by_phone(person_phone)
    al = [a for a in chip_config.aliases(person_phone) if a.lower() != (name or "").lower()]
    if not al:
        return ""
    line = (f"The {role}, {name}, is also called {', '.join(al)}: one and the same person.")
    if role == "recipient":
        line += (f" Address the message to them directly as {chip_config.address_as(person_phone)}; "
                 f"never ask them to pass anything on to one of their own names.")
    return line

def get_all_phones(exclude_sender):
    from coordinator import USERS
    return [(phone, info["name"])
            for phone, info in USERS.items()
            if phone != exclude_sender]

# ── Summarize for recipient ───────────────────────────────────────────────────

def summarize_sync(sender_name, recipient_name, topic, history, active_report,
                   sender_phone=None, recipient_phone=None):
    client = anthropic.Anthropic(api_key=ANTHROPIC_KEY)

    # Build context from history and active report
    history_text = ""
    if history:
        lines = [
            f"{'User' if t['role']=='user' else 'Chip'}: {t['content']}"
            for t in history[-10:]
        ]
        history_text = "\n".join(lines)

    report_context = ""
    if active_report and active_report.get("report_dir"):
        m3_path = f"{active_report['report_dir']}/mode3.txt"
        if os.path.exists(m3_path):
            report_context = open(m3_path).read()[:2000]

    topic_instruction = (f"What to pass on: {topic}" if topic else
                         "Pass on the most important points from the conversation.")

    # Age-appropriate flag for child users (config/users.json "child": true)
    from chip_config import is_child
    child_flag = ""
    if is_child(recipient_name):
        child_flag = (
            f"\nIMPORTANT: {recipient_name} is a child. Use simple, clear language. "
            "Skip any adult/professional context. Keep it friendly and brief."
        )

    # 27 Dec 2026: the summary is Chip passing it on, never the sender's voice, so the prompt
    # doesn't ask for first person. Only the recipient's names go in (how to address them). No
    # conversation section when there is none: a model narrates an empty one into the relay.
    names = _names_note(recipient_phone, "recipient")
    convo = (f"RECENT CONVERSATION (between {sender_name} and Chip):\n{history_text}\n\n"
             if history_text else "")
    analysis = f"ANALYSIS CONTEXT:\n{report_context}\n\n" if report_context else ""
    prompt = (
        f"{sender_name} asked Chip to pass something on to {recipient_name}. Chip is writing to "
        f"{recipient_name}; the message goes out under the line \"From {sender_name}:\".\n\n"
        f"{names + chr(10) + chr(10) if names else ''}"
        f"{convo}{analysis}"
        f"{topic_instruction}\n\n"
        f"Write 2-4 plain sentences {recipient_name} can act on or understand without the full "
        f"context. Write as Chip passing it on (\"{sender_name} says...\", \"{sender_name} asks...\"), "
        f"never in {sender_name}'s voice and never \"I\" meaning {sender_name}. No introductions, "
        f"greetings or sign-off. Never mention what you were or weren't given (missing context, "
        f"empty sections, notes to yourself): if there is little to go on, pass on just what there is."
        f"{child_flag}"
    )

    resp = client.messages.create(
        model=_llm.SONNET, output_config={"effort": "low"},
        max_tokens=500,
        messages=[{"role": "user", "content": prompt}]
    )
    return _llm.text_of(resp).strip()

async def summarize(sender_name, recipient_name, topic, history, active_report,
                    sender_phone=None, recipient_phone=None):
    return await asyncio.to_thread(summarize_sync, sender_name, recipient_name, topic, history,
                                   active_report, sender_phone, recipient_phone)

# ── Main handler ──────────────────────────────────────────────────────────────

_NOTE_TAIL = re.compile(r"\n\s*\n\s*\(?\s*note\b[\s\S]*$", re.I)


def clean_summary(text):
    """Drop a trailing paragraph that starts "Note:" / "(Note": the model talking to itself, which
    reached a recipient as part of a relay on 27 Dec. Only the summary path: a message Chip writes
    itself goes as written."""
    t = (text or "").strip()
    out = _NOTE_TAIL.sub("", t).strip()
    return out or t


def header(sender_name):
    return f"From {sender_name}:\n\n"


async def _relay(session, sender, recipient, body, history, *, as_written):
    """One relay to a name, an alias or "all". as_written: Chip's own message goes out unchanged
    (the msg_user tool, 27 Dec 2026); otherwise a summary is written for each recipient (!msg).
    Either way the text is "From <sender>:" + the body, and a delivered relay goes into the
    recipient's own history (25 Dec)."""
    from coordinator import send_signal, USERS

    sender_name = USERS.get(sender, {}).get("name", "Someone")
    recipient = (recipient or "").strip().lower()
    if recipient == "all":
        targets = get_all_phones(sender)
    else:
        phone, name = get_phone(recipient)
        if not phone:
            import chip_config
            known = ", ".join(u.get("name", "?") for u in chip_config.USERS_FULL.values())
            return f"Unknown recipient '{recipient}'. Household: {known}.", False
        targets = [(phone, name)]
    if not targets:
        return "No recipients found.", False

    active = None
    if not as_written:
        from skills.analyze import get_active_report
        active = get_active_report(sender)
    results, missed = [], []
    for phone, name in targets:
        if as_written:
            text = (body or "").strip()
        else:
            text = clean_summary(await summarize(sender_name, name, body, history, active,
                                                 sender_phone=sender, recipient_phone=phone))
        message = header(sender_name) + text
        ok = await send_signal(session, message, recipient=phone, kind="relay")
        if ok is False:
            missed.append(name)
            continue
        results.append(name)
        # 25 Dec 2026: the relay is in the recipient's own history, so Chip knows it said it
        # when they answer (it had been in nobody's history).
        try:
            import skills.history as _hist
            _hist.log_turn(name.lower(), "assistant", f"[relayed from {sender_name}] {message}")
        except Exception as e:
            print(f"⚠️ relay history: {e}")

    out = []
    if results:
        out.append(f"Sent to {', '.join(results)}." if not as_written else
                   f"Sent to {', '.join(results)} as written, under \"From {sender_name}:\". "
                   f"Confirm in one short line; don't repeat the message.")
    if missed:
        out.append(f"NOT delivered to {', '.join(missed)} (Signal did not confirm the send).")
    return " ".join(out) or "Nothing was sent.", False


async def relay_as_written(session, sender, recipient, message):
    """The msg_user tool: Chip's message, unchanged, under "From <sender>:". No model call."""
    return await _relay(session, sender, recipient, message, None, as_written=True)


@register("msg", help="Relay summary to user: !msg <name|all> [topic]")
async def handle_msg(session, sender, clean_text, rag_context, history):
    if not clean_text:
        return "Usage: !msg <name or all> [topic or instruction]", False
    # Parse recipient (a name, "all", or an alias of several words) and optional topic
    recipient, topic = split_recipient(clean_text)
    return await _relay(session, sender, recipient, topic, history, as_written=False)
