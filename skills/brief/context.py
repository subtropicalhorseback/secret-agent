"""
skills/brief/context.py — context and assessment after each sourced story
=========================================================================
29 Nov 2026: the brief chopped single-source articles into clunky pieces; it
needs outside context so a reader understands the situation objectively, ICD 203
likelihood/confidence language, a counter-position check and a "cold reader"
pass, without over-constraining the final write.

The sourced paragraphs stay exactly as validated (every sentence cited, numbers
checked). After each, Chip adds a short note from its own knowledge — what this
is about, the background, what is likely next — set apart in italics so sourced
fact and Chip's judgement are never confused. Code checks every note:

  K1  no quoted speech (quotes belong to sources)
  K2  no figure that isn't in the sourced paragraph (years excepted)
  K3  an outlook names an ICD 203 likelihood term and a confidence level
  K4  at most MAX_WORDS words

A Sonnet cold reader then reads each section as its reader would; Opus
revises the notes once to answer it (context_cold_reader in
config/brief.yaml). A note that still breaks a check loses the offending
sentence; a note left empty is simply omitted.

Brief v3 (editor: true): one note per thread — several stories the editor
judged parts of one whole get one note (100 words) saying how they fit, from
the editor's link line. The writer is told today's date and that its own
knowledge ends around mid-2026, and gets, to check against only, the verified
claims of the same articles that weren't printed (so it stops writing "the
reporting doesn't say" about things the article does say).

3 Dec 2026: both prompts get the reader (config/brief.yaml `reader:`). The
notes had defined basic terms the reader already knew,
because the writer was asked for "the background a newcomer needs" and the
cold reader read "as someone who has NOT followed the news". Now: the so-what
for him, background only for what he couldn't place, never definitions.
"""
import json
import re

DEFAULT_READER = "a well-read reader who follows the news."
MAX_WORDS = 75
MAX_WORDS_THREAD = 100      # a note after several stories the editor grouped as one (brief v3)
ICD_TERMS = ("almost no chance", "very unlikely", "unlikely", "roughly even chance", "likely", "very likely",
             "almost certain")
ICD_SCALE = ("almost no chance (1-5%), very unlikely (5-20%), unlikely (20-45%), roughly even chance (45-55%), "
             "likely (55-80%), very likely (80-95%), almost certain (95-99%)")

ASSESS_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["notes"], "properties": {
    "notes": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                         "required": ["paragraph", "note"],
                                         "properties": {"paragraph": {"type": "integer"},
                                                        "note": {"type": "string"}}}}}}
COLD_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["issues"], "properties": {
    "issues": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                          "required": ["paragraph", "problems"],
                                          "properties": {"paragraph": {"type": "integer"},
                                                         "problems": {"type": "array", "items": {"type": "string"}}}}}}}

ASSESS_PROMPT = """You are adding context to a morning news brief for one reader: {reader}
Today is {today}. Your
own knowledge ends around mid-2026: anything that may have changed since (who holds an office, results,
negotiations, prices), date it ("as of mid-2026") or leave it out.

Below are the numbered items of one section. Each item is one story, or several stories (separated by ¶) that
the editor judged parts of one larger story — its "link" line says why. Every sentence was written strictly
from the cited reporting; the outlets are listed. The brief prints your note after the item, in italics, as
Chip's own context. For each item, write the note a knowledgeable colleague would add for this reader, so he
understands it objectively:
- the so-what for him: why it matters, what it changes, what to watch next. Add background only for what he
  couldn't place (a little-known person, group, place or programme). Never define an institution, a
  well-known company, or a common legal, trade, financial or technical term: he knows them;
- for several stories, how they fit together, in your own words (if they don't, say nothing about it);
- when a story rests on one interested party's account (a government, company, campaign or advocacy group
  speaking for itself), say whose account it is in one plain clause — never invent the other side's argument;
- if useful, the likely next step as an ICD 203 judgement: one term from the scale ({scale}) and your
  confidence (low, moderate or high), e.g. "Outlook: likely (55-80%) that ..., moderate confidence."
Rules: complete, plain sentences, at most {max_words} words ({max_thread} for an item with several stories);
never fragments, lists or headings. At most one clause about what the reporting leaves out, and never about
anything under "also in the reporting" (that is there to check against, not to print). Only what you know with
confidence: never guess who an unnamed person is, or which meeting, place or date is meant. No quotations; no
figures other than years unless the item gives them; don't restate the item or comment on its wording. If an
item needs nothing, return an empty note.
{fixes}
SECTION: {section}
{paragraphs}"""

COLD_PROMPT = """Read this section of a morning news brief as its reader: {reader}
Each sourced paragraph is followed by a context note in brackets. For each paragraph, list at most two things
that would genuinely leave this reader confused or misled: a person, group, place or programme he couldn't
place; no sense of why it matters to him; or one interested party's side presented without saying so. Never
flag an institution, a well-known company, or a common legal, trade, financial or technical term: he knows
them, and a definition would waste his time. Don't ask for details the reporting simply lacks (dates, figures,
casualties, outcomes), only what a knowledgeable note could explain. An empty list when the paragraph and its
note are clear enough.

SECTION: {section}
{paragraphs}"""


def _words(t):
    return len(re.findall(r"\S+", t or ""))


def _figures(t):
    return {re.sub(r"[,\s]", "", m) for m in re.findall(r"\d[\d,.]*", t or "")}


