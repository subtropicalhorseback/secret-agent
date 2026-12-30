"""tests/test_project_model.py — the cattle-options project model (skills/project_model.py, FIX-0019).

Standalone (no pytest); every store is a temp copy built here, never the real books or herd book:
  * a fixed seed reproduces the same P50 NPVs (and another seed moves them)
  * the PDF carries one embedded image per chart
  * pending / missing register rows and an absent herd book or books fall back to ASSUMED without crashing
  * a booked equipment row with a cost is picked up automatically
  * the run never writes to the books or the herd book
  * the tool: contract for the skill loader, PDF sent through the (stubbed) Signal file path and indexed
"""
import asyncio
import hashlib
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["CHIP_BOOKS_CONFIG"] = os.path.join(ROOT, "config", "books.example.yaml")
T = tempfile.mkdtemp(prefix="pm_test_")
for k, v in (("CHIP_WORKLOG_DIR", "worklog"), ("CHIP_WEBLOG_DIR", "weblog"), ("CHIP_WEB_DB", "web.db"),
             ("CHIP_WORK_DB", "work.db"), ("CHIP_BUFFER_DIR", "buffer"), ("CHIP_RECEIPTS_DB", "receipts.db"),
             ("CHIP_HERD_DB", "herd.db"), ("CHIP_PROJECT_MODEL_CONFIG", "pm/inputs.yaml"),
             ("CHIP_TRACE_LOG", "trace.log"), ("CHIP_VAULT_DB", "vault.db")):
    os.environ[k] = os.path.join(T, v)

from skills import books as B  # noqa: E402
from skills import project_model as P  # noqa: E402
from skills.herd import store  # noqa: E402

FAIL = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        FAIL.append(what)


def seed_books(path, tractor_cost=None):
    c = B.connect(path)
    rows = [(2030, 1, "Heifers #41, #42 (seller A, 3/1/30)", 1500, 560000, None, None, "booked"),
            (2030, 2, "Heifer #43 (seller A, 5/1/30)", 1500, 280000, None, None, "booked"),
            (2030, 3, "Bull Y9, from seller B", 1500, 250000, None, None, "booked"),
            (2030, 4, "Livestock scale", 1700, 600000, "2030-10-20", 7.0, "booked"),
            (2030, 5, "Fence energizer", 1600, 100000, "2029-08-01", 15.0, "booked"),
            (2030, 6, "Old trailer", 1710, 300000, "2029-06-01", 7.0, "booked"),
            (2030, 100, "Baler", None, tractor_cost, "2030-11-01" if tractor_cost else None,
             7.0 if tractor_cost else None, "booked" if tractor_cost else "pending")]
    for i, r in enumerate(rows):
        c.execute("INSERT INTO ledger_assets (book,pos,name,acct,cost,in_service,life_years,status,source,source_id)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?)", r + ("test", f"r{i}"))
    c.execute("UPDATE ledger_assets SET disposed='2030-06-30' WHERE pos=6")
    c.commit()
    c.close()


