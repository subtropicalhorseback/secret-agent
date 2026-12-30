"""
skills/grounded/store.py — data/memory/chip_grounded.db and the file store
==========================================================================
WAL, foreign keys on, numbered migrations in schema_version, ISO-8601 local
timestamps with offset. One database for both products, partitioned by a
`product` column; product tables carry a brief_ / chile_ prefix. Raw HTML and
extracted text live on disk by content hash (gzip), shared across products.
"""
import gzip
import hashlib
import os
import sqlite3
import sys
from datetime import datetime

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from chip_config import WORKSPACE  # noqa: E402

CAP_BYTES = 5 * 1024 ** 3


def db_path():
    return os.getenv("CHIP_GROUNDED_DB") or f"{WORKSPACE}/data/memory/chip_grounded.db"


def files_dir():
    return os.getenv("CHIP_GROUNDED_DIR") or f"{WORKSPACE}/data/grounded"


def product_dirs():
    """Every folder counted against the disk cap (spec section 9)."""
    base = os.getenv("CHIP_GROUNDED_DATA_ROOT") or f"{WORKSPACE}/data"
    return [files_dir(), os.path.join(base, "brief"), os.path.join(base, "chile")]


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


MIGRATIONS = [
    (1, """
CREATE TABLE runs (
  run_id TEXT PRIMARY KEY, product TEXT NOT NULL CHECK (product IN ('brief','chile')),
  run_date TEXT NOT NULL, kind TEXT NOT NULL,
  started_at TEXT NOT NULL, finished_at TEXT,
  status TEXT NOT NULL CHECK (status IN ('running','delivered','delivered_partial',
    'built','built_not_sent','staged','failed','aborted','shadow','noop')),
  code_sha TEXT, config_hash TEXT, prompts_json TEXT, models_json TEXT, notes TEXT, pid INTEGER);
CREATE TABLE run_steps (
  run_id TEXT NOT NULL REFERENCES runs, stage TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('running','done','partial','failed','skipped')),
  started_at TEXT, finished_at TEXT, input_hash TEXT, output_hash TEXT,
  counts_json TEXT, error TEXT, PRIMARY KEY (run_id, stage));
CREATE TABLE fetches (
  fetch_id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, product TEXT NOT NULL,
  source_id TEXT NOT NULL, url TEXT NOT NULL, status_code INTEGER, fetched_at TEXT NOT NULL,
  raw_sha256 TEXT, raw_path TEXT, bytes INTEGER, outcome TEXT NOT NULL);
CREATE TABLE documents (
  doc_id INTEGER PRIMARY KEY, product TEXT NOT NULL, canonical_url TEXT NOT NULL,
  source_id TEXT NOT NULL, agency TEXT NOT NULL, via TEXT, title TEXT,
  published_at TEXT, first_seen_at TEXT NOT NULL, text_sha256 TEXT, text_path TEXT,
  text_source TEXT CHECK (text_source IN ('article','api_body','feed_summary','reference')),
  prefilter_hits TEXT, run_id TEXT,
  status TEXT NOT NULL CHECK (status IN ('collected','extracted','expired','duplicate')),
  UNIQUE (product, canonical_url));
CREATE TABLE claims (
  claim_id INTEGER PRIMARY KEY, doc_id INTEGER NOT NULL REFERENCES documents,
  run_id TEXT NOT NULL, text TEXT NOT NULL, cited_text TEXT NOT NULL,
  char_start INTEGER NOT NULL, char_end INTEGER NOT NULL, event_date TEXT,
  numbers_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL CHECK (status IN ('candidate','verified','rejected')),
  reject_reason TEXT, entailment TEXT, created_at TEXT NOT NULL);
CREATE TABLE entities (
  entity_id INTEGER PRIMARY KEY, canonical TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
  is_country INTEGER NOT NULL DEFAULT 0, aliases_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL CHECK (status IN ('active','proposed')), first_seen TEXT NOT NULL);
CREATE TABLE claim_entities (claim_id INTEGER NOT NULL, entity_id INTEGER NOT NULL,
  PRIMARY KEY (claim_id, entity_id));
CREATE TABLE claim_tags (claim_id INTEGER NOT NULL, tag TEXT NOT NULL, PRIMARY KEY (claim_id, tag));
CREATE TABLE claim_embeddings (claim_id INTEGER PRIMARY KEY, vec BLOB NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE drafts (
  draft_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, product TEXT NOT NULL,
  draft_json TEXT NOT NULL, signal_note TEXT, pdf_path TEXT, pdf_sha256 TEXT,
  md_path TEXT, created_at TEXT NOT NULL);
CREATE TABLE draft_sentences (
  draft_id TEXT NOT NULL, section_id TEXT NOT NULL, ord INTEGER NOT NULL,
  lang TEXT NOT NULL DEFAULT 'en', text TEXT NOT NULL, claim_ids_json TEXT NOT NULL,
  tag TEXT, PRIMARY KEY (draft_id, section_id, ord));
CREATE TABLE deliveries (
  delivery_id INTEGER PRIMARY KEY, draft_id TEXT NOT NULL,
  channel TEXT NOT NULL CHECK (channel IN ('signal','drive')),
  status TEXT NOT NULL CHECK (status IN ('sent','sent_direct','failed','unknown','shadow','held')),
  ref TEXT, at TEXT NOT NULL);
CREATE TABLE gaps (run_id TEXT NOT NULL, section_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('quiet','collection_failed','validation_emptied')),
  reason TEXT NOT NULL);
CREATE TABLE validator_log (run_id TEXT NOT NULL, draft_id TEXT, rule TEXT NOT NULL,
  mode TEXT NOT NULL CHECK (mode IN ('enforce','log_only')), outcome TEXT NOT NULL,
  detail TEXT, at TEXT NOT NULL);
CREATE TABLE readings (
  series TEXT NOT NULL, as_of TEXT NOT NULL, value REAL, value_text TEXT, unit TEXT,
  source_id TEXT NOT NULL, source_url TEXT, fetched_at TEXT NOT NULL, run_id TEXT,
  PRIMARY KEY (series, as_of));
CREATE TABLE store_sizes (day TEXT PRIMARY KEY, bytes INTEGER NOT NULL);
CREATE INDEX idx_claims_doc ON claims(doc_id);
CREATE INDEX idx_claims_status ON claims(status, created_at);
CREATE INDEX idx_claim_entities_e ON claim_entities(entity_id);
CREATE INDEX idx_claim_tags_t ON claim_tags(tag);
CREATE INDEX idx_documents_ps ON documents(product, status);
CREATE INDEX idx_readings_sa ON readings(series, as_of);
CREATE INDEX idx_runs_pd ON runs(product, run_date);
"""),
    (2, """
CREATE TABLE chile_lessons (
  n INTEGER NOT NULL, version INTEGER NOT NULL, deliver_on TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('built','held_sources','held_length',
    'held_spanish','held_privacy','delivered','delivered_partial','superseded')),
  reason TEXT, draft_id TEXT, pdf_path TEXT, pdf_sha256 TEXT,
  built_at TEXT NOT NULL, dated INTEGER NOT NULL, run_id TEXT, sources_json TEXT,
  hold_noted INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (n, version));
CREATE TABLE chile_learner_errors (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, n INTEGER, round INTEGER,
  type TEXT NOT NULL, original TEXT, fix TEXT);
"""),
    (3, """
CREATE TABLE brief_stories (story_id INTEGER PRIMARY KEY, label TEXT, centroid BLOB,
  entities_json TEXT NOT NULL DEFAULT '[]', first_seen TEXT NOT NULL, last_seen TEXT NOT NULL);
CREATE TABLE brief_claim_story (claim_id INTEGER PRIMARY KEY, story_id INTEGER NOT NULL,
  score REAL, method TEXT, at TEXT NOT NULL);
CREATE TABLE brief_claim_scores (
  claim_id INTEGER NOT NULL, run_id TEXT NOT NULL, interest TEXT,
  features_json TEXT, k INTEGER, eligible INTEGER NOT NULL DEFAULT 0,
  group_id INTEGER, source_count INTEGER, novelty REAL, score REAL,
  selected INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (claim_id, run_id));
CREATE INDEX idx_bcs_run ON brief_claim_scores(run_id, selected);
"""),
]


