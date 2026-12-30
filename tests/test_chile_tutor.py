"""es: — the Spanish tutor and mistake log (spec 7.10). Standalone, no pytest,
no network, no real models; the corrector is a stub; every store is temp; the
course is invented. Exits non-zero on failure."""
import asyncio
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
T = tempfile.mkdtemp(prefix="chile_tutor_")
for k, v in {"CHIP_GROUNDED_DB": "g.db", "CHIP_GROUNDED_DIR": "files", "CHIP_WORKLOG_DIR": "wl",
             "CHIP_WEBLOG_DIR": "web", "CHIP_BUFFER_DIR": "buf", "CHIP_OUTBOX_DIR": "outbox",
             "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db", "CHIP_GOOGLE_DB": "google.db"}.items():
    os.environ[k] = os.path.join(T, v)

import coordinator as c  # noqa: E402
import chip_config  # noqa: E402
from skills.chile import syllabus, tutor  # noqa: E402
from skills.grounded import runs, store  # noqa: E402
import skills.history as hist  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    if not cond:
        FAILS.append(f"{name}: {str(detail)[:300]}")


SYL = {"course": {"start": "2030-01-07", "end": "2030-01-11", "skip": [], "spanish_variety": "neutral Spanish"},
       "phases": [{"n": 1, "title": "P", "lessons": [1, 5], "strand": "s", "round": 3}],
       "lessons": [{"n": i, "topic": f"T{i}", "anchors": ["a", "b", "c"]} for i in range(1, 6)]}
syllabus.load = lambda data=None: SYL
conn = store.connect()
r = runs.start_run("chile", "build", "2030-01-06", conn=conn)
conn.execute("INSERT INTO drafts (draft_id, run_id, product, draft_json, created_at) VALUES (?,?,?,?,?)",
             ("d1", r.run_id, "chile", json.dumps({"extra": {"items": ["¿Dónde está el puerto?"], "n": 2}}),
              store.now()))
conn.execute("INSERT INTO chile_lessons (n, version, deliver_on, status, draft_id, built_at, dated) VALUES "
             "(2, 1, '2030-01-08', 'delivered', 'd1', ?, 0)", (store.now(),))
conn.commit()
SEEN = []


def stub(prompt, schema):
    SEEN.append(prompt)
    return {"corrected": "El puerto está en el norte.",
            "errors": [{"type": "ser_estar", "original": "es en el norte", "fix": "está en el norte",
                        "note": "location takes estar"},
                       {"type": "made_up_type", "original": "x", "fix": "y", "note": ""}]}

out = tutor.handle("El puerto es en el norte.", conn=conn, json_call=stub)
check("the answer is checked against the latest delivered lesson's questions",
      "¿Dónde está el puerto?" in SEEN[0] and out.startswith("Lesson 2"), out)
check("the reply shows the correction and each fix with its type", "está en el norte" in out and "ser/estar" in out,
      out)
rows = conn.execute("SELECT n, round, type FROM chile_learner_errors").fetchall()
check("errors are logged with lesson and round; unknown types are dropped by code",
      [tuple(x) for x in rows] == [(2, 3, "ser_estar")], [tuple(x) for x in rows])
check("the 3 most frequent recent types feed the next Spanish drill", tutor.top_errors(conn) == ["ser_estar"])
check("the Spanish prompt has a drill-target slot",
      "{top_errors}" in open(os.path.join(os.path.dirname(HERE), "skills", "chile", "prompts", "chile_spanish.md")).read())

print("es: through the worker")
OUT = []


async def raw(session, text, target):
    OUT.append(text); return True


async def nothing(*a, **k):
    return None
c._send_signal_raw = raw
c.send_reaction = nothing; c.send_typing = nothing; c.maybe_extract_facts = nothing
c.taxonomy.enqueue_work = lambda *a, **k: None
hist.log_turn = lambda *a, **k: None
hist.maybe_summarize = lambda *a, **k: False
tutor.correct = lambda answer, lesson, variety, json_call=None: stub("", {})
c.get_rag_context = lambda *a, **k: ("", [], [])
ADMIN = chip_config.ADMIN_PHONE
CHILD = next(p for p, u in chip_config.USERS_FULL.items() if u.get("tier") != "admin")


async def turn(sender, text):
    OUT.clear()
    w = asyncio.create_task(c.worker(None))
    await c.message_queue.put({"sender": sender, "text": text, "ts": "1", "origin": "signal"})
    await asyncio.sleep(0.02); await c.message_queue.join(); w.cancel()
    return list(OUT)

msgs = asyncio.run(turn(ADMIN, "es: El puerto es en el norte."))
check("an admin's es: reply comes back corrected", msgs and "está en el norte" in msgs[-1], msgs)
msgs = asyncio.run(turn(CHILD, "es: hola"))
check("es: is admin-only", msgs and "Admin only" in msgs[-1], msgs)

if FAILS:
    print("\nFAILED:\n  " + "\n  ".join(FAILS)); sys.exit(1)
print("\nall checks passed")
