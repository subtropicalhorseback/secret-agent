"""
skills/grounded/runs.py — one run of a product, stage by stage (spec 5.2)
=========================================================================
start_run() exits noop when the same product/kind/date already finished
successfully, and resumes a run whose process is gone at its first stage that
isn't done. stage() writes run_steps, sets the call_logger trace to
"<run_id>:<stage>" (cost is attributed from it), and measures wall time. A
stage that runs out of time keeps what it finished and is marked partial; it
never fails the run, and nothing partial skips a validator. At run end,
documents still 'collected' are marked expired (their URLs stay, so they are
never re-fetched as new).
"""
import hashlib
import json
import os
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime

from skills.grounded import store

SUCCESS = ("delivered", "delivered_partial", "built", "shadow", "staged")


def _pid_alive(pid):
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


def _code_sha():
    try:
        return subprocess.check_output(["git", "-C", store.WORKSPACE, "rev-parse", "--short", "HEAD"],
                                       stderr=subprocess.DEVNULL, timeout=5).decode().strip()
    except Exception:
        return None


def file_hashes(paths):
    out = {}
    for p in paths:
        try:
            out[os.path.basename(p)] = hashlib.sha256(open(p, "rb").read()).hexdigest()[:16]
        except OSError:
            out[os.path.basename(p)] = None
    return out


class StageTimeout(Exception):
    pass


class Stage:
    def __init__(self, run, name, budget_s):
        self.run, self.name = run, name
        self.deadline = time.time() + budget_s if budget_s else None
        self.counts = {}
        self.partial = False

    def time_left(self):
        return float("inf") if self.deadline is None else self.deadline - time.time()

    def expired(self):
        if self.deadline is not None and time.time() >= self.deadline:
            self.partial = True
            return True
        return False

    def count(self, key, n=1):
        self.counts[key] = self.counts.get(key, 0) + n


class Run:
    def __init__(self, row, conn, noop=False):
        self.conn, self.noop = conn, noop
        self.run_id = row["run_id"] if row else None
        self.product = row["product"] if row else None
        self.kind = row["kind"] if row else None
        self.run_date = row["run_date"] if row else None

    def done(self, stage):
        r = self.conn.execute("SELECT status FROM run_steps WHERE run_id=? AND stage=?",
                              (self.run_id, stage)).fetchone()
        return bool(r and r["status"] in ("done", "partial", "skipped"))

    @contextmanager
    def stage(self, name, budget_s=None):
        st = Stage(self, name, budget_s)
        self.conn.execute("INSERT OR REPLACE INTO run_steps (run_id, stage, status, started_at) "
                          "VALUES (?,?,?,?)", (self.run_id, name, "running", store.now()))
        self.conn.commit()
        try:
            from skills import call_logger
            call_logger.set_trace(f"{self.run_id}:{name}", self.product)
        except Exception:
            pass
        try:
            yield st
        except Exception as e:
            self.conn.execute("UPDATE run_steps SET status='failed', finished_at=?, counts_json=?, error=? "
                              "WHERE run_id=? AND stage=?",
                              (store.now(), json.dumps(st.counts), f"{type(e).__name__}: {e}"[:500],
                               self.run_id, name))
            self.conn.commit()
            raise
        status = "partial" if st.partial else "done"
        self.conn.execute("UPDATE run_steps SET status=?, finished_at=?, counts_json=? WHERE run_id=? AND stage=?",
                          (status, store.now(), json.dumps(st.counts), self.run_id, name))
        self.conn.commit()

    def skip(self, name, why=""):
        self.conn.execute("INSERT OR REPLACE INTO run_steps (run_id, stage, status, started_at, finished_at, error) "
                          "VALUES (?,?,?,?,?,?)", (self.run_id, name, "skipped", store.now(), store.now(), why))
        self.conn.commit()

    def note(self, text):
        r = self.conn.execute("SELECT notes FROM runs WHERE run_id=?", (self.run_id,)).fetchone()
        notes = ((r["notes"] or "") + "\n" if r and r["notes"] else "") + str(text)
        self.conn.execute("UPDATE runs SET notes=? WHERE run_id=?", (notes[-4000:], self.run_id))
        self.conn.commit()

    def finish(self, status, notes=None):
        self.conn.execute("UPDATE documents SET status='expired' WHERE run_id=? AND status='collected'",
                          (self.run_id,))
        self.conn.execute("UPDATE runs SET status=?, finished_at=? WHERE run_id=?",
                          (status, store.now(), self.run_id))
        self.conn.commit()
        if notes:
            self.note(notes)
        return status


def start_run(product, kind, run_date, force=False, config=None, prompts=(), models=None, conn=None):
    """Returns a Run. run.noop is True when this product/kind/date already
    finished successfully (and force is False)."""
    c = conn or store.connect()
    run_date = str(run_date)
    rows = c.execute("SELECT * FROM runs WHERE product=? AND kind=? AND run_date=? ORDER BY started_at DESC",
                     (product, kind, run_date)).fetchall()
    if not force:
        for r in rows:
            if r["status"] in SUCCESS:
                return Run(r, c, noop=True)
        for r in rows:
            if r["status"] == "running" and not _pid_alive(r["pid"]):
                c.execute("UPDATE runs SET pid=?, notes=coalesce(notes,'') || ? WHERE run_id=?",
                          (os.getpid(), f"\nresumed {store.now()}", r["run_id"]))
                c.commit()
                return Run(r, c)
            if r["status"] == "running" and _pid_alive(r["pid"]) and r["pid"] != os.getpid():
                raise RuntimeError(f"run {r['run_id']} is already running (pid {r['pid']})")
    import uuid
    run_id = f"{product}-{kind}-{run_date}-{datetime.now():%H%M%S}-{uuid.uuid4().hex[:6]}"
    c.execute("INSERT INTO runs (run_id, product, run_date, kind, started_at, status, code_sha, config_hash, "
              "prompts_json, models_json, pid) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              (run_id, product, run_date, kind, store.now(), "running", _code_sha(),
               store.sha256_text(json.dumps(config or {}, sort_keys=True, default=str))[:16],
               json.dumps(file_hashes(prompts)), json.dumps(models or {}), os.getpid()))
    c.commit()
    return Run(c.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone(), c)
