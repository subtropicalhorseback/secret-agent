"""Grounded documents — shared core (spec 5.1–5.4, 5.7, 9; tests G1–G5, G9).

Standalone, no pytest, no network, no real models: HTTP, the citations model,
the tagger, the entailment judge and the embedder are fakes. Every store lives
in a temp dir. All data is invented. Exits non-zero on failure.
"""
import ast
import glob
import json
import os
import sys
import tempfile
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
T = tempfile.mkdtemp(prefix="grounded_core_")
os.environ["CHIP_GROUNDED_DB"] = os.path.join(T, "g.db")
os.environ["CHIP_GROUNDED_DIR"] = os.path.join(T, "files")
os.environ["CHIP_GROUNDED_DATA_ROOT"] = os.path.join(T, "data")
os.environ["CHIP_OUTBOX_DIR"] = os.path.join(T, "outbox")
os.environ["CHIP_WEBLOG_DIR"] = os.path.join(T, "weblog")
os.environ["CHIP_WEB_DB"] = os.path.join(T, "web.db")

from skills.grounded import cost, entities, extract, fetch, retention, runs, store, verify  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:400]}")


print("G1 the core never imports a product")
bad = []
for p in glob.glob(os.path.join(ROOT, "skills", "grounded", "*.py")):
    for node in ast.walk(ast.parse(open(p).read())):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
        bad += [(os.path.basename(p), n) for n in names if n and ("skills.brief" in n or "skills.chile" in n)]
check("no grounded/ module imports skills.brief or skills.chile", not bad, bad)

print("G2 store")
c = store.connect()
v1 = store.migrate(c)
v2 = store.migrate(c)
c2 = store.connect()
check("migrations apply twice without error", v1 == v2 == [1, 2, 3], (v1, v2))
check("WAL and foreign keys on", c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
      and c.execute("PRAGMA foreign_keys").fetchone()[0] == 1)

print("G3 runs")
r1 = runs.start_run("brief", "daily", "2030-01-07", conn=c)
with r1.stage("fetch", budget_s=0.05) as st:
    time.sleep(0.08)
    st.expired()
check("a stage past its budget is marked partial", c.execute(
    "SELECT status FROM run_steps WHERE run_id=? AND stage='fetch'", (r1.run_id,)).fetchone()[0] == "partial")
check("…and the run is not failed", c.execute("SELECT status FROM runs WHERE run_id=?",
                                               (r1.run_id,)).fetchone()[0] == "running")
c.execute("INSERT INTO documents (product, canonical_url, source_id, agency, first_seen_at, run_id, status) "
          "VALUES ('brief','https://example.invalid/left','s','Agency A',?,?, 'collected')",
          (store.now(), r1.run_id))
c.commit()
r1.finish("shadow")
check("documents still collected at run end become expired",
      c.execute("SELECT status FROM documents WHERE canonical_url LIKE '%left'").fetchone()[0] == "expired")
r2 = runs.start_run("brief", "daily", "2030-01-07", conn=c)
check("a date that already finished is a noop", r2.noop)
r3 = runs.start_run("brief", "daily", "2030-01-08", conn=c)
with r3.stage("fetch"):
    pass
c.execute("UPDATE runs SET pid=999999 WHERE run_id=?", (r3.run_id,)); c.commit()
r4 = runs.start_run("brief", "daily", "2030-01-08", conn=c)
check("a stopped run resumes with the same id", r4.run_id == r3.run_id and not r4.noop)
check("…and knows which stages are done", r4.done("fetch") and not r4.done("extract"))
try:
    with r4.stage("boom"):
        raise RuntimeError("x")
except RuntimeError:
    pass
check("an exception marks only that stage failed", c.execute(
    "SELECT status FROM run_steps WHERE run_id=? AND stage='boom'", (r4.run_id,)).fetchone()[0] == "failed")

print("fetch")
check("canonical URL: host lowercased, fragment and tracking params dropped",
      fetch.canonical_url("https://News.Example.INVALID/a?id=3&utm_source=x&ocid=y#frag")
      == "https://news.example.invalid/a?id=3")
