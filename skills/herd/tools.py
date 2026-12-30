"""
skills/herd/tools.py — the herd book's tools (found by skills/skill_loader.py)
============================================================================
herd_lookup reads. herd_log, herd_add and herd_update write to Chip's own herd
book. That is inside Chip, so they are not 'write' tools in the loader's sense
(those change something outside Chip); like update_memory they run only in a
turn that began with the user's own Signal message, is not a background result
turn and has not read outside content (provenance.memory_edit_allowed), so a
line hidden in a web page or a mail can't change the herd book. Every write is
checked by skills/herd/store.py and refused with a one-line reason.
herd_lookup and herd_log are offered to every user (3 Dec 2026); a herd_log from anyone
but the admin's own phone is held as a draft for his OK (skills/herd/drafts.py), and only
he adds animals or changes records. Replies are plain text.
"""
import asyncio

from skills.herd import drafts, store

S = {"type": "string"}
_ANIMAL = {
    "name": {"type": "string", "description": "The animal's name, only if the user tied it to this tag."},
    "species": {"type": "string", "description": "cattle, chicken, goat, sheep, pig, horse, donkey, dog, turkey, "
                                                 "duck or other."},
    "breed": S,
    "sex": {"type": "string", "description": "bull, steer, heifer, cow, female, male, castrated, hen, rooster or "
                                             "unknown."},
    "birth": {"type": "string", "description": "YYYY-MM-DD, or YYYY-MM / YYYY when that is all that is known."},
    "dam": {"type": "string", "description": "Mother: a tag in the herd book or a description."},
    "sire": {"type": "string", "description": "Father: a tag in the herd book or a description."},
    "tag_colour": S,
    "notes": {"type": "string", "description": "Short identity notes (markings, temperament). Not plans."},
}
CHIP_TOOLS = [
    {"name": "herd_lookup",
     "description": (
         "The herd book: the ranch's record of every tagged animal (tag, name, species, breed, sex, birth, dam, "
         "sire, ear-tag colour, status) and what has happened to it (weights, treatments, breeding, moves, "
         "sales, deaths, notes), each with its date. Use it, not memory, for ANY question about a particular "
         "animal, a tag, names, head counts, ages, weights, treatments or who is in the herd: memory notes about "
         "animals can be stale, the herd book is the record. Give tag (41, C2) or name for one animal and its "
         "history; species/sex/status for the roster (status defaults to active; 'all' includes sold and dead); "
         "kind and/or since for events across the herd (e.g. every treatment since 2026-10-01). If it says no "
         "weight is recorded, say so; never present an estimate as a weight. Read-only."),
     "any_user": True,
     "input_schema": {"type": "object", "properties": {
         "tag": S, "name": S, "species": S,
         "sex": {"type": "string", "description": "female, male, or a class such as heifer or steer."},
         "status": {"type": "string", "enum": list(store.STATUSES) + ["all"]},
         "kind": {"type": "string", "enum": list(store.KINDS)},
         "since": {"type": "string", "description": "YYYY-MM-DD"},
         "limit": {"type": "integer"}}}},
    {"name": "herd_log",
     "description": (
         "Record one thing that happened to one animal in the herd book. Use this, not remember_fact, for "
         "anything that happened to an animal. kind: weight (value and unit lb or kg; say in note how it was "
         "measured: scale, tape or estimate), treatment (product and dose both required, e.g. product "
         "'pour-on wormer', dose '10 ml'), breeding (note: the bull or semen and what happened: exposed, AI, "
         "preg check result), move (note: where to), sale (sets the animal sold; value = price if known), "
         "death (sets it dead; note = cause), or note. date = the day it happened as YYYY-MM-DD, worked out "
         "from today's date; never a future date (plans are not events). ONLY WHAT HAS HAPPENED: log what the "
         "user says was done ('moved him', 'she jumped in', 'gave 10 ml'). 'Might', 'going to', 'thinking "
         "about', 'tomorrow', or a yes to your own suggestion is a plan: do not log it; say it will go in the "
         "book when they say it's done. Only the animals they named. The tag must already be in the herd "
         "book (herd_add first for a new animal). One animal per call: for a group, call once per tag. Code "
         "checks every field and refuses with a reason: fix the input or ask the user, and never say it was "
         "logged unless the reply says Logged. From anyone but the admin it is held as a note for his OK "
         "(the reply gives its H number): say it is noted for his OK, not logged. The tag may be the "
         "animal's name."),
     "any_user": True,
     "input_schema": {"type": "object", "properties": {
         "tag": S, "date": {"type": "string", "description": "YYYY-MM-DD, the day it happened"},
         "kind": {"type": "string", "enum": list(store.KINDS)},
         "value": {"type": "number"}, "unit": S, "product": S, "dose": S, "note": S},
         "required": ["tag", "date", "kind"]}},
    {"name": "herd_add",
     "owner_only": True,      # only he adds animals (code refuses anyone else)
     "description": (
         "Add a NEW animal to the herd book (check herd_lookup first: a tag already in the book is refused). "
         "tag = its ear tag (e.g. 41 or C2); species is required. It starts active; log a later sale or death "
         "with herd_log, and anything that happened to it (arrival, treatment, weight) with herd_log too."),
     "input_schema": {"type": "object", "properties": dict({"tag": S}, **_ANIMAL),
                      "required": ["tag", "species"]}},
    {"name": "herd_update",
     "owner_only": True,      # only he changes records
     "description": (
         "Correct or fill in a known animal's record in the herd book: name, species, breed, sex, birth, dam, "
         "sire, tag_colour, notes, a new ear tag (new_tag, e.g. after a lost tag) or status active/other. A "
         "sale or death goes through herd_log. Every change is kept as a dated note in the animal's history."),
     "input_schema": {"type": "object", "properties": dict(
         {"tag": S, "new_tag": S, "status": {"type": "string", "enum": ["active", "other"]}}, **_ANIMAL),
         "required": ["tag"]}},
]