def seed_herd(path):
    c = store.connect(path)
    now = "2030-12-01T00:00:00"
    for tag, sex, birth in (("41", "heifer", "2029-08"), ("42", "heifer", "2029-09"), ("43", "heifer", "2030-03"),
                            ("44", "heifer", "2029-10"),      # no register row, no journal: basis ASSUMED
                            ("Y9", "bull", "2030-04-01"), ("Y8", "bull", "2030-06"), ("5", "steer", "2029-08")):
        c.execute("INSERT INTO animals (tag,species,breed,sex,birth,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                  (tag, "cattle", "test breed", sex, birth, now, now))
    c.commit()
    c.close()


def digest(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


seed_books(os.environ["CHIP_RECEIPTS_DB"])
seed_herd(os.environ["CHIP_HERD_DB"])
before = (digest(os.environ["CHIP_RECEIPTS_DB"]), digest(os.environ["CHIP_HERD_DB"]))

# 1. deterministic: same seed, same P50s; another seed moves them
cfg = P.load_config({"iterations": 600})
ctx = P.gather(cfg)
s1 = P.stats(P.run_model(cfg, ctx, seed=7))
s2 = P.stats(P.run_model(cfg, ctx, seed=7))
s3 = P.stats(P.run_model(cfg, ctx, seed=8))
check(all(s1[k]["p50"] == s2[k]["p50"] and s1[k]["tax_p50"] == s2[k]["tax_p50"] for k in P.OPTION_KEYS),
      "same seed reproduces every option's P50 NPV")
check(any(s1[k]["p50"] != s3[k]["p50"] for k in P.OPTION_KEYS), "a different seed gives different P50s")
check(all(abs(s1["_h2h"][(a, b)] + s1["_h2h"][(b, a)] - 1) < 0.02 for (a, b) in s1["_h2h"]),
      "head-to-head probabilities are complementary")
check(os.path.exists(os.environ["CHIP_PROJECT_MODEL_CONFIG"]), "a data-side inputs template is written on first run")

# 2. roles from the herd book; real register vs ASSUMED gaps
roles = {a["tag"]: a["role"] for a in ctx["animals"]}
check(roles.get("Y9") == "herd_sire" and roles.get("Y8") == "extra_bull" and roles.get("5") == "keep"
      and roles.get("41") == "breeder", f"roles read from the herd book ({roles})")
eq = ctx["equipment"]
check(eq["scale"]["source"] == "register" and eq["scale"]["cost"] == 6000.0, "a booked scale row is real data")
check(eq["baler"]["source"].startswith("ASSUMED") and "pending" in eq["baler"]["source"],
      "a pending baler row falls back to ASSUMED")
check(eq["barn"]["source"].startswith("ASSUMED"), "a missing barn row falls back to ASSUMED")
check(abs(sum(e["cost"] for e in eq.values()) - cfg["equipment"]["package_total"]) < 1,
      "ASSUMED items fill the package total less the booked items")
check(ctx["note"]["source"].startswith("ASSUMED") and ctx["note"]["principal"] > 0, "note terms ASSUMED from the items")
check(ctx["basis"].get("41", {}).get("source") == "register" and abs(ctx["basis"]["41"]["cost"] - 2800) < 0.01,
      "a shared register row is split across its tags")
check(any("44" in g and "ASSUMED" in g for g in ctx["gaps"]), "a breeder with no register row is listed as a gap")
dep = P.common_ranch(P.draw_inputs(cfg, 5, __import__("numpy").random.default_rng(1)), cfg, ctx)["depr"]
check((dep >= 0).all(), "a disposed asset never gives negative depreciation")

# 3. a booked baler with a cost is picked up without code changes
seed_books(os.path.join(T, "books2.db"), tractor_cost=7000000)
os.environ["CHIP_RECEIPTS_DB"] = os.path.join(T, "books2.db")
ctx2 = P.gather(P.load_config())
check(ctx2["equipment"]["baler"]["source"] == "register" and ctx2["equipment"]["baler"]["cost"] == 70000.0,
      "a booked baler row replaces the ASSUMED figure")
os.environ["CHIP_RECEIPTS_DB"] = os.path.join(T, "receipts.db")

# 4. no books and no herd book: runs, says so
os.environ["CHIP_RECEIPTS_DB"] = os.path.join(T, "absent.db")
os.environ["CHIP_HERD_DB"] = os.path.join(T, "absent_herd.db")
try:
    out0 = P.run({"iterations": 200}, pdf=False)
    ok = all(k in out0["stats"] for k in P.OPTION_KEYS)
    check(ok and any("not available" in g for g in out0["ctx"]["gaps"]), "absent books and herd book: ASSUMED, no crash")
except Exception as e:
    check(False, f"absent stores crashed: {type(e).__name__}: {e}")
os.environ["CHIP_RECEIPTS_DB"] = os.path.join(T, "receipts.db")
os.environ["CHIP_HERD_DB"] = os.path.join(T, "herd.db")
check(not os.path.exists(os.path.join(T, "absent.db")), "an absent books file is not created")

# 5. the PDF: one embedded image per chart; the tool sends it and indexes text only
from skills import documents  # noqa: E402
documents.DOC_DIR = os.path.join(T, "documents")
sent, indexed = [], []


async def fake_send(session, path, caption, sender):
    sent.append((path, caption, sender))
    return True


def fake_ingest(path, title, content, domain):
    indexed.append((path, content, domain))
    return True


P.SEND_FILE, P.INGEST = fake_send, fake_ingest
check(any(t["name"] == "run_project_model" for t in P.CHIP_TOOLS) and asyncio.iscoroutinefunction(P.chip_tool),
      "the skill declares run_project_model and an async chip_tool")
from skills import skill_loader  # noqa: E402
check("project_model" in skill_loader.candidates(), "the skill loader finds the skill")
r = asyncio.run(P.chip_tool("run_project_model", {"overrides": {"iterations": 400, "seed": 3}},
                            sender="+10000000000", tier="admin", session=None))
check(r.startswith("Sent the PDF") and len(sent) == 1, f"PDF delivered through the Signal file path ({r[:80]})")
if sent:
    path = sent[0][0]
    n_img = P.image_count(path)
    expected = 4 + len(P.OPTION_KEYS)
    check(path.startswith(documents.DOC_DIR) and n_img == expected, f"PDF has {n_img} images, expected {expected}")
check(indexed and "base64" not in indexed[0][1] and indexed[0][2] == "ranch", "vault gets the text, not the images")
r2 = asyncio.run(P.chip_tool("run_project_model", {"deliver": "text", "overrides": {"iterations": 200}},
                             sender="+10000000000", tier="admin", session=None))
check("NPV P50" in r2 and len(sent) == 1, "deliver text: summary only, nothing sent")

after = (digest(os.environ["CHIP_RECEIPTS_DB"]), digest(os.environ["CHIP_HERD_DB"]))
check(before == after, "the books and herd book are unchanged (read-only)")

print(f"\n{len(FAIL)} failure(s)" if FAIL else "\nall passed")
sys.exit(1 if FAIL else 0)
