"""
skills/grounded/verify.py — V1–V3, Tag B, V4–V6, embeddings (spec 5.4)
======================================================================
LOCKED order: Extract A → V1–V3 (code) → Tag B (HAIKU, structured output,
survivors only) → V4–V6. V6 uses a different model family (GLITE).
"""
import json
import os
import re

from skills.grounded import entities, limits, store

TAG_PROMPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts", "tag_claims.md")
_NUM = re.compile(r"[-−]?\$?\d[\d,]*(?:\.\d+)?%?")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _ws(s):
    return " ".join(str(s or "").split())


def numbers_in(text):
    """Normalised number tokens: no sign, $, commas or %."""
    out = set()
    for m in _NUM.findall(text or ""):
        n = m.replace("−", "-").lstrip("-").replace("$", "").replace(",", "").rstrip("%")
        if n and n[0].isdigit():
            out.add(n.rstrip(".") or n)
    return out


def _reject(conn, claim_id, reason):
    conn.execute("UPDATE claims SET status='rejected', reject_reason=? WHERE claim_id=?", (reason, claim_id))


def v1_v3(conn, claim_ids):
    """Code checks on candidates. Returns the survivors."""
    keep = []
    texts = {}
    for cid in claim_ids:
        c = conn.execute("SELECT c.*, d.text_path FROM claims c JOIN documents d ON d.doc_id=c.doc_id "
                         "WHERE claim_id=?", (cid,)).fetchone()
        if c is None:
            continue
        if c["text_path"] not in texts:
            texts[c["text_path"]] = store.read_text(c["text_path"])
        src = texts[c["text_path"]]
        if _ws(src[c["char_start"]:c["char_end"]]) != _ws(c["cited_text"]):
            _reject(conn, cid, "span_mismatch"); continue
        if not numbers_in(c["text"]) <= numbers_in(c["cited_text"]):
            _reject(conn, cid, "number_not_in_source"); continue
        if not 6 <= len(c["text"].split()) <= 60:
            _reject(conn, cid, "length"); continue
        keep.append(cid)
    conn.commit()
    return keep


def tag_schema(vocab):
    return {"type": "object", "additionalProperties": False, "required": ["items"], "properties": {
        "items": {"type": "array", "items": {"type": "object", "additionalProperties": False,
            "required": ["i", "entities", "tags", "event_date", "numbers"], "properties": {
                "i": {"type": "integer"},
                "entities": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                    "required": ["name", "kind"], "properties": {
                        "name": {"type": "string"}, "kind": {"type": "string", "enum": list(entities.KINDS)}}}},
                "tags": {"type": "array", "items": {"type": "string", "enum": sorted(set(vocab) | {"none"})}},
                "event_date": {"type": "string"},
                "numbers": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                    "required": ["value", "unit"], "properties": {"value": {"type": "string"},
                                                                  "unit": {"type": "string"}}}}}}}}}


def _tag_batch(claims, vocab, json_call=None, vocab_help=None):
    from skills import llm
    lines = "\n".join(f"{i}. {c['text']}" for i, c in enumerate(claims, 1))
    meanings = ("\nWhat each tag means (tag a claim only when it is really about that):\n"
                + "\n".join(f"- {k}: {v}" for k, v in sorted(vocab_help.items())) if vocab_help else "")
    prompt = (open(TAG_PROMPT).read() + f"\n\nAllowed tags: {', '.join(sorted(vocab))}, none{meanings}"
              f"\n\nClaims:\n{lines}")
    with limits.model_slot():
        if json_call:
            return json_call(prompt, tag_schema(vocab))
        return llm.claude_json(prompt, tag_schema(vocab), model=llm.HAIKU, effort="low", max_tokens=8000)


def tag_b(conn, claim_ids, vocab, batch=15, stage=None, json_call=None, vocab_help=None):
    """Tag B on V1–V3 survivors, then V4 (tags in vocabulary) and V5 (entity
    resolution). Returns {claim_id: tags} for claims that were tagged."""
    claims = [conn.execute("SELECT claim_id, text FROM claims WHERE claim_id=?", (c,)).fetchone()
              for c in claim_ids]
    claims = [c for c in claims if c]
    batches = [claims[i:i + batch] for i in range(0, len(claims), batch)]
    vocab_l = {v.lower(): v for v in vocab}

    def work(b):
        if stage is not None and stage.expired():
            return b, None
        try:
            return b, _tag_batch(b, vocab, json_call, vocab_help)
        except Exception as e:
            return b, e
    tagged = {}
    for b, res in limits.pool_map(work, batches):
        if not isinstance(res, dict):
            if stage is not None:
                stage.count("tag_failed" if res is not None else "tag_skipped", len(b))
            continue
        by_i = {it.get("i"): it for it in res.get("items", []) if isinstance(it, dict)}
        for i, c in enumerate(b, 1):
            it = by_i.get(i)
            if not it:
                continue
            tags = sorted({vocab_l[t.lower()] for t in it.get("tags", []) if t.lower() in vocab_l})  # V4
            ed = it.get("event_date") if _DATE.match(str(it.get("event_date") or "")) else None
            conn.execute("UPDATE claims SET event_date=?, numbers_json=? WHERE claim_id=?",
                         (ed, json.dumps(it.get("numbers") or []), c["claim_id"]))
            for t in tags:
                conn.execute("INSERT OR IGNORE INTO claim_tags VALUES (?,?)", (c["claim_id"], t))
            for e in it.get("entities") or []:                                             # V5
                eid = entities.resolve(conn, e.get("name"), e.get("kind"))
                if eid:
                    conn.execute("INSERT OR IGNORE INTO claim_entities VALUES (?,?)", (c["claim_id"], eid))
            tagged[c["claim_id"]] = tags
    conn.commit()
    return tagged


