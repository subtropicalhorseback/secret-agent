"""
skills/chile/spanish.py — the Spanish section (spec 7.5)
========================================================
The phase strand sets the grammar; the round sets who produces the Spanish.
Round 2 (the earlier phases): Spanish embedded for reading plus a strand drill.
Round 3 (the later phases): a Spanish-led section ending with 2–3 questions the
admin answers by text (es:). Example sentences cite lesson claims, and C1–C5
apply (numbers and names must match the cited claims across languages).
S1: grammar/translation check by GLITE (a different family), per-item
verdicts; one retry with the corrections, then held_spanish.
S2: every vocabulary term must appear in the lesson's Spanish text or in its
sources' Spanish-language claims.
"""
import json
import os
import re
import unicodedata

from skills.grounded import compose, validate

_P = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts")
_ES = re.compile(r"\b(el|la|los|las|de|del|que|y|en|por|para|con|una?)\b", re.I)


def _fold(s):
    return unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()


def items_schema(k_min=6, k_max=10):
    return {"type": "object", "additionalProperties": False, "required": ["vocab", "items"], "properties": {
        "vocab": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                             "required": ["term", "gloss"],
                                             "properties": {"term": {"type": "string"}, "gloss": {"type": "string"}}}},
        "items": {"type": "array", "items": {"type": "string"}}}}


def _same(a, b):
    """Equal once punctuation, spacing and case are ignored (accents kept)."""
    norm = lambda s: re.sub(r"[\W_]+", "", str(s).lower())  # noqa: E731
    return norm(a) == norm(b) or norm(b).startswith(norm(a)) and len(norm(b)) - len(norm(a)) <= 1


def is_spanish(text):
    return len(_ES.findall(text or "")) >= 3


def _in_pool(term, pool, tokens):
    """A term is present when the exact phrase is, or every word of it appears
    with another ending (cazador-recolector ~ cazadores-recolectores, 29 Nov)."""
    t = _fold(term).strip()
    if not t or t in pool:
        return bool(t)
    for part in re.split(r"[\s\-]+", t):
        if len(part) < 3:
            continue
        stem = part[:max(4, len(part) - 2)]
        if not any(tok.startswith(stem) for tok in tokens):
            return False
    return True


def s2_missing(vocab, spanish_text, source_claims):
    """Vocabulary terms found in neither the Spanish text nor a Spanish-language
    source claim (number and gender endings may differ)."""
    pool = _fold(spanish_text) + " " + " ".join(_fold(c["text"]) for c in source_claims if is_spanish(c["text"]))
    tokens = set(re.split(r"[^a-z]+", pool))
    return [t for t, _ in vocab if not _in_pool(t, pool, tokens)]


def s1_check(spanish_lines, gemini_call=None):
    """[(i, correction)] for the lines GLITE judges wrong ([] = all ok).
    A judge that can't answer counts as a failure (fail closed)."""
    from skills import llm
    from skills.grounded import limits
    body = "\n".join(f"{i}. {t}" for i, t in enumerate(spanish_lines, 1))
    prompt = ("Check each numbered line the way a Spanish teacher marks homework: flag only real errors "
              "(grammar, agreement, verb form, a wrong word, or — where an English gloss follows ' — ' — a "
              "wrong translation). Do not flag style, punctuation, number formatting or word choice that is "
              "correct. Return JSON {\"verdicts\": [{\"i\": n, \"verdict\": \"ok\" or \"error\", "
              "\"correction\": \"the corrected line\"}]}.\n\n" + body)
    try:
        with limits.model_slot():
            out = gemini_call(prompt) if gemini_call else llm.gemini_sync(prompt, model=llm.GHELIUM,
                                                                          json_mode=True, timeout=180)
        res = json.loads(out) if isinstance(out, str) else out
        bad = []
        for v in res.get("verdicts", []):
            if str(v.get("verdict", "")).lower() != "error":
                continue
            i, fix = v.get("i"), str(v.get("correction", ""))
            orig = spanish_lines[i - 1] if isinstance(i, int) and 1 <= i <= len(spanish_lines) else ""
            if orig and _same(orig, fix):
                continue                   # a "correction" that changes only punctuation or spacing
            bad.append((i, fix))
        return bad
    except Exception as e:
        return [(0, f"grammar check unavailable: {e}")]


def apply_corrections(lines, bad):
    """Lines with the judge's corrections swapped in, or None if a correction
    would change a number (C3 territory) or points at no line."""
    out = list(lines)
    for i, fix in bad:
        if not (isinstance(i, int) and 1 <= i <= len(out)) or not fix.strip():
            return None
        if re.findall(r"\d+", out[i - 1].replace(".", "")) != re.findall(r"\d+", fix.replace(".", "")):
            return None
        out[i - 1] = fix.strip()
    return out


