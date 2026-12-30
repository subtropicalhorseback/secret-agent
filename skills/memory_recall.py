"""
skills/memory_recall.py — finding the facts that matter for a message
=====================================================================
29 Nov 2026 (memory v2, step 3). Retrieval was keyword-only (FTS, top 8): it
missed facts worded differently from the question ("do I still have a boat?"
never reached "no longer owns a boat") and happily returned stale ones beside
their corrections. This adds meaning: every active fact gets a local embedding
(nomic-embed-text on the Pi, free), and a question is answered from both
lists fused (reciprocal rank fusion). If the embedding server is slow or down,
it falls back to keywords within ~3 s and never blocks the caller's loop
(callers run it in a thread).

    backfill()            embed every active fact that has no vector yet
    embed_fact(id, text)  one fact, at write time
    hybrid(q, user)       fused FTS + cosine -> fact texts
    context_for(q, ...)   what the prompt would get (used by tests/memory_eval.py)

Mode is chosen by MEMORY_RETRIEVAL (config/routing_constants.py or env):
"fts" (default, today's behaviour) | "hybrid".
"""
import os
import re
import sqlite3
import sys
import threading
import time
from datetime import datetime

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

EMBED_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
MODEL = "nomic-embed-text"
QUERY_TIMEOUT = 3.0
_lock = threading.Lock()
_cache = {}            # user -> (signature, ids, matrix)


_mode_cache = {"t": 0.0, "v": "fts"}


def mode():
    if time.time() - _mode_cache["t"] < 60:
        return _mode_cache["v"]
    _mode_cache["v"], _mode_cache["t"] = _read_mode(), time.time()
    return _mode_cache["v"]


def embed_later(fid, text):
    """Embed a newly written fact off the caller's thread (write path)."""
    threading.Thread(target=embed_fact, args=(fid, text), daemon=True).start()


def _read_mode():
    v = os.getenv("CHIP_MEMORY_RETRIEVAL")
    if not v:
        try:
            import importlib.util
            p = os.path.join(_ROOT, "config", "routing_constants.py")
            spec = importlib.util.spec_from_file_location("_rc_mem", p)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            v = getattr(m, "MEMORY_RETRIEVAL", "fts")
        except Exception:
            v = "fts"
    return (v or "fts").strip().lower()


def _db():
    from skills import tool_calling
    c = sqlite3.connect(tool_calling.CONTEXT_DB, timeout=10)
    c.execute("CREATE TABLE IF NOT EXISTS fact_embeddings (fact_id INTEGER PRIMARY KEY, vec BLOB NOT NULL, "
              "model TEXT, created_at TEXT)")
    return c


def _embed(texts, kind="document", timeout=60):
    import requests
    prefix = "search_query: " if kind == "query" else "search_document: "
    r = requests.post(f"{EMBED_URL}/api/embed", json={"model": MODEL,
                                                       "input": [prefix + str(t)[:2000] for t in texts]},
                      timeout=timeout)
    r.raise_for_status()
    v = np.asarray(r.json()["embeddings"], dtype="float32")
    v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-9
    return v


def _store(conn, fid, vec):
    conn.execute("INSERT OR REPLACE INTO fact_embeddings (fact_id, vec, model, created_at) VALUES (?,?,?,?)",
                 (fid, vec.astype("float16").tobytes(), MODEL, datetime.now().isoformat(timespec="seconds")))


def embed_fact(fid, text, timeout=10):
    """Best effort at write time; backfill catches anything missed."""
    try:
        v = _embed([text], "document", timeout)[0]
        conn = _db()
        _store(conn, fid, v)
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False


def _digits(t):
    return sorted(re.findall(r"\d+", str(t).replace(",", "")))


def on_write(new, user, threshold=0.92, timeout=3.0):
    """Embed just-saved facts [(id, text)] and flag near-duplicates already on
    record (never when a number differs — Chip's own rule). Returns notes for
    the model; on any failure the hourly backfill embeds them later."""
    if not new:
        return []
    try:
        vecs = _embed([t for _, t in new], "document", timeout)
    except Exception:
        return []
    conn = _db()
    notes = []
    try:
        for (fid, text), v in zip(new, vecs):
            _store(conn, fid, v)
        conn.commit()
        ids, M = _matrix(conn, user)
        if not len(ids):
            return []
        mine = {fid for fid, _ in new}
        for (fid, text), v in zip(new, vecs):
            sims = M @ v
            for j in np.argsort(-sims)[:5]:
                oid = int(ids[j])
                if oid in mine or sims[j] < threshold:
                    continue
                row = conn.execute("SELECT content FROM facts WHERE id=?", (oid,)).fetchone()
                if row and _digits(row[0]) == _digits(text):
                    notes.append(f"Possible duplicate: #{fid} looks like #{oid} already on record (\"{row[0][:120]}\"). "
                                 f"If the new one replaces it, retire #{oid} with update_memory.")
                    break
    finally:
        conn.close()
    return notes