def v6_entailment(conn, claim_ids, enabled=True, gemini_call=None, stage=None):
    """GLITE (a different model family) judges each claim against its cited
    span: not_supported is rejected; partial is kept (score factor 0.7).
    A judge that can't answer leaves the claim 'unchecked' (V1–V2 already
    tied it to a verbatim span and its numbers)."""
    from skills import llm
    rows = [conn.execute("SELECT claim_id, text, cited_text FROM claims WHERE claim_id=?", (c,)).fetchone()
            for c in claim_ids]
    rows = [r for r in rows if r]
    if not enabled:
        for r in rows:
            conn.execute("UPDATE claims SET entailment='unchecked' WHERE claim_id=?", (r["claim_id"],))
        conn.commit()
        return rows
    batches = [rows[i:i + 20] for i in range(0, len(rows), 20)]

    def work(b):
        if stage is not None and stage.expired():
            return b, None
        items = "\n".join(f'{i}. CLAIM: {r["text"]}\n   SPAN: {r["cited_text"]}' for i, r in enumerate(b, 1))
        prompt = ("For each numbered pair, does the SPAN support the CLAIM? Answer supported, partial "
                  "(part of the claim is supported), or not_supported. Judge only from the SPAN. Return JSON "
                  '{"verdicts": [{"i": <number>, "verdict": "<answer>"}]}.\n\n' + items)
        try:
            with limits.model_slot():
                out = gemini_call(prompt) if gemini_call else llm.gemini_sync(prompt, model=llm.GHELIUM,
                                                                               json_mode=True, timeout=180)
            return b, json.loads(out) if isinstance(out, str) else out
        except Exception:
            return b, None
    for b, res in limits.pool_map(work, batches):
        verdicts = {v.get("i"): str(v.get("verdict", "")).lower()
                    for v in (res or {}).get("verdicts", []) if isinstance(v, dict)}
        for i, r in enumerate(b, 1):
            v = verdicts.get(i, "unchecked")
            if v == "not_supported":
                _reject(conn, r["claim_id"], "not_entailed")
            conn.execute("UPDATE claims SET entailment=? WHERE claim_id=?",
                         (v if v in ("supported", "partial", "not_supported") else "unchecked", r["claim_id"]))
    conn.commit()
    return rows


def embed(conn, claim_ids, embed_call=None):
    """nomic-embed-text through Ollama (sequential), stored as float16."""
    import numpy as np
    n = 0
    for cid in claim_ids:
        r = conn.execute("SELECT text FROM claims WHERE claim_id=?", (cid,)).fetchone()
        if not r:
            continue
        try:
            vec = embed_call(r["text"]) if embed_call else _ollama_embed(r["text"])
        except Exception:
            continue
        if vec:
            conn.execute("INSERT OR REPLACE INTO claim_embeddings VALUES (?,?,?)",
                         (cid, np.asarray(vec, dtype=np.float16).tobytes(), store.now()))
            n += 1
    conn.commit()
    return n


def _ollama_embed(text):
    import requests
    url = os.getenv("OLLAMA_API_URL", "http://localhost:11434")
    r = requests.post(f"{url}/api/embeddings", json={"model": "nomic-embed-text", "prompt": text[:2000]},
                      timeout=60)
    return r.json().get("embedding") or None


def vector(conn, claim_id):
    import numpy as np
    r = conn.execute("SELECT vec FROM claim_embeddings WHERE claim_id=?", (claim_id,)).fetchone()
    if not r:
        return None
    v = np.frombuffer(r["vec"], dtype=np.float16).astype("float32")
    n = float(np.linalg.norm(v))
    return v / n if n else v


def verify(run, conn, candidate_ids, vocab, v6=True, stage_budget=None, calls=None, vocab_help=None):
    """The whole LOCKED sequence. Returns verified claim ids."""
    calls = calls or {}
    with run.stage("verify_code") as st:
        survivors = v1_v3(conn, candidate_ids)
        st.count("survivors", len(survivors))
    with run.stage("tag", stage_budget) as st:
        tagged = tag_b(conn, survivors, vocab, stage=st, json_call=calls.get("json"), vocab_help=vocab_help)
        st.count("tagged", len(tagged))
    with run.stage("entail", stage_budget) as st:
        v6_entailment(conn, list(tagged), enabled=v6, gemini_call=calls.get("gemini"), stage=st)
    verified = []
    for cid in tagged:
        r = conn.execute("SELECT status FROM claims WHERE claim_id=?", (cid,)).fetchone()
        if r and r["status"] == "candidate":
            conn.execute("UPDATE claims SET status='verified' WHERE claim_id=?", (cid,))
            verified.append(cid)
    conn.commit()
    entities.promote(conn)
    with run.stage("embed") as st:
        st.count("embedded", embed(conn, verified, calls.get("embed")))
    return verified