def build(conn, run, info, claims, variety, calls=None, run_texts=()):
    """Returns {paragraphs, vocab, items, items_title, held}."""
    from skills import llm
    calls = calls or {}
    round_ = int(info.get("round", 2))
    if round_ >= 3:
        fmt = ("a Spanish-led section of one or two short paragraphs about the lesson's facts, written to "
               "practise the strand")
        max_words, k_items = 160, 3
        items_label = "items: 2 or 3 questions the reader answers in 2–4 Spanish sentences, about these facts"
        items_title = "Preguntas"
    else:
        fmt = "three short example sentences, one per fact, that practise the strand"
        max_words, k_items = 90, 3
        items_label = ("items: 3 short drill prompts practising the strand (for example: put the verb in the "
                       "right form), each answerable from the Spanish text")
        items_title = "Práctica"
    try:
        from skills.chile import tutor
        top = ", ".join(t.replace("_", "/") for t in tutor.top_errors(conn)) or "none yet"
    except Exception:
        top = "none yet"
    prompt = open(os.path.join(_P, "chile_spanish.md")).read().format(
        topic=info["topic"], variety=variety, strand=info["strand"], round=round_, format=fmt,
        max_words=max_words, top_errors=top)
    compose_call = calls.get("compose")
    out = {"items_title": items_title, "held": None}
    note = None
    for attempt in (1, 2):
        blocks = validate.compose_validated(
            conn, run.run_id, f"spanish-{info['n']}", claims, prompt + (f"\n\nFix: {note}" if note else ""),
            info["topic"], max_words,
            lambda rn: compose.compose_section(claims, prompt + (f"\n\nFix: {rn}" if rn else ""), info["topic"],
                                               effort="medium", call=compose_call),
            c4_mode="log_only", run_texts=run_texts, gap=False)
        if len(blocks) < (1 if round_ >= 3 else 2):
            out["held"] = "Spanish section lost its sentences to validation"
            return out
        spanish_text = " ".join(b["text"] for b in blocks)
        items_prompt = open(os.path.join(_P, "chile_spanish_items.md")).read().format(
            topic=info["topic"], strand=info["strand"], variety=variety, k="6 to 10", items_label=items_label,
            spanish=spanish_text)
        try:
            js = calls.get("json") or (lambda p, s: llm.claude_json(p, s, model=llm.HAIKU, effort="low"))
            res = js(items_prompt, items_schema())
        except Exception as e:
            out["held"] = f"vocabulary step failed: {e}"
            return out
        vocab = [(v["term"].strip(), v["gloss"].strip()) for v in res.get("vocab", []) if v.get("term")][:10]
        items = [q.strip() for q in res.get("items", []) if q.strip()][:k_items]
        missing = s2_missing(vocab, spanish_text, claims)
        lines = [b["text"] for b in blocks] + [f"{t} — {g}" for t, g in vocab] + items
        bad = s1_check(lines, calls.get("gemini"))
        validate._log(conn, run.run_id, "S1", "enforce", "fail" if bad else "pass",
                      json.dumps([(i, (lines[i - 1] if isinstance(i, int) and 0 < i <= len(lines) else ""), f)
                                  for i, f in bad])[:500])
        if missing:
            validate._log(conn, run.run_id, "S2", "enforce", "fail", json.dumps(missing)[:500])
        conn.commit()
        if bad and not missing and len(vocab) >= 6:
            # Only the grammar judge objected: take its own corrections (a lesson
            # was once held because each rewrite to fix two small slips brought
            # two new ones). A correction may not change a number.
            fixed = apply_corrections(lines, bad)
            if fixed is not None and not s1_check(fixed, calls.get("gemini")):
                nb = len(blocks)
                blocks = [dict(b, text=t) for b, t in zip(blocks, fixed[:nb])]
                vocab = [tuple(x.split(" — ", 1)) if " — " in x else (x, g)
                         for x, (_, g) in zip(fixed[nb:nb + len(vocab)], vocab)]
                items = fixed[nb + len(vocab):]
                spanish_text = " ".join(b["text"] for b in blocks)
                missing = s2_missing(vocab, spanish_text, claims)
                if not missing:
                    validate._log(conn, run.run_id, "S1", "enforce", "pass", "after the judge's own corrections")
                    conn.commit()
                    bad = []
        problems = ([f"S2: vocabulary not in the Spanish text: {missing}"] if missing else []) + \
                   [f"S1 line {i}: {fix}" for i, fix in bad]
        if not problems and len(vocab) >= 6:
            out.update(paragraphs=[" ".join(b["text"] for b in blocks)], vocab=vocab, items=items,
                       claim_ids=sorted({c for b in blocks for c in b["claim_ids"]}), blocks=blocks)
            return out
        if len(vocab) < 6:
            problems.append(f"only {len(vocab)} vocabulary terms (need 6)")
        note = "; ".join(problems)[:1500]
    out["held"] = f"Spanish check failed twice: {note[:200]}"
    return out
