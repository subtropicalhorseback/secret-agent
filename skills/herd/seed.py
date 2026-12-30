"""
skills/herd/seed.py — the first herd book, as a proposal the admin approves
=========================================================================
3 Dec 2026 (Phase 4). The animals are on the herd memory page (the page whose
title mentions the herd). This turns that page into a herd-book proposal and
loads it only when the admin says yes — the same propose -> apply pattern as
skills/memory_import.py.

    propose()  one model call reads the page and returns animals and dated
               events; CODE then checks each item: every quote must be on the
               page word for word, the tag (and any name, birth and date) must
               be in its own quotes, a weight must not read as an estimate, and
               every item must pass the same store checks a chat write does
               (known tag, real past date, lb/kg, product + dose...). Writes
               data/herd/seed_proposal.json and seed_proposal.txt. Nothing is
               loaded.
    apply()    loads an approved proposal once (one transaction, the store
               checks run again; a hand-edited proposal is fine), then adds a
               short "Herd book" section to the herd page pointing at the table.
"""
import hashlib
import json
import os
import re
import shutil
import sys
import unicodedata
from datetime import date, datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from chip_config import WORKSPACE  # noqa: E402
from skills.herd import store  # noqa: E402

PAGE_TAG = re.compile(r"\{\{\s*([0-9]{4}-[0-9]{2}-[0-9]{2})?\s*·?\s*([0-9,\s]*)\}\}")
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
POINTER_HEAD = "## Herd book"
POINTER = ("- Each animal's own record (tag, name, birth, sire and dam, weights, treatments, moves, sales and "
           "deaths) is kept in the herd book, not on this page: use herd_lookup for it. This page keeps the "
           "plans and the story.")


def seed_dir():
    return os.getenv("CHIP_HERD_SEED_DIR") or f"{WORKSPACE}/data/herd"


def proposal_path():
    return os.path.join(seed_dir(), "seed_proposal.json")


# ─── the source page ─────────────────────────────────────────────────────────

def herd_page(user=None):
    """(user, letter, title, built_at, markdown) of the memory page about the herd."""
    from skills import memory_pages as mp
    users = [user] if user else sorted(d for d in os.listdir(mp.PAGES_ROOT)       # not copies like "x.partial-run"
                                       if os.path.isdir(os.path.join(mp.PAGES_ROOT, d))
                                       and re.fullmatch(r"[A-Za-z0-9_-]+", d)) \
        if os.path.isdir(mp.PAGES_ROOT) else []
    found = []
    for u in users:
        for letter, info in (mp._meta(u).get("pages") or {}).items():
            if re.search(r"\bherd\b", str(info.get("title", "")), re.I):
                p = os.path.join(mp._dir(u), f"{letter}.md")
                if os.path.exists(p):
                    found.append((u, letter, info.get("title", ""), info.get("built_at", ""),
                                  open(p, encoding="utf-8").read()))
    if len(found) != 1:
        raise ValueError(f"Expected one herd memory page, found {len(found)}" +
                         ("" if user else "; name the user with --user") + ".")
    return found[0]


# ─── the model step ──────────────────────────────────────────────────────────

S = {"type": "string"}
_Q = {"type": "array", "items": S}
_ANIMAL_KEYS = ("tag", "name", "species", "breed", "sex", "birth", "dam", "sire", "tag_colour", "status", "notes")
_EVENT_KEYS = ("date", "tag", "kind", "value", "unit", "product", "dose", "note")
SCHEMA = {"type": "object", "additionalProperties": False,
          "required": ["animals", "events", "not_seeded", "doubts"], "properties": {
              "animals": {"type": "array", "items": {
                  "type": "object", "additionalProperties": False,
                  "required": list(_ANIMAL_KEYS) + ["evidence"],
                  "properties": dict({k: S for k in _ANIMAL_KEYS}, evidence=_Q)}},
              "events": {"type": "array", "items": {
                  "type": "object", "additionalProperties": False,
                  "required": list(_EVENT_KEYS) + ["evidence"],
                  "properties": dict({k: S for k in _EVENT_KEYS}, evidence=_Q)}},
              "not_seeded": {"type": "array", "items": {
                  "type": "object", "additionalProperties": False, "required": ["what", "why"],
                  "properties": {"what": S, "why": S}}},
              "doubts": _Q}}

