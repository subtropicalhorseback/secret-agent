"""
skills/grounded/cost.py — tokens and dollars per run, stage and model (5.7)
==========================================================================
Every model call logs through call_logger under the trace "<run_id>:<stage>"
(runs.stage sets it), priced with usage_tracker.PRICING (per million
tokens; cache writes 1.25x, cache reads 0.1x, as the ledger bills them).
"""
import os
import re

_LINE = re.compile(r"id=(?P<trace>\S+) \[[^\]]*\] stage=model .*?model=(?P<model>\S+) .*?"
                   r"tokens_in=(?P<tin>\d+) tokens_out=(?P<tout>\d+)"
                   r"(?: cache_read=(?P<cr>\d+) cache_write=(?P<cw>\d+))?")


def log_path():
    from chip_config import WORKSPACE
    return os.getenv("CHIP_CALL_LOG") or f"{WORKSPACE}/coordinator.log"


def run_cost(run_id, path=None):
    from skills.usage_tracker import PRICING
    out = {"total_usd": 0.0, "calls": 0, "by_stage": {}}
    try:
        f = open(path or log_path(), errors="replace")
    except OSError:
        return out
    prefix = f"id={run_id}:"
    with f:
        for line in f:
            if prefix not in line:
                continue
            m = _LINE.search(line)
            if not m or not m.group("trace").startswith(f"{run_id}:"):
                continue
            stage = m.group("trace").split(":", 1)[1]
            model = m.group("model")
            tin, tout = int(m.group("tin")), int(m.group("tout"))
            billed_in = tin + 1.25 * int(m.group("cw") or 0) + 0.1 * int(m.group("cr") or 0)
            p = PRICING.get(model, {"input": 0.0, "output": 0.0})
            usd = (billed_in * p["input"] + tout * p["output"]) / 1e6
            slot = out["by_stage"].setdefault(stage, {}).setdefault(model, {"in": 0, "out": 0, "usd": 0.0, "calls": 0})
            slot["in"] += int(billed_in); slot["out"] += tout; slot["usd"] += usd; slot["calls"] += 1
            out["total_usd"] += usd; out["calls"] += 1
    return out


def summary(run_id, path=None):
    c = run_cost(run_id, path)
    if not c["calls"]:
        return "no model calls logged"
    parts = []
    for stage, models in sorted(c["by_stage"].items()):
        s = sum(v["usd"] for v in models.values())
        parts.append(f"{stage} ${s:.3f}")
    return f"${c['total_usd']:.3f} over {c['calls']} calls ({'; '.join(parts)})"