agg = {"id": "agg", "agency": "Aggregator", "aggregator": True}
check("aggregator: agency from the RSS origin, via the aggregator",
      fetch.agency_for({"origin": "Reuters"}, agg) == ("Reuters", "Aggregator"))
check("aggregator: agency from a byline", fetch.agency_for({"byline": "By AFP staff"}, agg) == ("AFP", "Aggregator"))
check("aggregator with no known agency: dropped", fetch.agency_for({"byline": "Jane Roe"}, agg) == (None, None))
check("first party: agency from the registry", fetch.agency_for({}, {"id": "s", "agency": "Wire Two"})
      == ("Wire Two", None))
LONG = ("<html><body><article><h1>Mine output</h1>"
        + "".join(f"<p>The Example Copper Corporation said output at its northern mine reached "
                  f"{i}.5 million tonnes in 2029, up from the year before, according to the company report "
                  f"released on Monday in the capital.</p>" for i in range(1, 6)) + "</article></body></html>")
CALLS = []


def fake_http(url, headers=None, auth=None, params=None):
    CALLS.append(url)
    if "fail" in url:
        return 503, b""
    return 200, LONG.encode()

rf = runs.start_run("chile", "build", "2030-01-09", conn=c)
fx = fetch.Fetcher(rf, c, http_get=fake_http)
src = {"id": "wire", "agency": "Wire One"}
ids = fx.collect_articles(src, [{"url": "https://example.invalid/a1?utm_x=1", "title": "Mine",
                                 "summary": "short"},
                                {"url": "https://fail.example.invalid/a2", "title": "Port",
                                 "summary": "The port handled forty ships in March, the port authority said in a statement."}])
docs = [dict(r) for r in c.execute("SELECT * FROM documents WHERE run_id=?", (rf.run_id,))]
check("an article is extracted with trafilatura", any(d["text_source"] == "article" for d in docs), docs)
check("a failed page falls back to the feed summary", any(d["text_source"] == "feed_summary" for d in docs), docs)
check("every request is recorded", c.execute("SELECT COUNT(*) FROM fetches WHERE run_id=?",
                                             (rf.run_id,)).fetchone()[0] == 2)
again = fx.collect_articles(src, [{"url": "https://example.invalid/a1", "title": "Mine", "summary": ""}])
check("a URL seen before is never collected again", again == [] and len(CALLS) == 2, (again, CALLS))

print("G4 extract")


def blk(text, cits=None):
    return types.SimpleNamespace(type="text", text=text, citations=cits)


def cit(doc_text, span):
    a = doc_text.index(span)
    return types.SimpleNamespace(type="char_location", cited_text=span, start_char_index=a,
                                 end_char_index=a + len(span))

doc_id = [d for d in docs if d["text_source"] == "article"][0]["doc_id"]
text = store.read_text(c.execute("SELECT text_path FROM documents WHERE doc_id=?", (doc_id,)).fetchone()[0])
span1 = "output at its northern mine reached 1.5 million tonnes in 2029"
span2 = "output at its northern mine reached 2.5 million tonnes in 2029"
span3 = "output at its northern mine reached 3.5 million tonnes in 2029"
WRONG = "output at its northern mine reached 4.5 million tonnes in 2029"


def fake_call(msgs, system, model):
    d = msgs[0]["content"][0]
    assert d["citations"]["enabled"] and d["source"]["type"] == "text"
    return types.SimpleNamespace(content=[
        blk("Here are the claims:"),                                                     # uncited
        blk("The Example Copper Corporation said mine output reached 1.5 million tonnes in 2029.",
            [cit(text, span1)]),
        blk("Mine output reached 9.5 million tonnes in 2029 at the northern mine site.", [cit(text, span2)]),
        blk("Output rose.", [cit(text, span3)]),                                          # too short (V3)
        blk("The Example Copper Corporation said mine output reached 4.5 million tonnes in 2029.",
            [types.SimpleNamespace(type="char_location", cited_text=WRONG, start_char_index=0,
                                   end_char_index=len(WRONG))]),                         # span mismatch
    ])

cands = extract.extract(rf, c, [doc_id], call=fake_call)
check("cited blocks become candidate claims; the uncited block is dropped", len(cands) == 4, cands)