PROMPT = """You are turning one page of a rancher's memory notes into a herd book: one record per individually
identified animal, plus the dated things that have happened to each. Today is {today}. Code checks every item
against the page and the rules below, and the owner reviews the result before anything is loaded, so leave out
anything you are not sure of and say why.

READING THE PAGE: lines under "Changed or resolved" are history (what is left of the arrow is no longer true).
"Open questions" are unresolved: carry the ones that matter for the records into doubts; never answer them.

ANIMALS
- Seed only animals the page identifies by an ear tag (a number such as #41 or a code such as C2) that belong to
  this place now. Leave out, and list in not_seeded with the reason: animals known only as a group or flock (no
  individual tags), animals sold or dead as a group or lot, another owner's animals named only as a sire or dam,
  dogs and pets.
- tag: as written, without '#'. name: only when one sentence of the page ties that name to that tag; otherwise
  "" (never guess which name goes with which tag).
- species: cattle, chicken, goat, sheep, pig, horse or other. sex: the animal's class now: bull, steer, heifer,
  cow, female, male or unknown (a castrated male is a steer).
- birth: YYYY-MM-DD, YYYY-MM or YYYY, exactly as precise as the page (never invent a day or a month); "" if not
  given. Where the page gives two values, use the one in the main current birth line, put the other in notes
  and add a doubt.
- breed, dam, sire: as the page gives them (free text, e.g. "the breeder's bull"), or "". tag_colour: only
  if stated. status: active unless the page says this animal was sold or died.
- notes: at most two short sentences of identity detail (cross, markings, temperament). No plans, no prices,
  no weights.
- evidence: one or more quotes copied EXACTLY from the page (whole clauses; no ellipses; leave out the {{{{...}}}}
  tags) that between them show the tag and every value you give. A name must be in the same quote as its tag.

EVENTS (only what has already happened, on a day the page states)
- kind: weight, treatment, breeding, move, sale, death or note. date: YYYY-MM-DD. If the page gives only a
  month, or no date, leave the event out and list it in not_seeded.
- weight: ONLY a weight someone measured (scale or tape) on a stated day: value = the number, unit = lb or kg,
  note = how and by whom it was measured. Estimates, judgements by eye and planning numbers are not weights;
  a dated estimate may be a note event ("weight estimate ..., not weighed").
- treatment: product and dose are both required. If the page lacks either, use a note event (when it is dated
  and about one tagged animal) or leave it out.
- move: arrivals, pen or pasture moves (note: where from or to). breeding: exposures, AI, preg checks.
  Births are the animal's birth field, not events.
- One event per animal: a group move or arrival becomes one event for each tag named.
- Never record plans, bookings, schedules, or anything dated after today.
- value: the number as text, or "". unit, product, dose: "" when they don't apply. note: one short sentence.
- evidence: quotes copied exactly from the page; ONE quote must show both the tag (or the animal's name) and
  the date.

doubts: short questions for the owner where the page conflicts, is unsure, or leaves a gap that matters for the
records (names not matched to tags, conflicting birth months, a missing ear tag, and so on).

PAGE
{page}"""


def _model(prompt):
    from skills import llm
    return llm.claude_json(prompt, SCHEMA, model=llm.OPUS, effort="medium", max_tokens=32000)


# ─── code checks ─────────────────────────────────────────────────────────────

def _norm(s):
    s = unicodedata.normalize("NFKC", str(s or ""))
    for a, b in (("–", "-"), ("—", "-"), ("‘", "'"), ("’", "'"), ("“", '"'), ("”", '"'), ("×", "x")):
        s = s.replace(a, b)
    s = PAGE_TAG.sub(" ", s).replace("**", "")
    return re.sub(r"\s+", " ", s).strip().lower()


def _clean_quote(q):
    return _norm(q).strip(" .;:,\"'-")


def _tag_in(tag, q):
    t = re.escape(tag.lower())
    pat = rf"(?:#|\btags?\s*#?\s*){t}\b" if tag.isdigit() else rf"(?<![\w#-]){t}\b"
    return re.search(pat, q) is not None


def _word_in(word, q):
    return bool(word) and re.search(rf"(?<!\w){re.escape(word.lower())}(?!\w)", q) is not None


def _month_pat(m):
    return MONTHS[m - 1] + r"\w*\.?"