def check_note(note, paragraph, max_words=MAX_WORDS):
    """(kept_note, problems). Sentences breaking K1/K2 are dropped; K3/K4 are
    fixed by trimming. Pure, so the rules are testable."""
    problems = []
    allowed = _figures(paragraph)
    kept = []
    for sent in re.split(r"(?<=[.!?])\s+|(?<=[.!?][\"”’)])\s+", (note or "").strip()):
        if not sent:
            continue
        if re.search(r"[\"“”]", sent):
            problems.append("K1: quotation")
            continue
        bare = re.sub(r"\(\s*\d{1,2}\s*[-–]\s*\d{1,3}\s*%\s*\)", "", sent)      # an ICD range is not a fact
        figs = [f for f in _figures(bare) if not re.fullmatch(r"(19|20)\d\d", f.strip("."))]
        bad = [f for f in figs if f.strip(".") not in {a.strip(".") for a in allowed}]
        if bad:
            problems.append(f"K2: figures not in the paragraph {bad}")
            continue
        if re.match(r"(?i)\s*outlook\b", sent):
            low = sent.lower()
            if not any(term in low for term in ICD_TERMS) or not re.search(r"\b(low|moderate|high)\s+confidence", low):
                problems.append("K3: outlook without an ICD likelihood term and confidence")
                continue
        kept.append(sent)
    out = " ".join(kept)
    while _words(out) > max_words and len(kept) > 1:
        kept.pop()
        out = " ".join(kept)
        problems.append("K4: too long — trimmed")
    if _words(out) > max_words:
        out = " ".join(out.split()[:max_words]).rstrip(",;:") + "…"
    return out, problems


def _numbered(paras, notes=None):
    lines = []
    for i, p in enumerate(paras, 1):
        lines.append(f"[{i}] {p['text']}  (outlets: {p.get('outlets') or 'unknown'})")
        if notes is None:
            if p.get("link"):
                lines.append(f"    link: {p['link']}")
            if p.get("also"):
                lines.append("    also in the reporting (check only): " + " | ".join(p["also"]))
        else:
            lines.append(f"    [context: {notes.get(i, '') or '(none)'}]")
    return "\n".join(lines)


def assess(section, paras, call=None, fixes=None, today=None, reader=None):
    """paras: [{text, outlets, link?, also?}] -> {item number: note}."""
    fix_txt = ("\nA cold reader flagged these problems; answer them in the notes where general knowledge can, "
               "still two to four plain sentences each:\n" +
               "\n".join(f"- paragraph {i}: {'; '.join(ps)}" for i, ps in sorted(fixes.items()))) if fixes else ""
    from datetime import date
    prompt = ASSESS_PROMPT.format(reader=(reader or DEFAULT_READER).strip(), scale=ICD_SCALE, max_words=MAX_WORDS,
                                  max_thread=MAX_WORDS_THREAD, fixes=fix_txt,
                                  section=section, paragraphs=_numbered(paras),
                                  today=f"{(today or date.today()):%A %d %B %Y}")
    if call:
        out = call(prompt, ASSESS_SCHEMA)
    else:
        from skills import llm
        out = llm.claude_json(prompt, ASSESS_SCHEMA, model=llm.OPUS, effort="high", max_tokens=8000)
    return {int(n["paragraph"]): str(n.get("note") or "").strip() for n in out.get("notes", [])
            if 1 <= int(n.get("paragraph", 0)) <= len(paras)}


def cold_read(section, paras, notes, call=None, reader=None):
    """-> {paragraph number: [problems]} (only paragraphs with problems)."""
    prompt = COLD_PROMPT.format(reader=(reader or DEFAULT_READER).strip(), section=section,
                                paragraphs=_numbered(paras, notes))
    if call:
        out = call(prompt, COLD_SCHEMA)
    else:
        from skills import llm
        out = llm.claude_json(prompt, COLD_SCHEMA, model=llm.SONNET, effort="medium", max_tokens=4000)
    return {int(x["paragraph"]): [p for p in x.get("problems", []) if str(p).strip()]
            for x in out.get("issues", []) if x.get("problems") and 1 <= int(x.get("paragraph", 0)) <= len(paras)}


def notes_for(section, paras, calls=None, log=None, today=None, cold=True, reader=None):
    """The whole step: assess -> cold read (when `cold`) -> one revision ->
    code checks. paras: one item per story or thread ({text, outlets, link?,
    also?, multi?}). Returns ([note per item, '' when none], record) — never
    raises; a failure leaves the section without notes."""
    calls = calls or {}
    record = {"cold_read": {}, "problems": {}}
    try:
        notes = assess(section, paras, calls.get("assess"), today=today, reader=reader)
        issues = cold_read(section, paras, notes, calls.get("cold"), reader=reader) if cold else {}
        record["cold_read"] = issues
        if issues:
            revised = assess(section, paras, calls.get("assess"), fixes=issues, today=today, reader=reader)
            notes.update({k: v for k, v in revised.items() if v or k in issues})
        out = []
        for i, p in enumerate(paras, 1):
            kept, probs = check_note(notes.get(i, ""), p["text"],
                                     MAX_WORDS_THREAD if p.get("multi") else MAX_WORDS)
            if probs:
                record["problems"][i] = probs
            out.append(kept)
        return out, record
    except Exception as e:
        record["error"] = f"{type(e).__name__}: {str(e)[:200]}"
        if log:
            log(record["error"])
        return ["" for _ in paras], record
