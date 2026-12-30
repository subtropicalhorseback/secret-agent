"""
skills/grounded/entities.py — the canonical entity table (spec 5.4 V5; A5)
==========================================================================
One table both products share. An exact or alias match (case-folded) links the
existing entity; anything else is inserted as `proposed` and becomes `active`
once it appears in >=3 documents from >=2 agencies. is_country comes from the
fixed list in countries.py. Aliases come only from config/entities.yaml and
manual merges — no model merges entities.
"""
import difflib
import json
import os
import sys

from skills.grounded import countries, store

KINDS = ("person", "org", "company", "place", "product", "event", "other")


def _fold(s):
    return countries._norm(s)


def load_config(conn):
    """Seed/refresh entities from config/entities.yaml (gitignored; example
    committed): {canonical: {kind: ..., aliases: [...]}}. Config entities are
    active."""
    import chip_config
    data = chip_config.load_yaml_config("entities") or {}
    for canonical, spec in (data.get("entities") or {}).items():
        spec = spec or {}
        aliases = sorted({str(a) for a in spec.get("aliases") or []})
        kind = spec.get("kind", "other")
        row = conn.execute("SELECT entity_id FROM entities WHERE canonical=?", (canonical,)).fetchone()
        if row:
            conn.execute("UPDATE entities SET aliases_json=?, kind=?, status='active' WHERE entity_id=?",
                         (json.dumps(aliases), kind, row["entity_id"]))
        else:
            conn.execute("INSERT INTO entities (canonical, kind, is_country, aliases_json, status, first_seen) "
                         "VALUES (?,?,?,?,?,?)", (canonical, kind, int(countries.is_country(canonical)),
                                                  json.dumps(aliases), "active", store.now()))
    conn.commit()


def find(conn, name):
    f = _fold(name)
    if not f:
        return None
    for r in conn.execute("SELECT entity_id, canonical, aliases_json FROM entities"):
        if _fold(r["canonical"]) == f or f in {_fold(a) for a in json.loads(r["aliases_json"] or "[]")}:
            return r["entity_id"]
    return None


def resolve(conn, name, kind="other"):
    """Entity id for `name`, inserting it as proposed if unknown."""
    name = " ".join(str(name or "").split())
    if not name:
        return None
    eid = find(conn, name)
    if eid:
        return eid
    kind = kind if kind in KINDS else "other"
    is_c = int(countries.is_country(name))
    cur = conn.execute("INSERT OR IGNORE INTO entities (canonical, kind, is_country, aliases_json, status, first_seen) "
                       "VALUES (?,?,?,?,?,?)", (name, "place" if is_c else kind, is_c, "[]", "proposed", store.now()))
    return cur.lastrowid or find(conn, name)


def promote(conn):
    """proposed -> active once seen in >=3 documents from >=2 agencies."""
    rows = conn.execute("""
        SELECT ce.entity_id, COUNT(DISTINCT c.doc_id) docs, COUNT(DISTINCT d.agency) ags
        FROM claim_entities ce JOIN claims c ON c.claim_id = ce.claim_id
        JOIN documents d ON d.doc_id = c.doc_id
        JOIN entities e ON e.entity_id = ce.entity_id
        WHERE e.status = 'proposed' AND c.status = 'verified'
        GROUP BY ce.entity_id HAVING docs >= 3 AND ags >= 2""").fetchall()
    for r in rows:
        conn.execute("UPDATE entities SET status='active' WHERE entity_id=?", (r["entity_id"],))
    conn.commit()
    return [r["entity_id"] for r in rows]


def names_for(conn, entity_ids):
    """{entity_id: [canonical, *aliases]} — what C4 scans for."""
    out = {}
    for eid in set(entity_ids):
        r = conn.execute("SELECT canonical, aliases_json FROM entities WHERE entity_id=?", (eid,)).fetchone()
        if r:
            out[eid] = [r["canonical"]] + json.loads(r["aliases_json"] or "[]")
    return out


def near_duplicates(conn, threshold=0.15):
    """Proposed entities within normalised edit distance <= threshold of an
    existing one, for the nightly review report (never merged by code)."""
    rows = conn.execute("SELECT entity_id, canonical, status FROM entities").fetchall()
    proposed = [r for r in rows if r["status"] == "proposed"]
    out = []
    for p in proposed:
        for r in rows:
            if r["entity_id"] == p["entity_id"]:
                continue
            ratio = difflib.SequenceMatcher(None, _fold(p["canonical"]), _fold(r["canonical"])).ratio()
            if 1 - ratio <= threshold:
                out.append((p["canonical"], r["canonical"], round(1 - ratio, 3)))
    return out
