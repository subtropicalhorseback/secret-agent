"""
skills/brief/select.py — what goes in the brief (spec 6.3.4–6.3.9; A6)
====================================================================
features (HAIKU, structured) → code eligibility → same-run grouping → novelty
→ score → selection; recurrence is computed separately over eligible claims.
All LOCKED rules in spec 6.3, with amendment A6 (recurrence counts ACTIVE
entities only, the same bar as grouping).
"""
import json
import math
import os
from datetime import date, timedelta

from skills.grounded import limits, validate, verify

_P = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts")
BAR = ("personal_consequence", "scope_beyond_origin", "predicted_ripple")
FEATURES = BAR + ("electoral_meta",)


def features_schema():
    feat = {"type": "object", "additionalProperties": False, "required": ["answer", "reason"],
            "properties": {"answer": {"type": "boolean"}, "reason": {"type": "string"}}}
    return {"type": "object", "additionalProperties": False, "required": ["items"], "properties": {
        "items": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                             "required": ["i"] + list(FEATURES),
                                             "properties": {"i": {"type": "integer"},
                                                            **{f: feat for f in FEATURES}}}}}}


def score_features(conn, claim_ids, cfg, json_call=None, stage=None, batch=15):
    """{claim_id: {feature: (bool, reason)}} for claims tagged with an interest."""
    from skills import llm
    by_int = {i["id"]: i for i in cfg["interests"]}
    rows = []
    for cid in claim_ids:
        tags = [r[0] for r in conn.execute("SELECT tag FROM claim_tags WHERE claim_id=?", (cid,)) if r[0] in by_int]
        if tags:
            text = conn.execute("SELECT text FROM claims WHERE claim_id=?", (cid,)).fetchone()[0]
            rows.append((cid, text, tags))
    out = {}
    head = open(os.path.join(_P, "score_features.md")).read()
    chunks = [rows[i:i + batch] for i in range(0, len(rows), batch)]

    def work(chunk):
        if stage is not None and stage.expired():
            return chunk, None
        lines = "\n".join(f"{n}. CLAIM: {t}\n   STAKES: " + " / ".join(by_int[x]["why"] for x in tags)
                          for n, (cid, t, tags) in enumerate(chunk, 1))
        try:
            with limits.model_slot():
                return chunk, (json_call or (lambda p, s: llm.claude_json(p, s, model=llm.HAIKU, effort="low",
                                                                         max_tokens=8000)))(head + "\n\n" + lines,
                                                                                            features_schema())
        except Exception:
            return chunk, None
    # In parallel (8 at once, the shared model-call limit): sequential batches
    # took ~11 s each and ran out the budget on a 1,000-claim day (24 Nov live).
    for chunk, res in limits.pool_map(work, chunks):
        for it in (res or {}).get("items", []):
            n = it.get("i")
            if isinstance(n, int) and 1 <= n <= len(chunk):
                out[chunk[n - 1][0]] = {f: (bool(it[f]["answer"]), it[f].get("reason", "")) for f in FEATURES}
    return out


def eligibility(conn, cid, feats, cfg):
    """(eligible, k, interests) — code decides, from the model's answers."""
    by_int = {i["id"]: i for i in cfg["interests"]}
    tags = [r[0] for r in conn.execute("SELECT tag FROM claim_tags WHERE claim_id=?", (cid,)) if r[0] in by_int]
    k = sum(1 for f in BAR if feats.get(f, (False,))[0])
    ok = []
    for t in tags:
        it = by_int[t]
        if k < int(it.get("min_features", 1)):
            continue
        if it.get("drop_if_feature") and feats.get(it["drop_if_feature"], (False,))[0]:
            continue
        ok.append(t)
    return bool(ok), k, ok


def _active_noncountry(conn, cid):
    return {r[0] for r in conn.execute(
        "SELECT e.entity_id FROM claim_entities ce JOIN entities e ON e.entity_id=ce.entity_id "
        "WHERE ce.claim_id=? AND e.status='active' AND e.is_country=0", (cid,))}