def connect(path=None):
    path = path or db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    c = sqlite3.connect(path, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    migrate(c)
    return c


def migrate(c):
    c.execute("CREATE TABLE IF NOT EXISTS schema_version (v INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    have = {r[0] for r in c.execute("SELECT v FROM schema_version")}
    for v, sql in MIGRATIONS:
        if v in have:
            continue
        c.executescript("BEGIN;" + sql + f"INSERT INTO schema_version VALUES ({v}, '{now()}');COMMIT;")
    return sorted(have | {v for v, _ in MIGRATIONS})


# ─── content-addressed files ──────────────────────────────────────────────────

def _put(kind, data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    sha = hashlib.sha256(data).hexdigest()
    ext = "html.gz" if kind == "raw" else "txt.gz"
    d = os.path.join(files_dir(), kind)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"{sha}.{ext}")
    if not os.path.exists(path):
        tmp = path + ".tmp"
        with gzip.open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    return sha, path


def put_raw(data):
    return _put("raw", data)


def put_text(text):
    return _put("text", text)


def read_text(path):
    with gzip.open(path, "rb") as f:
        return f.read().decode("utf-8", "replace")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(s):
    return hashlib.sha256(str(s).encode("utf-8")).hexdigest()


# ─── size and health ──────────────────────────────────────────────────────────

def _dir_bytes(d):
    total = 0
    for root, _, files in os.walk(d):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def store_bytes():
    total = sum(_dir_bytes(d) for d in product_dirs())
    for suffix in ("", "-wal", "-shm"):
        try:
            total += os.path.getsize(db_path() + suffix)
        except OSError:
            pass
    return total


def health_line():
    """One line for system_health: store size vs cap, 30-day growth, last run
    of each product with its status."""
    try:
        c = connect()
        size = store_bytes()
        old = c.execute("SELECT bytes FROM store_sizes WHERE day <= date('now','-30 day') "
                        "ORDER BY day DESC LIMIT 1").fetchone()
        growth = f", +{(size - old[0]) / 1e6:.0f} MB in 30 days" if old else ""
        parts = []
        for prod in ("brief", "chile"):
            r = c.execute("SELECT run_date, kind, status FROM runs WHERE product=? "
                          "ORDER BY started_at DESC LIMIT 1", (prod,)).fetchone()
            parts.append(f"{prod}: {r['kind']} {r['run_date']} {r['status']}" if r else f"{prod}: no runs")
        c.close()
        return (f"Grounded store {size / 1e9:.2f} of {CAP_BYTES / 1e9:.0f} GB{growth}; "
                + "; ".join(parts))
    except Exception as e:
        return f"Grounded store: unavailable ({e})"
