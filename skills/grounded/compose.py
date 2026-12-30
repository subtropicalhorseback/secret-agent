"""
skills/grounded/compose.py — one section from verified claims (spec 5.5)
=======================================================================
One call per section. The input is a custom-content document with one block
per claim; citations come back as content_block_location block ranges, which
code maps to claim ids. The product supplies the prompt file, the model
(default OPUS at effort medium), the word budget and the section order. No
tools. validate.py checks every block before anything is kept.
"""
import re

from skills.grounded import limits


def build_messages(claims, prompt, title, retry_note=None, outline=None):
    blocks = [{"type": "text", "text": c["text"]} for c in claims]
    text = prompt + (f"\n\nThe blocks by story (block numbers start at 0):\n{outline}" if outline else "") \
        + (f"\n\nYour previous draft broke these rules; fix every one:\n{retry_note}" if retry_note else "")
    return [{"role": "user", "content": [
        {"type": "document", "source": {"type": "content", "content": blocks},
         "title": title[:200], "citations": {"enabled": True}},
        {"type": "text", "text": text}]}]


def strip_label(text, alone_ok=True):
    """Remove a markdown heading or a bold LABEL in front of a sentence
    ("**United States** The…"), but never bold words that belong to the
    sentence. 29 Nov 2026: Opus 5.5 bolds a story's subject ("**Donald Trump,**
    in his second stint…"), and the old rule deleted it, so the brief printed
    paragraphs that opened mid-sentence. A label has no trailing comma, is at
    most six words and is followed by a colon, a capitalised word, or nothing
    (`alone_ok`: only when the piece ends a paragraph — a heading line)."""
    text = re.sub(r"^#+\s*", "", text)
    while True:
        m = re.match(r"\*\*([^*]{1,80})\*\*\s*(:?)\s*", text)
        if not m:
            break
        inner, rest = m.group(1).strip(), text[m.end():]
        if m.group(2) == ":" or inner.endswith(":"):
            label = True
        elif re.search(r"[,;]$", inner) or len(inner.split()) > 6 or \
                (re.search(r"[.!?]$", inner) and len(inner.split()) > 3):
            label = False
        else:
            label = (alone_ok and not rest.strip()) or bool(re.match(r"[A-Z0-9\"“‘'(¿¡]", rest))
        if not label:
            break
        text = rest
    return text.replace("**", "").strip()


def _split_punct(prev, punct):
    """A punctuation-only piece between two cited fragments, split between the
    sentence before it and the one after. A straight quote is closing when the
    text before it has an open quotation (odd count), opening otherwise; an
    opening quote belongs to the NEXT fragment (29 Nov 2026: '"my friend"."
    Huge congratulations…'). A stop is not doubled; a closing quote always
    lands, even after a stop ('…we will win.' + '"'). -> (tail, lead)."""
    tail, lead = "", ""
    for ch in punct:
        if ch in "\u201c\u2018" or (ch == '"' and (prev + tail).count('"') % 2 == 0):
            lead += ch
        elif ch in ".!?\u2026:;," and re.search(r"[.!?\u2026:;,]['\")\]\u201d\u2019]*$", prev + tail):
            continue
        elif not lead:
            tail += ch
    return tail, lead


def _join(a, b):
    """Join two fragments of one sentence with the right spacing around
    straight quotes: 'warned that' + '"news…' -> 'warned that "news…';
    'adding that "' + 'Together…' -> 'adding that "Together…'."""
    if b.startswith('"'):
        return a + (" " if a.count('"') % 2 == 0 else "") + b
    if a.endswith(("\u201c", "\u2018")) or (a.endswith('"') and a.count('"') % 2 == 1):
        return a + b
    return a + ("" if re.match(r"[.,;:!?\u2026)\]'\u201d\u2019]", b) else " ") + b