def _date_in(d, q):
    if d.isoformat() in q:
        return True
    mon, day = _month_pat(d.month), rf"0?{d.day}(?:st|nd|rd|th)?"
    if not re.search(rf"(?<![\d.,$]){day}\s+(?:of\s+)?{mon}(?!\w)|(?<!\w){mon}\s+{day}(?![\d])", q):
        return False
    years = re.findall(r"\b(?:19|20)\d\d\b", q)
    return not years or str(d.year) in years


def _birth_in(b, quotes):
    if len(b) == 10:
        return any(_date_in(date.fromisoformat(b), q) for q in quotes)
    if len(b) == 7:
        y, m = b[:4], int(b[5:7])
        return any(re.search(rf"(?<!\w){_month_pat(m)}\s+{y}\b", q) for q in quotes)
    return any(re.search(rf"\b{b}\b", q) for q in quotes)


def _fact_ids(quotes, page_lines):
    ids = set()
    for q in quotes:
        for raw, norm in page_lines:
            if q in norm:
                for m in PAGE_TAG.finditer(raw):
                    ids |= {int(x) for x in re.findall(r"\d+", m.group(2) or "")}
    return sorted(ids)


def _quotes(item, page_norm):
    """The item's quotes, normalised, or a reason they can't be used."""
    raw = [q for q in (item.get("evidence") or []) if str(q).strip()]
    if not raw:
        return None, "no quote from the page"
    qs = [_clean_quote(q) for q in raw]
    for q, r in zip(qs, raw):
        if len(q) < 8 or q not in page_norm:
            return None, f"quote not found on the page word for word: \"{str(r)[:90]}\""
    return qs, ""


def check_animal(a, page_norm):
    qs, why = _quotes(a, page_norm)
    if qs is None:
        return None, why
    tag = store.norm_tag(a.get("tag"))
    if not any(_tag_in(tag, q) for q in qs):
        return None, f"tag {tag} isn't in its own quotes"
    name = str(a.get("name") or "").strip()
    if name and not any(_tag_in(tag, q) and _word_in(name, q) for q in qs):
        return None, f"the name {name} isn't tied to tag {tag} in one quote"
    birth = str(a.get("birth") or "").strip()
    if birth and re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", birth) and not _birth_in(birth, qs):
        return None, f"birth {birth} isn't in its quotes"
    return qs, ""


_ESTIMATE = re.compile(r"estimat|unverified|guess|by eye|eyeball|~\s*\d|\d\s*-\s*\d[\d,]*\s*(?:lb|kg)", re.I)


def check_event(e, page_norm, names):
    qs, why = _quotes(e, page_norm)
    if qs is None:
        return None, why
    tag = store.norm_tag(e.get("tag"))
    try:
        d = date.fromisoformat(str(e.get("date") or "").strip()) \
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(e.get("date") or "").strip()) else None
    except ValueError:
        d = None
    if d is None:
        return None, f"the date must be YYYY-MM-DD (got '{e.get('date')}')"
    name = names.get(tag, "")
    if not any((_tag_in(tag, q) or _word_in(name, q)) and _date_in(d, q) for q in qs):
        return None, f"no quote shows both tag {tag} and {d.isoformat()}"
    if str(e.get("kind") or "").strip().lower() == "weight":
        v = str(e.get("value") or "").replace(",", "").strip()
        num = v[:-2] if v.endswith(".0") else v
        if not num or not any(re.search(rf"(?<![\d.]){re.escape(num)}(?![\d])", q.replace(",", "")) for q in qs):
            return None, f"the weight {v} isn't in its quotes"
        if any(_ESTIMATE.search(q) for q in qs):
            return None, "the page gives this weight as an estimate, not a measurement"
    return qs, ""


# ─── propose / summary / apply ───────────────────────────────────────────────

def _as_event(e):
    return {k: (str(e.get(k) or "").strip()) for k in _EVENT_KEYS}


def _as_animal(a):
    return {k: (str(a.get(k) or "").strip()) for k in _ANIMAL_KEYS}