# ─── is a new fact already on record? (21 Dec 2026, memory M3) ───────────────
# Calibrated read-only on the live store: known duplicates sit at cos 0.77-0.87,
# while distinct facts reach 0.997 (two near-identical entries that differ only
# in one name or date).
# No cosine is safe to refuse on, so code picks candidates and a cheap Gemini
# yes/no decides; any failure saves the fact (today's behaviour).

CANDIDATE_MIN = 0.75
CANDIDATES_K = 3

CHECK_SCHEMA = {
    "type": "object",
    "properties": {"verdicts": {"type": "array", "items": {
        "type": "object",
        "properties": {"n": {"type": "integer"},
                       "verdict": {"type": "string", "enum": ["new", "same", "updates"]},
                       "id": {"type": "integer"}},
        "required": ["n", "verdict", "id"]}}},
    "required": ["verdicts"],
}


def candidates(texts, user, k=CANDIDATES_K, floor=CANDIDATE_MIN, timeout=5.0):
    """For each text, the person's active facts most like it: [[(id, cos, content)]]."""
    vecs = _embed(list(texts), "document", timeout)
    conn = _db()
    try:
        ids, M = _matrix(conn, user)
        out = []
        for v in vecs:
            if not len(ids):
                out.append([])
                continue
            sims = M @ v
            top = [j for j in np.argsort(-sims)[:k] if sims[j] >= floor]
            rows = []
            for j in top:
                r = conn.execute("SELECT content FROM facts WHERE id=?", (int(ids[j]),)).fetchone()
                if r:
                    rows.append((int(ids[j]), float(sims[j]), r[0]))
            out.append(rows)
        return out
    finally:
        conn.close()


def _judge_prompt(texts, cands):
    parts = []
    for n, (t, cs) in enumerate(zip(texts, cands), 1):
        rec = "\n".join(f"   #{fid}: {c}" for fid, _, c in cs)
        parts.append(f"NEW {n}: {t}\n   ON RECORD:\n{rec}")
    return ("A personal memory is about to save the NEW facts below. Each comes with the facts "
            "already on record that look most like it. For each NEW fact answer:\n"
            "- same: one ON RECORD fact already says this (other words, or less detail is fine); "
            "nothing worth keeping would be lost by not saving it. id = that fact.\n"
            "- updates: same subject, but the situation changed or a detail was corrected, so the "
            "NEW fact should replace that one. id = the fact it replaces.\n"
            "- new: anything else. A different person, animal, item, company, place, date or "
            "amount is a different fact, however alike the wording. id = 0.\n\n"
            + "\n\n".join(parts))


def judge(texts, cands, model=None):
    """{n: (verdict, id)} for the texts that have candidates. Raises on failure."""
    from skills import llm
    ask = [(n, t, cs) for n, (t, cs) in enumerate(zip(texts, cands), 1) if cs]
    if not ask:
        return {}
    texts2 = [t for _, t, _ in ask]
    cands2 = [cs for _, _, cs in ask]
    prompt = _judge_prompt(texts2, cands2)
    data = (model or (lambda p: llm.gemini_json(p, CHECK_SCHEMA, model=llm.GHELIUM,
                                                 thinking=llm.G_YESNO, timeout=60)))(prompt)
    out = {}
    for v in (data or {}).get("verdicts") or []:
        try:
            k = int(v.get("n")) - 1
            n, _, cs = ask[k]
        except (TypeError, ValueError, IndexError):
            continue
        verdict = str(v.get("verdict") or "new").lower()
        fid = int(v.get("id") or 0)
        if verdict in ("same", "updates") and fid not in {c[0] for c in cs}:
            verdict, fid = "new", 0         # code: only an id that was shown
        out[n] = (verdict if verdict in ("same", "updates") else "new", fid)
    return out


def check_new(texts, user, timeout=5.0, model=None):
    """[(text, verdict, id, old_text)] with verdict new | same | updates, or
    'unchecked' for every text when the check itself failed (callers save those,
    as before the check existed)."""
    texts = [str(t).strip() for t in texts]
    try:
        cands = candidates(texts, user, timeout=timeout)
        verdicts = judge(texts, cands, model=model)
    except Exception as e:
        print(f"⚠️ fact check failed ({type(e).__name__}: {e}) - saving as new")
        return [(t, "unchecked", 0, "") for t in texts]
    out = []
    for n, (t, cs) in enumerate(zip(texts, cands), 1):
        verdict, fid = verdicts.get(n, ("new", 0))
        old = next((c for i, _, c in cs if i == fid), "")
        out.append((t, verdict, fid, old))
    return out


def backfill(batch=64, limit=None, user=None, timeout=120):
    """Embed active facts with no vector yet. Returns how many were embedded."""
    conn = _db()
    sql = ("SELECT f.id, f.content FROM facts f LEFT JOIN fact_embeddings e ON e.fact_id=f.id "
           "WHERE e.fact_id IS NULL AND f.confirmed=1 AND coalesce(f.status,'active')='active'")
    params = []
    if user:
        sql += " AND f.user=?"
        params.append(user)
    rows = conn.execute(sql + " ORDER BY f.id", params).fetchall()
    if limit:
        rows = rows[:limit]
    done = 0
    for i in range(0, len(rows), batch):
        part = rows[i:i + batch]
        vecs = _embed([t for _, t in part], "document", timeout)
        for (fid, _), v in zip(part, vecs):
            _store(conn, fid, v)
        conn.commit()
        done += len(part)
    conn.close()
    return done