SRC = ("Talks stalled on Monday. The Example Minister Ana Ruiz said the embargo was having a severe impact on "
       "exporters, and that output is falling. Officials in the capital denied it.")
sp = lambda t: types.SimpleNamespace(type="char_location", cited_text=t, start_char_index=SRC.index(t),  # noqa: E731
                                     end_char_index=SRC.index(t) + len(t))
got = extract.candidates_from(types.SimpleNamespace(content=[
    blk("Here are the claims:\n"),
    blk("The Example Minister Ana Ruiz said the embargo was "), blk("having a severe impact on exporters",
                                                                    [sp("having a severe impact on exporters")]),
    blk(".\n"),
    blk("having a severe impact on exporters and growers", [sp("having a severe impact on")]),
]), 10, SRC)
check("a sentence the API split is one claim, its lead-in kept, citing the whole source sentence (3 Dec 2026)",
      len(got) == 1 and got[0][0].startswith("The Example Minister Ana Ruiz said") and "Ana Ruiz" in got[0][1]
      and SRC[got[0][2]:got[0][3]] == got[0][1], got)

print("G5 verify")
seen_by_tagger = []


def fake_json(prompt, schema):
    lines = [l for l in prompt.splitlines() if l[:1].isdigit() and ". " in l]
    seen_by_tagger.extend(lines)
    return {"items": [{"i": i, "entities": [{"name": "Example Copper Corporation", "kind": "company"},
                                             {"name": "Chile", "kind": "place"}],
                       "tags": ["mining", "Weather"], "event_date": "2029-12-31",
                       "numbers": [{"value": "1.5", "unit": "million tonnes"}]} for i in range(1, len(lines) + 1)]}

verified = verify.verify(rf, c, cands, vocab=["mining", "trade"], v6=True,
                         calls={"json": fake_json, "gemini": lambda p: {"verdicts": [{"i": 1, "verdict": "supported"}]},
                                "embed": lambda t: [0.1] * 768})
reasons = dict(c.execute("SELECT text, reject_reason FROM claims WHERE status='rejected'").fetchall())
check("number not in the cited span → rejected", any(v == "number_not_in_source" for v in reasons.values()), reasons)
check("too short → rejected", any(v == "length" for v in reasons.values()), reasons)
check("span not in the stored text → rejected", any(v == "span_mismatch" for v in reasons.values()), reasons)
check("V1–V3 run before tagging: the tagger saw only the survivor", len(seen_by_tagger) == 1, seen_by_tagger)
check("one claim verified, tagged only with vocabulary tags (V4)", len(verified) == 1 and
      [r[0] for r in c.execute("SELECT tag FROM claim_tags WHERE claim_id=?", (verified[0],))] == ["mining"])
chile = c.execute("SELECT is_country, status FROM entities WHERE canonical='Chile'").fetchone()
check("the country flag comes from the fixed list (V5)", chile and chile["is_country"] == 1)
check("a new entity starts proposed", c.execute("SELECT status FROM entities WHERE canonical="
                                                "'Example Copper Corporation'").fetchone()[0] == "proposed")
check("a verified claim gets a float16 embedding", c.execute(
    "SELECT length(vec) FROM claim_embeddings WHERE claim_id=?", (verified[0],)).fetchone()[0] == 768 * 2)
eid = entities.find(c, "Example Copper Corporation")
for n, ag in ((2, "Wire Two"), (3, "Wire One")):
    c.execute("INSERT INTO documents (product, canonical_url, source_id, agency, first_seen_at, status) "
              "VALUES ('chile', ?, 's', ?, ?, 'extracted')", (f"https://example.invalid/p{n}", ag, store.now()))
    d = c.execute("SELECT last_insert_rowid()").fetchone()[0]
    c.execute("INSERT INTO claims (doc_id, run_id, text, cited_text, char_start, char_end, status, created_at) "
              "VALUES (?, 'x', 't', 't', 0, 1, 'verified', ?)", (d, store.now()))
    c.execute("INSERT INTO claim_entities VALUES (last_insert_rowid(), ?)", (eid,))