def build(md, out, today=None):
    """The model's reply -> (animals, events, rejected), every item checked."""
    today = today or date.today()
    page_norm = _norm(md)
    page_lines = [(ln, _norm(ln)) for ln in md.splitlines()]
    scratch = store.connect(":memory:")
    animals, events, rejected = [], [], []
    try:
        for a in out.get("animals") or []:
            label = f"animal tag {a.get('tag')}"
            try:
                qs, why = check_animal(a, page_norm)
                if qs is None:
                    raise store.HerdError(why)
                rec = _as_animal(a)
                store.add_animal(scratch, rec, "seed", today)
                rec["tag"] = store.norm_tag(rec["tag"])
                rec["evidence"], rec["fact_ids"] = list(a.get("evidence") or []), _fact_ids(qs, page_lines)
                animals.append(rec)
            except store.HerdError as ex:
                rejected.append({"item": label, "reason": str(ex), "data": _as_animal(a)})
        names = {r["tag"]: r["name"] for r in animals}
        for e in sorted(out.get("events") or [], key=lambda x: str(x.get("date") or "")):
            label = f"event {e.get('date')} tag {e.get('tag')} {e.get('kind')}"
            try:
                qs, why = check_event(e, page_norm, names)
                if qs is None:
                    raise store.HerdError(why)
                rec = _as_event(e)
                row = store.log_event(scratch, rec, "seed", today)
                rec["tag"], rec["kind"] = row["tag"], row["kind"]
                rec["evidence"], rec["fact_ids"] = list(e.get("evidence") or []), _fact_ids(qs, page_lines)
                events.append(rec)
            except store.HerdError as ex:
                rejected.append({"item": label, "reason": str(ex), "data": _as_event(e)})
    finally:
        scratch.close()
    return animals, events, rejected


def propose(user=None, json_call=None, today=None, page=None):
    """Read the herd page, one model call, code checks, save the proposal.
    Nothing is loaded into the herd book."""
    today = today or date.today()
    u, letter, title, built_at, md = page or herd_page(user)
    prompt = PROMPT.format(today=today.isoformat(), page=md)
    out = (json_call or _model)(prompt)
    animals, events, rejected = build(md, out, today)
    prop = {"id": datetime.now().strftime("%Y%m%d-%H%M%S"), "created": datetime.now().isoformat(timespec="seconds"),
            "user": u, "page": {"letter": letter, "title": title, "built_at": built_at,
                                "sha256": hashlib.sha256(md.encode()).hexdigest()},
            "animals": animals, "events": events, "rejected": rejected,
            "not_seeded": out.get("not_seeded") or [], "doubts": out.get("doubts") or [],
            "applied_at": None}
    save(prop)
    return prop


def save(prop):
    os.makedirs(seed_dir(), exist_ok=True)
    p = proposal_path()
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(prop, f, indent=1, ensure_ascii=False)
    os.replace(tmp, p)
    with open(os.path.join(seed_dir(), "seed_proposal.txt"), "w", encoding="utf-8") as f:
        f.write(summary(prop) + "\n")


def load(path=None):
    return json.load(open(path or proposal_path(), encoding="utf-8"))


def summary(prop):
    pg = prop.get("page") or {}
    L = [f"Herd book seed proposal {prop['id']}, from memory page {pg.get('letter')} \"{pg.get('title')}\" "
         f"(built {pg.get('built_at')}).",
         f"{len(prop['animals'])} animals, {len(prop['events'])} events. Code rejected {len(prop['rejected'])} "
         f"item(s); {len(prop['not_seeded'])} thing(s) left out by the reader; {len(prop['doubts'])} question(s).",
         "Nothing is loaded until the admin approves: venv/bin/python3 scripts/herd_seed.py --apply",
         "To correct something first, edit data/herd/seed_proposal.json; every item is checked again on apply.",
         "", "ANIMALS"]
    for a in sorted(prop["animals"], key=lambda r: store._tag_key(r["tag"])):
        L.append("  " + " · ".join(x for x in (f"tag {a['tag']}", a["name"], a["sex"], a["species"], a["breed"],
                                                f"born {a['birth']}" if a["birth"] else "born ?", a["status"] or "active")
                                   if x))
        extra = "; ".join(x for x in (f"dam {a['dam']}" if a["dam"] else "", f"sire {a['sire']}" if a["sire"] else "",
                                      f"ear tag {a['tag_colour']}" if a["tag_colour"] else "", a["notes"]) if x)
        if extra:
            L.append(f"      {extra}")
        if a.get("fact_ids"):
            L.append(f"      from facts {', '.join('#' + str(i) for i in a['fact_ids'][:12])}")
    L += ["", "EVENTS (by date)"]
    for e in sorted(prop["events"], key=lambda r: (r["date"], store._tag_key(r["tag"]))):
        s = f"  {e['date']} tag {e['tag']} {e['kind']}"
        if e["value"]:
            s += f" {e['value']}" + (f" {e['unit']}" if e["unit"] else "")
        if e["product"]:
            s += f" {e['product']}" + (f", {e['dose']}" if e["dose"] else "")
        if e["note"]:
            s += f" - {e['note']}"
        L.append(s)
    if prop["rejected"]:
        L += ["", "REJECTED BY CODE (not in the proposal)"]
        L += [f"  {r['item']}: {r['reason']}" for r in prop["rejected"]]
    if prop["not_seeded"]:
        L += ["", "LEFT OUT BY THE READER"]
        L += [f"  {n.get('what')}: {n.get('why')}" for n in prop["not_seeded"]]
    if prop["doubts"]:
        L += ["", "QUESTIONS FOR THE ADMIN"]
        L += [f"  {i}. {d}" for i, d in enumerate(prop["doubts"], 1)]
    if prop.get("applied_at"):
        L += ["", f"Applied at {prop['applied_at']}: {json.dumps(prop.get('result'), ensure_ascii=False)}"]
    return "\n".join(L)