def group(conn, claim_ids, cos_min=0.80):
    """Same-run groups (LOCKED): share >=1 active non-country entity, the same
    known event date, and cosine >= cos_min. Returns {claim_id: group_id}."""
    parent = {c: c for c in claim_ids}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]; x = parent[x]
        return x
    info = {}
    for c in claim_ids:
        ed = conn.execute("SELECT event_date FROM claims WHERE claim_id=?", (c,)).fetchone()[0]
        info[c] = (ed, _active_noncountry(conn, c), verify.vector(conn, c))
    ids = list(claim_ids)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            ea, sa, va = info[a]
            eb, sb, vb = info[b]
            if not ea or ea != eb or not (sa & sb) or va is None or vb is None or va.shape != vb.shape:
                continue
            if float(va @ vb) >= cos_min:
                parent[find(a)] = find(b)
    return {c: find(c) for c in ids}


def novelty(conn, cid, run_date, repeat_cos=0.90, window_days=7, factor=0.3):
    """0.3 only for a near-identical repeat of a claim a DELIVERED brief
    selected in the last 7 days; anything else (an escalation is different
    text) scores 1.0. Shadow and unsent runs don't count (3 Dec 2026: an
    evening shadow build would have marked the next morning's news as
    repeats of stories the reader never got)."""
    v = verify.vector(conn, cid)
    if v is None:
        return 1.0
    start = (date.fromisoformat(str(run_date)) - timedelta(days=window_days)).isoformat()
    rows = conn.execute("SELECT DISTINCT s.claim_id FROM brief_claim_scores s JOIN runs r ON r.run_id=s.run_id "
                        "WHERE s.selected=1 AND r.status IN ('delivered','delivered_partial') "
                        "AND r.run_date >= ? AND r.run_date < ? AND s.claim_id != ?",
                        (start, str(run_date), cid)).fetchall()
    for r in rows:
        w = verify.vector(conn, r[0])
        if w is not None and w.shape == v.shape and float(v @ w) >= repeat_cos:
            return factor
    return 1.0


def score(max_priority, k, source_count, nov, entail_factor):
    return max_priority * (1 + 0.5 * (k - 1)) * (1 + 0.25 * math.log2(max(1, source_count))) * nov * entail_factor