c.commit()
entities.promote(c)
check("proposed → active at 3 documents from 2 agencies", c.execute(
    "SELECT status FROM entities WHERE entity_id=?", (eid,)).fetchone()[0] == "active")
r = c.execute("SELECT claim_id FROM claims WHERE status='candidate'").fetchall()
check("nothing is left as a bare candidate after verify", not [x for x in r if x[0] in cands], r)
not_ent = c.execute("INSERT INTO claims (doc_id, run_id, text, cited_text, char_start, char_end, status, created_at) "
                    "VALUES (?, 'x', 'a b c d e f', 'a', 0, 1, 'candidate', ?)", (doc_id, store.now())).lastrowid
verify.v6_entailment(c, [not_ent], gemini_call=lambda p: {"verdicts": [{"i": 1, "verdict": "not_supported"}]})
check("V6 not_supported → rejected", c.execute("SELECT reject_reason FROM claims WHERE claim_id=?",
                                               (not_ent,)).fetchone()[0] == "not_entailed")

print("threads keep the trace (cost attribution)")
import contextvars  # noqa: E402
from skills.grounded import limits  # noqa: E402
_cv = contextvars.ContextVar("trace_test", default=None)
_cv.set("run1:extract")
check("worker threads see the caller's trace", limits.pool_map(lambda _: _cv.get(), [1, 2, 3]) == ["run1:extract"] * 3)

print("cost (5.7)")
logp = os.path.join(T, "calls.log")
open(logp, "w").write(
    f"2030-01-09T05:50:00 id={rf.run_id}:extract [chile] stage=model round=1 model=claude-haiku-5-5 thinking=on "
    f"tokens_in=10000 tokens_out=2000 stop_reason=end_turn tools=[]\n"
    f"2030-01-09T05:51:00 id={rf.run_id}:compose [chile] stage=model round=1 model=claude-opus-5 thinking=on "
    f"tokens_in=1000 tokens_out=500 cache_read=2000 cache_write=0 stop_reason=end_turn tools=[]\n"
    f"2030-01-09T05:52:00 id=other:extract [chile] stage=model round=1 model=claude-opus-5 thinking=on "
    f"tokens_in=99999 tokens_out=99999 stop_reason=end_turn tools=[]\n")
rc = cost.run_cost(rf.run_id, logp)
check("cost is attributed per stage and model from the run's trace", rc["calls"] == 2
      and set(rc["by_stage"]) == {"extract", "compose"}, rc)
check("…priced with the ledger's rates", abs(rc["by_stage"]["extract"]["claude-haiku-5-5"]["usd"]
                                             - (10000 * 0.10 + 2000 * 0.50) / 1e6) < 1e-9, rc)

print("G9 retention")
old_raw = os.path.join(store.files_dir(), "raw", "old.html.gz")
new_raw = os.path.join(store.files_dir(), "raw", "new.html.gz")
os.makedirs(os.path.dirname(old_raw), exist_ok=True)
for p in (old_raw, new_raw):
    open(p, "wb").write(b"x" * 100)
os.utime(old_raw, (time.time() - 20 * 86400,) * 2)
claims_before = c.execute("SELECT COUNT(*) FROM claims").fetchone()[0]
NOTES = []
out = retention.run(conn=c, notify=lambda *a, **k: NOTES.append(a))
check("raw HTML older than 14 days is pruned; newer kept", not os.path.exists(old_raw) and os.path.exists(new_raw))
check("claims (kept forever) are untouched", c.execute("SELECT COUNT(*) FROM claims").fetchone()[0] == claims_before)
check("a size sample is recorded", c.execute("SELECT COUNT(*) FROM store_sizes").fetchone()[0] == 1)
old_cap = store.CAP_BYTES
store.CAP_BYTES = 50
retention.run(conn=c, notify=lambda *a, **k: NOTES.append(a))
store.CAP_BYTES = old_cap
check("over the cap: pruned and an urgent note with sizes", NOTES and "cap" in NOTES[-1][1], NOTES)
check("…and claims are still untouched", c.execute("SELECT COUNT(*) FROM claims").fetchone()[0] == claims_before)
check("health line names size and last runs", "Grounded store" in store.health_line()
      and "brief:" in store.health_line())

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
