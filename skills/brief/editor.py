"""
skills/brief/editor.py — the desk editor: one look at every story before the writing
===================================================================================
29 Nov 2026: each story is composed on its own and in parallel, but
without losing stories that are really pieces of one whole (a port strike, a
freight-rate spike and a retailer's warning can all be one story). Code can't
see those links: the log-only threader put nearly every claim in a "story" of
its own, and connected articles may share no names (cosine 0.67-0.69).

One call sees every candidate story and returns threads: which stories sit
together, in which section, in what order, with one line on what links them.
The line goes to the context-note writer only; the sourced paragraphs never
see it. It may also drop an item that is not news (a product price listing).

3 Dec 2026: within a thread the editor also marks stories that report the
SAME event (one hearing, one warning, one ruling, told by different outlets).
Code merges those into one story, written as one paragraph citing every
outlet, but only when their lead facts are alike enough (pipeline
MERGE_COS_MIN). Before, one event from three outlets ran as three near-copies
while the editor's own link line said both covered it. Connected stories
(cause and effect, a reaction, a rival's move) still sit side by side.

Code checks everything it returns:

  - every story lands in exactly one thread or in dropped; any it leaves out
    becomes a thread of its own in its own section;
  - at most MAX_PER_THREAD stories a thread (the rest stand alone);
  - an unknown section falls back to the lead story's;
  - at most DROP_CAP of the stories are dropped (the rest stand alone);
  - same_event groups: only stories of that thread, at least two, none twice;
  - a failed call: every story its own thread, by score — the old behaviour.
"""
import math

MAX_PER_THREAD = 4
DROP_CAP = 0.25

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["threads", "dropped"], "properties": {
    "threads": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                           "required": ["title", "section", "stories", "link", "same_event"],
                                           "properties": {"title": {"type": "string"},
                                                          "section": {"type": "string"},
                                                          "stories": {"type": "array", "items": {"type": "integer"}},
                                                          "link": {"type": "string"},
                                                          "same_event": {"type": "array", "items": {
                                                              "type": "array", "items": {"type": "integer"}}}}}},
    "dropped": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                           "required": ["story", "reason"],
                                           "properties": {"story": {"type": "integer"},
                                                          "reason": {"type": "string"}}}}}}

PROMPT = """You are the desk editor of a morning news brief for one well-read reader. Today is {today}. Below
are today's candidate stories, numbered; each shows its outlet(s), headline, key facts and the section it was
filed under. Each story is written up as one paragraph, except that stories you mark as the same event are
written up together as one. Your job is to arrange them.

1. Group stories that are parts of one larger story: the same people or companies, the same policy, dispute or
   investigation, or cause and effect (for example, a chip-smuggling probe, the White House's response to it,
   and a rival's share listing that turns on the same export controls). A group may span outlets and sections.
   At most {max_per} stories in a group. Most stories stand alone; never group stories only because they share
   a country or a broad topic.
2. Inside a group, list under "same_event" the stories that report the very same event: one hearing, ruling,
   warning, statement, deal, attack or release, as told by different outlets or articles. Each set in
   "same_event" becomes ONE paragraph, so the reader never reads the same news twice. Stories that are only
   connected (a cause and its effect, a reaction to it, a related move by someone else, the next step in a
   saga) are not the same event: leave them out of "same_event". Usually it is empty.
{rule3}
4. List groups in order of importance; the order within a section is the order you list them.
5. Drop an item only if it is not news: a product listing or price, a promotion, a how-to, a horoscope. Never
   drop a story for being minor.

For each group give a short title and, in "link", one sentence on what ties its stories together (for the
note writer's eyes; it is not printed; leave it empty for a single story). Every story number goes in exactly
one group or in "dropped".

STORIES:
{stories}"""


def describe(units):
    lines = []
    for i, u in enumerate(units, 1):
        facts = " | ".join(t[:220] for t in u["lead_texts"][:3])
        lines.append(f"{i}. [{u['interest']}] {u['outlets']} — {u['titles'][:200]}\n   {facts}")
    return "\n".join(lines)