def select(conn, run, verified_ids, feats, cfg):
    """Scores every verified claim, writes brief_claim_scores, and returns the
    selected claim ids grouped by interest: {interest: [claim_id, ...]}."""
    by_int = {i["id"]: i for i in cfg["interests"]}
    elig = {}
    for cid in verified_ids:
        if cid in feats:
            ok, k, ints = eligibility(conn, cid, feats[cid], cfg)
            elig[cid] = (ok, k, ints)
    groups = group(conn, [c for c, (ok, _, _) in elig.items() if ok], cfg["grouping"]["cos_min"])
    members = {}
    for c, g in groups.items():
        members.setdefault(g, []).append(c)
    scored = []
    nv = cfg["novelty"]
    # layout: news (6 Dec 2026: one section, no quotas): every interest weighs
    # the same, so importance decides (features met, outlets, novelty, entailment); one pass, no cap.
    news = cfg.get("layout") == "news"
    weight = (lambda ints: 1.0 if ints else 0.0) if news else \
        (lambda ints: max((float(by_int[i]["priority"]) for i in ints), default=0.0))
    for cid, (ok, k, ints) in elig.items():
        g = groups.get(cid, cid)
        agencies = {r[0] for r in conn.execute(
            f"SELECT DISTINCT d.agency FROM claims c JOIN documents d ON d.doc_id=c.doc_id WHERE c.claim_id IN "
            f"({','.join('?' * len(members.get(g, [cid])))})", members.get(g, [cid]))}
        ent = conn.execute("SELECT entailment FROM claims WHERE claim_id=?", (cid,)).fetchone()[0]
        nov = novelty(conn, cid, run.run_date, nv["repeat_cos"], nv["window_days"], nv["repeat_factor"]) if ok else 1.0
        s = score(weight(ints), k, len(agencies), nov, 0.7 if ent == "partial" else 1.0) if ok else 0.0
        conn.execute("INSERT OR REPLACE INTO brief_claim_scores (claim_id, run_id, interest, features_json, k, "
                     "eligible, group_id, source_count, novelty, score, selected) VALUES (?,?,?,?,?,?,?,?,?,?,0)",
                     (cid, run.run_id, ",".join(ints), json.dumps(feats[cid]), k, int(ok), g, len(agencies), nov, s))
        if ok:
            scored.append((s, cid, g, ints))
    scored.sort(key=lambda x: -x[0])
    chosen, used_groups, vecs = [], set(), []
    cap = int(cfg.get("max_per_interest", 8))
    per = {}

    def home(ints):
        return max(ints, key=lambda i: float(by_int[i]["priority"]))
    # Two passes: first each interest up to its cap (so a high-priority
    # interest can't take every slot — 24 Nov live: World got 0 of 32), then
    # any slots left go by score alone.
    for capped in ((False,) if news else (True, False)):
        for s, cid, g, ints in scored:
            if len(chosen) >= cfg["max_selected_claims"]:
                break
            if g in used_groups or cid in {c for c, _ in chosen}:
                continue
            if capped and per.get(home(ints), 0) >= cap:
                continue
            if validate.dangling(conn.execute("SELECT text FROM claims WHERE claim_id=?", (cid,)).fetchone()[0]):
                continue                  # "He said…", "That law…": no subject a reader can see
            v = verify.vector(conn, cid)
            if v is not None and any(w.shape == v.shape and float(v @ w) >= nv["repeat_cos"] for w in vecs):
                continue                  # near-identical to one already chosen in this brief
            used_groups.add(g)
            if v is not None:
                vecs.append(v)
            chosen.append((cid, ints))
            per[home(ints)] = per.get(home(ints), 0) + 1
    # One section per article: every chosen claim from a document goes where
    # that document's best-scoring claim went (no story in two sections).
    out, doc_home = {}, {}
    for cid, ints in chosen:
        doc = conn.execute("SELECT doc_id FROM claims WHERE claim_id=?", (cid,)).fetchone()[0]
        best = doc_home.setdefault(doc, home(ints))
        out.setdefault(best, []).append(cid)
        conn.execute("UPDATE brief_claim_scores SET selected=1 WHERE claim_id=? AND run_id=?", (cid, run.run_id))
    conn.commit()
    return out


