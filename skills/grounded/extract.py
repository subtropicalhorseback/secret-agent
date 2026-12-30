"""
skills/grounded/extract.py — Extract A (spec 5.4)
=================================================
One HAIKU call per document, the document passed as a plain-text source with
citations enabled plus context (agency, published). Each text block that has a
citation and at least 4 word characters becomes a candidate claim, taking its
span and character range from the first char_location citation. Uncited blocks
are dropped. Capped at max_claims_per_doc. No tools; the reply is validated
by code (V1–V3) before anything else sees it.
"""
import os
import re

from skills.grounded import limits, store

PROMPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts", "extract_system.md")
MAX_DOC_CHARS = 24000
_WORD4 = re.compile(r"\w")


def _call(doc, text, model, call=None):
    from skills import llm
    system = open(PROMPT).read()
    msgs = [{"role": "user", "content": [
        {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": text},
         "title": (doc["title"] or "source")[:200],
         "context": f"agency={doc['agency']}; published={doc['published_at'] or 'unknown'}",
         "citations": {"enabled": True}},
        {"type": "text", "text": "Extract the factual claims, one sentence per line, each cited."}]}]
    with limits.model_slot():
        if call:
            return call(msgs, system, model)
        return llm.claude_raw_sync(msgs, system=system, model=model, effort="low", max_tokens=6000)


_ENDS = re.compile(r"[.!?…:]['\")\]\u201d\u2019]*$")
_SENT_START = re.compile(r"(?:[.!?…]['\")\]\u201d\u2019]*\s+|\n)")
WIDEN_MAX = 400          # never reach further than this for a sentence boundary


def _ws(t):
    return " ".join(str(t or "").split())


def _lines(resp):
    """The reply's claims as written: text blocks joined until a sentence
    ends or a line breaks. The citations API splits a sentence wherever its
    citation changes, so one block per claim lost lead-ins (3 Dec 2026:
    "having a devastating impact on them" — "Marco Rubio said the blockade
    was" sat in an uncited block before it). [{text, cits, parts}]"""
    lines, cur = [], None
    for b in getattr(resp, "content", []) or []:
        if getattr(b, "type", None) != "text":
            continue
        cits = [c for c in (getattr(b, "citations", None) or []) if getattr(c, "type", "") == "char_location"]
        for k, part in enumerate((b.text or "").split("\n")):
            if k > 0 and cur is not None:
                lines.append(cur)
                cur = None
            if not part.strip():
                if cur is not None:
                    cur["text"] += part
                continue
            if cur is not None and _ENDS.search(cur["text"].rstrip()):
                lines.append(cur)
                cur = None
            if cur is None:
                cur = {"text": "", "cits": [], "parts": 0}
            cur["text"] += part
            cur["cits"] += cits
            cur["parts"] += 1
    if cur is not None:
        lines.append(cur)
    return lines


def _widen(doc_text, a, b):
    """[a, b) grown to whole sentences of doc_text (at most WIDEN_MAX each way)."""
    lo = max(0, a - WIDEN_MAX)
    starts = [m.end() for m in _SENT_START.finditer(doc_text, lo, a)]
    a2 = starts[-1] if starts else (0 if lo == 0 else a)
    m = re.compile(r"[.!?…]['\")\]\u201d\u2019]*(?=\s|$)|\n").search(doc_text, b, min(len(doc_text), b + WIDEN_MAX))
    b2 = (m.end() if m.group(0) != "\n" else m.start()) if m else b
    return a2, max(b2, b)


def candidates_from(resp, max_claims, doc_text=None):
    """[(text, cited_text, start, end)] from a citations response.

    A claim is a whole written sentence, even when the API split it into
    several blocks (see _lines). With doc_text, a claim whose citations don't
    cover it all (an uncited lead-in, several pieces, or a span that starts
    mid-sentence) cites the whole source sentence(s) instead, so the support
    check sees the speaker. A claim that still opens mid-sentence is dropped."""
    from skills.grounded import validate
    out = []
    for ln in _lines(resp):
        text = re.sub(r"^[\s\-•*\d.)]+", "", ln["text"]).strip()
        cits = ln["cits"]
        if not cits or len(_WORD4.findall(text)) < 4:
            continue
        if validate.opens_mid_sentence(text):
            continue
        c = cits[0]
        a, b, cited = int(c.start_char_index), int(c.end_char_index), c.cited_text
        # Only rebuild from the document when every citation matches it where
        # it says; otherwise keep the API's span so V1 (span_mismatch) rejects it.
        if doc_text and all(_ws(doc_text[int(x.start_char_index):int(x.end_char_index)]) == _ws(x.cited_text)
                            for x in cits):
            a, b = min(int(x.start_char_index) for x in cits), max(int(x.end_char_index) for x in cits)
            span = doc_text[a:b]
            if ln["parts"] > 1 or len(cits) > 1 or validate.opens_mid_sentence(span):
                a, b = _widen(doc_text, a, b)
            cited = doc_text[a:b]
        out.append((text, cited, a, b))
        if len(out) >= max_claims:
            break
    return out


def extract(run, conn, doc_ids, model=None, max_claims_per_doc=12, stage=None, call=None):
    """Candidate claims for each document. Returns new claim ids. Model calls
    run in parallel (bounded by limits); database writes stay on this thread."""
    from skills import llm
    model = model or llm.HAIKU
    docs = [conn.execute("SELECT * FROM documents WHERE doc_id=?", (d,)).fetchone() for d in doc_ids]
    docs = [d for d in docs if d and d["text_path"]]

    def work(doc):
        if stage is not None and stage.expired():
            return doc, None, "budget"
        text = store.read_text(doc["text_path"])[:MAX_DOC_CHARS]
        try:
            return doc, candidates_from(_call(doc, text, model, call), max_claims_per_doc, text), None
        except Exception as e:
            return doc, None, f"{type(e).__name__}: {e}"[:200]

    new = []
    for doc, cands, err in limits.pool_map(work, docs):
        if cands is None:
            if stage is not None:
                stage.count("extract_skipped" if err == "budget" else "extract_errors")
            continue
        for text, cited, a, b in cands:
            cur = conn.execute("INSERT INTO claims (doc_id, run_id, text, cited_text, char_start, char_end, "
                               "status, created_at) VALUES (?,?,?,?,?,?, 'candidate', ?)",
                               (doc["doc_id"], run.run_id, text, cited, a, b, store.now()))
            new.append(cur.lastrowid)
        conn.execute("UPDATE documents SET status='extracted' WHERE doc_id=?", (doc["doc_id"],))
        if stage is not None:
            stage.count("claims", len(cands))
    conn.commit()
    return new