def parse(resp, claims):
    """[{text, claim_ids, citations: [(doc_index, start, end)]}] — one per text
    block that has words in it (uncited ones included, for C1 to judge)."""
    out, lead, para_i = [], "", 0
    pending_break = True                       # the first block starts a paragraph
    for b in getattr(resp, "content", []) or []:
        if getattr(b, "type", None) != "text":
            continue
        cits, ids = [], []
        for c in getattr(b, "citations", None) or []:
            if getattr(c, "type", "") != "content_block_location":
                cits.append((None, None, None)); continue
            di, a, e = int(c.document_index), int(c.start_block_index), int(c.end_block_index)
            cits.append((di, a, e))
            if di == 0 and 0 <= a < e <= len(claims):
                ids.extend(claims[i]["claim_id"] for i in range(a, e))
        # A paragraph break can sit INSIDE one API text block (".\n\nXinde…" —
        # the end of one story, then the next): what follows the break starts
        # a paragraph. 29 Nov 2026: carried to the next block instead, it fused
        # two unrelated stories into one paragraph.
        pieces = re.split(r"\n[ \t]*\n", b.text or "")
        for k, raw in enumerate(pieces):
            last = k == len(pieces) - 1
            starts = (pending_break or raw.lstrip(" ").startswith("\n")) if k == 0 else True
            pending_break = raw.rstrip(" ").endswith("\n") if last else False
            text = " ".join(raw.split())
            # Layout is code's job: headings and bold labels go (see strip_label).
            text = strip_label(text, alone_ok=not last or pending_break)
            # A remark about the task rather than the news ("*Note: the outline grouped…",
            # 29 Nov 2026, Opus 5.5) is never part of a document.
            if not text or re.match(r"^[\s*_(\-—]*(?:note|nota)\b\s*[:.\-—]", text, re.I) \
                    or re.match(r"^-{3,}", text):
                pending_break = pending_break or starts
                continue
            if not re.search(r"\w", text):
                # A bare "." the API splits off between two citations ends the
                # sentence before it — keep it, or two sentences run together.
                punct = re.sub(r"[^.!?\u2026:;,'\")\]\u201c\u201d\u2018\u2019]", "", text)
                para = " ".join(x["text"] for x in out[para_i:])      # quote parity runs over the paragraph
                tail, opener = _split_punct(para, punct)
                if tail and out:
                    out[-1]["text"] += tail
                lead += opener
                pending_break = pending_break or starts
                continue
            if starts:
                para_i = len(out)
            out.append({"text": lead + text, "claim_ids": sorted(set(ids)), "citations": list(cits),
                        "para_start": starts})
            lead = ""
    # Adjacent fragments of one sentence (the API splits a sentence where its
    # citations change) are joined when the earlier one doesn't end a sentence
    # — never across a paragraph break.
    merged = []
    for blk in out:
        if merged and not blk["para_start"] and not re.search(r"[.!?…:]['\")\]]*$", merged[-1]["text"]):
            m = merged[-1]
            m["text"] = _join(m["text"], blk["text"]).strip()
            m["claim_ids"] = sorted(set(m["claim_ids"]) | set(blk["claim_ids"]))
            m["citations"] += blk["citations"]
        else:
            merged.append(blk)
    # A citation hung on a placeholder word ("…Barboza (source).", 29 Nov 2026,
    # Opus 5.5 writing one story at a time): the word goes, the citation stays.
    for m in merged:
        m["text"] = re.sub(r"\s*\(\s*(?:sources?|citations?|refs?)\s*\)", "", m["text"], flags=re.I).strip()
    return [m for m in merged if re.search(r"\w", m["text"])]


def raw_blocks(resp):
    """The model's text blocks and citation ranges as plain data, for keeping
    and replaying (29 Nov 2026: parse bugs could only be re-checked by paying
    for a fresh build that wrote different paragraphs)."""
    out = []
    for b in getattr(resp, "content", []) or []:
        if getattr(b, "type", None) != "text":
            continue
        out.append({"text": b.text or "", "citations": [
            {"type": getattr(c, "type", ""), "document_index": getattr(c, "document_index", None),
             "start_block_index": getattr(c, "start_block_index", None),
             "end_block_index": getattr(c, "end_block_index", None)} for c in getattr(b, "citations", None) or []]})
    return out


def from_raw(blocks):
    """raw_blocks() output back into the shape parse() reads."""
    from types import SimpleNamespace as N
    return N(content=[N(type="text", text=b["text"], citations=[N(**c) for c in b["citations"]]) for b in blocks])


def compose_section(claims, prompt, title, model=None, effort="medium", retry_note=None, call=None,
                    max_tokens=8000, outline=None, raw_sink=None):
    from skills import llm
    model = model or llm.OPUS
    msgs = build_messages(claims, prompt, title, retry_note, outline)
    with limits.model_slot():
        resp = call(msgs, model) if call else llm.claude_raw_sync(msgs, model=model, effort=effort,
                                                                    max_tokens=max_tokens)
    if raw_sink:
        raw_sink(raw_blocks(resp))
    return parse(resp, claims)