RULE3_SECTIONS = ("3. Put each group in the one section where this reader would look for it. "
                  "Sections: {sections}.")
# layout: news (6 Dec 2026): one section, so placement is moot and the order is the whole job.
RULE3_ONE = ('3. Every group goes in the one section, "{sid}" ({label}). The bracket on each story is only its '
             "topic. Order is what matters: lead with the most important news of the day, whatever the topic.")


def fallback(units, single=None):
    """Every story its own thread in its own section (or the one section), best first."""
    order = sorted(range(len(units)), key=lambda i: -units[i]["score"])
    return [{"title": units[i]["titles"][:120], "section": single or units[i]["interest"], "stories": [i],
             "link": "", "same_event": []} for i in order], []


def normalize(out, units, sections, single=None):
    """The model's answer (story numbers from 1) -> (threads, dropped) with
    0-based story indexes, every story accounted for once. single: the one
    section every thread goes in (layout: news)."""
    n = len(units)
    seen, threads, dropped = set(), [], []
    for t in out.get("threads") or []:
        ids = []
        for k in t.get("stories") or []:
            i = int(k) - 1 if str(k).lstrip("-").isdigit() else -1
            if 0 <= i < n and i not in seen and len(ids) < MAX_PER_THREAD:
                ids.append(i)
                seen.add(i)
        if not ids:
            continue
        sec = single or (t.get("section") if t.get("section") in sections else units[ids[0]]["interest"])
        same, used = [], set()
        for g in t.get("same_event") or []:
            grp = []
            for k in g if isinstance(g, list) else []:
                i = int(k) - 1 if str(k).lstrip("-").isdigit() else -1
                if i in ids and i not in used and i not in grp:
                    grp.append(i)
            if len(grp) >= 2:
                same.append(grp)
                used.update(grp)
        threads.append({"title": str(t.get("title") or units[ids[0]]["titles"])[:160], "section": sec,
                        "stories": ids, "link": str(t.get("link") or "").strip() if len(ids) > 1 else "",
                        "same_event": same})
    cap = math.floor(n * DROP_CAP)
    for d in out.get("dropped") or []:
        k = d.get("story")
        i = int(k) - 1 if str(k).lstrip("-").isdigit() else -1
        if 0 <= i < n and i not in seen and len(dropped) < cap:
            dropped.append({"story": i, "reason": str(d.get("reason") or "")[:200]})
            seen.add(i)
    for i in sorted(set(range(n)) - seen, key=lambda j: -units[j]["score"]):
        threads.append({"title": units[i]["titles"][:160], "section": single or units[i]["interest"],
                        "stories": [i], "link": "", "same_event": []})
    return threads, dropped


def plan(units, sections, today, call=None, log=None, single=None):
    """units: [{interest, outlets, titles, lead_texts, score}]; sections:
    {id: label}; single: the one section id (layout: news; must be in
    sections). -> (threads, dropped, record). Never raises."""
    if not units:
        return [], [], {"mode": "empty"}
    rule3 = (RULE3_ONE.format(sid=single, label=sections.get(single, single)) if single else
             RULE3_SECTIONS.format(sections="; ".join(f"{k} ({v})" for k, v in sections.items())))
    prompt = PROMPT.format(today=today, max_per=MAX_PER_THREAD, stories=describe(units), rule3=rule3)
    try:
        if call:
            out = call(prompt, SCHEMA)
        else:
            from skills import llm
            out = llm.claude_json(prompt, SCHEMA, model=llm.OPUS, effort="high", max_tokens=8000)
        threads, dropped = normalize(out, units, sections, single)
        return threads, dropped, {"mode": "editor", "raw": out}
    except Exception as e:
        if log:
            log(f"editor failed, one thread per story: {type(e).__name__}: {str(e)[:200]}")
        threads, dropped = fallback(units, single)
        return threads, dropped, {"mode": "fallback", "error": f"{type(e).__name__}: {str(e)[:200]}"}