def _matrix(conn, user):
    now = datetime.now().isoformat(timespec="seconds")
    sig = conn.execute(
        "SELECT COUNT(*), coalesce(MAX(e.fact_id),0), coalesce(MAX(f.updated_at),'') FROM fact_embeddings e "
        "JOIN facts f ON f.id=e.fact_id WHERE f.user=? AND f.confirmed=1 AND coalesce(f.status,'active')='active'",
        (user,)).fetchone()
    with _lock:
        hit = _cache.get(user)
        if hit and hit[0] == sig:
            return hit[1], hit[2]
    rows = conn.execute(
        "SELECT e.fact_id, e.vec FROM fact_embeddings e JOIN facts f ON f.id=e.fact_id WHERE f.user=? AND "
        "f.confirmed=1 AND coalesce(f.status,'active')='active' AND "
        "(f.valid_until IS NULL OR f.valid_until='' OR f.valid_until > ?)", (user, now)).fetchall()
    ids = np.array([r[0] for r in rows], dtype="int64")
    M = (np.vstack([np.frombuffer(r[1], dtype="float16") for r in rows]).astype("float32")
         if rows else np.zeros((0, 768), dtype="float32"))
    with _lock:
        _cache[user] = (sig, ids, M)
    return ids, M


_STOP = set("""who what when where which why how whom whose is are was were be been being am do does did
have has had the and but for nor not you your yours our ours they them their this that these those there here
with from into onto about over under than then can could would should will shall may might must just still
any some all each every much many more most very also too get got give tell me my mine its it's i'm i've i'd
please know remember again ever yet""".split())


def _tokens(query):
    """Search words: question words dropped; short tokens kept when they hold a
    digit (B6, #20); names (capitalised words) returned separately."""
    raw = re.sub(r"[^\w\s]", " ", query).split()
    words = [t for t in raw if t.lower() not in _STOP and (len(t) > 2 or (len(t) >= 2 and any(ch.isdigit() for ch in t)))]
    names = [t for t in words if t[0].isupper() and not t.isdigit()]
    return words, names


def _fts_ids(conn, query, user, n=40, tokens=None):
    tokens = tokens if tokens is not None else _tokens(query)[0]
    if not tokens:
        return []
    now = datetime.now().isoformat(timespec="seconds")
    try:
        return [r[0] for r in conn.execute(
            "SELECT f.id FROM facts f JOIN facts_fts ft ON f.id = ft.rowid WHERE facts_fts MATCH ? AND "
            "f.confirmed=1 AND (f.status IS NULL OR f.status='active') AND f.user=? AND "
            "(f.valid_until IS NULL OR f.valid_until='' OR f.valid_until > ?) ORDER BY rank LIMIT ?",
            (" OR ".join(t.replace('"', "") for t in tokens[:10]), user, now, n)).fetchall()]
    except Exception:
        return []


def hybrid_ids(query, user, k=8, timeout=QUERY_TIMEOUT, conn=None):
    """Fact ids, best first: FTS and cosine lists fused by reciprocal rank."""
    own = conn is None
    conn = conn or _db()
    try:
        words, names = _tokens(query)
        fts = _fts_ids(conn, query, user, tokens=words)
        named = _fts_ids(conn, query, user, tokens=names) if names else []
        cos = []
        try:
            ids, M = _matrix(conn, user)
            if len(ids):
                q = _embed([query], "query", timeout)[0]
                sims = M @ q
                top = np.argsort(-sims)[:40]
                cos = [int(ids[i]) for i in top if sims[i] > 0.35]
        except Exception:
            cos = []                      # embedding server slow/down: keywords only
        score = {}
        for lst, w in ((fts, 1.0), (cos, 1.0), (named, 2.0)):     # a name in the question counts double
            for rank, fid in enumerate(lst):
                score[fid] = score.get(fid, 0.0) + w / (60 + rank)
        return [fid for fid, _ in sorted(score.items(), key=lambda kv: -kv[1])[:k]]
    finally:
        if own:
            conn.close()


def hybrid(query, user, k=8, timeout=QUERY_TIMEOUT):
    conn = _db()
    try:
        ids = hybrid_ids(query, user, k, timeout, conn)
        if not ids:
            return ""
        rows = dict(conn.execute(f"SELECT id, content FROM facts WHERE id IN ({','.join('?' * len(ids))})",
                                 ids).fetchall())
        return "\n".join(rows[i] for i in ids if i in rows)
    finally:
        conn.close()


def context_for(query, sender, mode="hybrid"):
    """What the prompt would get, for tests/memory_eval.py."""
    import chip_config
    user = chip_config.USERS.get(sender, {}).get("name", "").lower()
    if mode == "pages":
        from skills import memory_pages
        if memory_pages.has_pages(user):
            return memory_pages.context(query, user)
    return hybrid(query, user)