REFUSED = ("Not saved: the herd book only changes in a turn that starts with your own Signal message and "
           "hasn't read outside content (web pages, mail). It can be done in the next message.")


def _writes_ok():
    try:
        from skills import provenance
        return provenance.memory_edit_allowed()
    except Exception:
        return False


WRITES_OK = _writes_ok          # the gate; tests replace it


NOT_YOURS = ("Only the admin adds animals or changes their records. Tell me what you saw or did and I'll "
             "pass it to him as a herd note (herd_log).")


def _is_admin(sender):
    """The admin's own phone writes straight to the book; anyone else's herd_log is a draft."""
    try:
        from chip_config import ADMIN_PHONE
        return bool(sender) and sender == ADMIN_PHONE
    except Exception:
        return False


def _admin_name():
    try:
        from chip_config import ADMIN_NAME
        return ADMIN_NAME
    except Exception:
        return "the admin"


def _who(sender):
    try:
        from chip_config import name_by_phone
        return name_by_phone(sender, "") or "someone"
    except Exception:
        return "someone"


def _source(sender, tool):
    try:
        from chip_config import name_by_phone
        who = name_by_phone(sender, "") if sender else ""
    except Exception:
        who = ""
    return f"{tool}:{who or 'chat'}"


def run(name, a, sender="", today=None, conn=None):
    a = dict(a or {})
    if name == "herd_lookup":
        c = conn or store._read_only()
        if c is None:
            return store.EMPTY
        try:
            return store.lookup(c, a, today)
        finally:
            if conn is None:
                c.close()
    if name not in ("herd_log", "herd_add", "herd_update"):
        return f"unknown tool {name}"
    if not WRITES_OK():
        return REFUSED
    if not _is_admin(sender):
        if name != "herd_log":
            return NOT_YOURS
        c = conn or store.connect()
        try:
            hid, line = drafts.make(c, a, _who(sender), sender, today)
            return (f"Noted for {_admin_name()}'s OK as H{hid} (it goes in the herd book when he approves "
                    f"it): {line}. Tell them so in one short sentence with the H number; nothing else.")
        except store.HerdError as e:
            return f"Not noted: {e}"
        finally:
            if conn is None:
                c.close()
    c = conn or store.connect()
    try:
        src = _source(sender, name)
        if name == "herd_log":
            e = store.log_event(c, a, src, today)
            c.commit()
            msg = f"Logged in the herd book, tag {e['tag']}: {store.event_line(e)}."
            if e["kind"] in ("sale", "death"):
                msg += f" Tag {e['tag']} is now {store.get(c, e['tag'])['status']}."
            return msg
        if name == "herd_add":
            r = store.add_animal(c, a, src, today)
            c.commit()
            return f"Added to the herd book: {store.describe(r)}."
        r, said = store.update_animal(c, a.get("tag"), a, src, today)
        c.commit()
        return f"Updated in the herd book ({'; '.join(said)}). Now: {store.describe(r)}."
    except store.HerdError as e:
        c.rollback()
        return f"Not saved: {e}"
    finally:
        if conn is None:
            c.close()


def chip_available():
    """Hidden until the book has animals (3 Dec 2026): an empty book's tools would
    send every animal question to a table with no record, and an early herd_add
    would collide with the seed. The skill loader asks on every call, so the tools
    appear as soon as the admin's approved seed is applied — no restart."""
    return store.has_animals()


async def chip_tool(name, tool_input, *, sender, tier, session):
    return await asyncio.to_thread(run, name, tool_input, sender)