def recurrence(conn, run_date, cfg):
    """Recurrence lines (LOCKED + A6) over verified ELIGIBLE claims of the last
    7 days: single ACTIVE non-country entities, and pairs of active entities
    with at least one non-country member (country–country pairs never count).
    Threshold 3; at most 3 lines ranked by count × the highest interest
    priority involved. Returns [{text, claim_ids}]."""
    rc = cfg["recurrence"]
    by_int = {i["id"]: float(i["priority"]) for i in cfg["interests"]}
    start = (date.fromisoformat(str(run_date)) - timedelta(days=rc["window_days"] - 1)).isoformat()
    rows = conn.execute("SELECT DISTINCT s.claim_id, s.interest FROM brief_claim_scores s JOIN runs r ON "
                        "r.run_id=s.run_id WHERE s.eligible=1 AND r.run_date BETWEEN ? AND ?",
                        (start, str(run_date))).fetchall()
    # A name in more than a tenth of the window's claims (a president, the
    # biggest company of the moment) is the weather, not a finding: it can
    # still count inside a pair, but never on its own.
    ubiquitous = {r[0] for r in conn.execute(
        f"SELECT ce.entity_id FROM claim_entities ce WHERE ce.claim_id IN ({','.join('?' * len(rows)) or 'NULL'}) "
        f"GROUP BY ce.entity_id HAVING COUNT(DISTINCT ce.claim_id) > ?",
        [r[0] for r in rows] + [max(10, len(rows) // 10)])}
    ents = {}
    for r in rows:
        es = conn.execute("SELECT e.entity_id, e.canonical, e.is_country FROM claim_entities ce JOIN entities e ON "
                          "e.entity_id=ce.entity_id WHERE ce.claim_id=? AND e.status='active'", (r[0],)).fetchall()
        ents[r[0]] = ([(e[0], e[1], e[2]) for e in es], max((by_int.get(i, 0) for i in (r[1] or "").split(",")), default=0))
    counts = {}
    for cid, (es, prio) in ents.items():
        keys = [((e[1],), e[2] == 0) for e in es if e[2] == 0 and e[0] not in ubiquitous]
        for i, a in enumerate(es):
            for b in es[i + 1:]:
                if a[2] == 1 and b[2] == 1:
                    continue
                keys.append((tuple(sorted((a[1], b[1]))), True))
        for key, ok in keys:
            if ok:
                c = counts.setdefault(key, {"claims": set(), "prio": 0})
                c["claims"].add(cid); c["prio"] = max(c["prio"], prio)
    lines = [(len(v["claims"]) * v["prio"], key, v) for key, v in counts.items() if len(v["claims"]) >= rc["threshold"]]
    lines.sort(key=lambda x: (-x[0], -len(x[1])))
    out = []
    for _, key, v in lines[:rc["max_lines"]]:
        out.append({"text": f"{' + '.join(key)}: {len(v['claims'])} items in {rc['window_days']} days",
                    "claim_ids": sorted(v["claims"])})
    return out


def thread(conn, claim_ids, attach_cos=0.75, jaccard_min=0.2):
    """Log-only story threading (LOCKED): assignments are stored for 30 days of
    calibration data and never used for selection."""
    import numpy as np
    from skills.grounded import store
    stories = conn.execute("SELECT story_id, centroid, entities_json FROM brief_stories").fetchall()
    for cid in claim_ids:
        v = verify.vector(conn, cid)
        if v is None:
            continue
        es = {r[0] for r in conn.execute("SELECT entity_id FROM claim_entities WHERE claim_id=?", (cid,))}
        best, best_s = None, 0.0
        for s in stories:
            cen = np.frombuffer(s["centroid"], dtype=np.float32)
            se = set(json.loads(s["entities_json"]))
            jac = len(es & se) / len(es | se) if es | se else 0.0
            cos = float(v @ cen / (np.linalg.norm(cen) or 1))
            sc = 0.7 * cos + 0.3 * jac
            if cos >= attach_cos and jac >= jaccard_min and sc > best_s:
                best, best_s = s, sc
        if best is None:
            sid = conn.execute("INSERT INTO brief_stories (label, centroid, entities_json, first_seen, last_seen) "
                               "VALUES (?,?,?,?,?)", (None, v.astype("float32").tobytes(), json.dumps(sorted(es)),
                                                      store.now(), store.now())).lastrowid
            method = "new"
        else:
            sid, method = best["story_id"], "attach"
            cen = np.frombuffer(best["centroid"], dtype=np.float32)
            conn.execute("UPDATE brief_stories SET centroid=?, entities_json=?, last_seen=? WHERE story_id=?",
                         (((cen + v) / 2).astype("float32").tobytes(),
                          json.dumps(sorted(set(json.loads(best["entities_json"])) | es)), store.now(), sid))
        conn.execute("INSERT OR REPLACE INTO brief_claim_story VALUES (?,?,?,?,?)",
                     (cid, sid, best_s, method, store.now()))
    conn.commit()