def apply(path=None, today=None, conn=None, page_pointer=True):
    """Load an approved proposal once: one transaction, every item through the
    store checks again (items already in the book are skipped and said so)."""
    today = today or date.today()
    prop = load(path)
    if prop.get("applied_at"):
        return f"Herd seed {prop['id']} was already applied at {prop['applied_at']}."
    src = f"seed:{prop['id']}"
    c = conn or store.connect()
    done = {"animals": 0, "events": 0, "skipped": []}
    try:
        for a in prop["animals"]:
            try:
                store.add_animal(c, {k: a.get(k, "") for k in _ANIMAL_KEYS}, src, today)
                done["animals"] += 1
            except store.HerdError as e:
                done["skipped"].append(f"animal {a.get('tag')}: {e}")
        for e in sorted(prop["events"], key=lambda r: str(r.get("date") or "")):
            try:
                store.log_event(c, {k: e.get(k, "") for k in _EVENT_KEYS}, src, today)
                done["events"] += 1
            except store.HerdError as ex:
                done["skipped"].append(f"event {e.get('date')} tag {e.get('tag')} {e.get('kind')}: {ex}")
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        if conn is None:
            c.close()
    prop["applied_at"] = datetime.now().isoformat(timespec="seconds")
    prop["result"] = done
    pointer = ""
    if page_pointer and done["animals"]:
        pointer = add_pointer(prop.get("user"), (prop.get("page") or {}).get("letter"))
    prop["pointer"] = pointer
    save(prop)
    return (f"Herd seed {prop['id']} applied: {done['animals']} animals, {done['events']} events"
            + (f", {len(done['skipped'])} skipped ({'; '.join(done['skipped'][:5])})" if done["skipped"] else "")
            + "." + (f" {pointer}" if pointer else ""))


def add_pointer(user, letter):
    """One short section at the top of the herd page saying where roster detail
    lives. The page is backed up to data/herd/ first and re-indexed after."""
    if not user or not letter:
        return "Herd page not named in the proposal; no pointer added."
    from skills import memory_pages as mp
    p = os.path.join(mp._dir(user), f"{letter}.md")
    if not os.path.exists(p):
        return f"Herd page {letter} not found; no pointer added."
    md = open(p, encoding="utf-8").read()
    if POINTER_HEAD in md.splitlines():
        return "The herd page already points at the herd book."
    os.makedirs(seed_dir(), exist_ok=True)
    shutil.copy2(p, os.path.join(seed_dir(), f"{letter}.md.bak_{datetime.now():%Y%m%d_%H%M%S}"))
    lines = md.splitlines()
    head, rest = lines[:1], lines[1:]
    while rest and not rest[0].strip():
        rest = rest[1:]
    with open(p, "w", encoding="utf-8") as f:
        f.write("\n".join(head + ["", POINTER_HEAD, POINTER, ""] + rest) + "\n")
    try:
        mp.index(user, [letter])
        return f"Page {letter} now points at the herd book."
    except Exception as e:
        return (f"Page {letter} now points at the herd book (re-index failed: {type(e).__name__}; it is "
                f"picked up the next time the page is rebuilt).")
