"""
usage_tracker.py — Chip API Usage Tracker
==========================================
Tracks token usage per model. Called by coordinator after every cloud API call.

Usage:
  !usage            current month
  !usage YYYY-MM    specific month
  !usage -v         verbose breakdown by model

Output: single clean summary. No duplication.
log_usage() is called by coordinator — import and use directly.
"""

import os
import sqlite3
import asyncio
from datetime import datetime
from dotenv import load_dotenv

import os as _os, sys as _sys
_cc = _os.path.dirname(_os.path.abspath(__file__))
while _cc != "/" and not _os.path.exists(_os.path.join(_cc, "chip_config.py")):
    _cc = _os.path.dirname(_cc)
if _cc not in _sys.path:
    _sys.path.insert(0, _cc)
from chip_config import WORKSPACE
load_dotenv(f"{WORKSPACE}/.env")

USAGE_DB = f"{WORKSPACE}/data/memory/usage_log.db"

from skills.registry import register

# Pricing per 1M tokens (input / output) — update as models change
PRICING = {
    # Anthropic
    "claude-sonnet-4-6": {"input": 3.00,  "output": 15.00, "provider": "anthropic"},
    "claude-sonnet-5": {"input": 3.00,   "output": 15.00, "provider": "anthropic"},  # intro $2/$10 expired 2026-08-31
    "claude-opus-5":   {"input": 5.00,   "output": 25.00, "provider": "anthropic"},
    "claude-opus-5-5": {"input": 4.00,   "output": 20.00, "provider": "anthropic"},  # 29 Nov 2026
    "claude-sonnet-5-5": {"input": 3.00, "output": 15.00, "provider": "anthropic"},  # docs list $2/$10; kept at Sonnet 5's ledger rate until a bill confirms
    "claude-fable-5-2": {"input": 8.00,  "output": 40.00, "provider": "anthropic"},
    "claude-fable-5":  {"input": 10.00,  "output": 50.00, "provider": "anthropic"},
    "claude-opus-4-6":   {"input": 5.00,  "output": 25.00, "provider": "anthropic"},
    "claude-haiku-4-5":  {"input": 0.80,  "output": 4.00,  "provider": "anthropic"},
    "claude-haiku-5-5":  {"input": 0.10,  "output": 0.50,  "provider": "anthropic"},  # prompts ≤100K tokens (grounded docs, K12)
    # Gemini 4 family (21 Dec 2026, Google's pricing page; thinking tokens are billed as output)
    "gemini-helium":     {"input": 1.50,  "output": 7.50,  "provider": "gemini"},
    "gemini-4-neon":     {"input": 3.00,  "output": 15.00, "provider": "gemini"},
    "gemini-4-carbon":   {"input": 4.00,  "output": 20.00, "provider": "gemini"},
    # Older Gemini (kept so past usage rows still price)
    "gemini-2.5-flash":  {"input": 0.30,  "output": 2.50,  "provider": "gemini"},
    "gemini-2.5-pro":    {"input": 1.25,  "output": 10.00, "provider": "gemini"},
    "gemini-3-flash":    {"input": 0.50,  "output": 3.00,  "provider": "gemini"},
    "gemini-3.5-flash":  {"input": 0.75,  "output": 3.75,  "provider": "gemini"},
    "gemini-3.5-flash-lite": {"input": 0.30, "output": 2.50, "provider": "gemini"},
    "gemini-3.1-pro":    {"input": 1.25,  "output": 10.00, "provider": "gemini"},
}

# ─── DB ───────────────────────────────────────────────────────────────────────

def ensure_db():
    os.makedirs(os.path.dirname(USAGE_DB), exist_ok=True)
    conn = sqlite3.connect(USAGE_DB)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS usage_log (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            ts            TEXT,
            model         TEXT,
            provider      TEXT,
            input_tokens  INTEGER,
            output_tokens INTEGER,
            sender        TEXT
        )
    """)
    conn.commit()
    conn.close()

# ─── Log (called by coordinator after every API call) ─────────────────────────

def log_usage(model, input_tokens, output_tokens, sender=""):
    """
    Call this after every cloud API response.
    Provider is inferred from model name.
    """
    try:
        ensure_db()
        p        = PRICING.get(model, {})
        provider = p.get("provider", "gemini" if "gemini" in model else "anthropic")
        conn     = sqlite3.connect(USAGE_DB)
        conn.execute(
            "INSERT INTO usage_log (ts, model, provider, input_tokens, output_tokens, sender) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (datetime.now().isoformat(), model, provider, input_tokens, output_tokens, sender)
        )
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"Usage log error: {e}")

# ─── Report ───────────────────────────────────────────────────────────────────

def get_usage_breakdown(period="today"):
    """Per-model and per-user spend for 'today', 'month', or 'YYYY-MM'.
    This is what Chip's get_usage_report tool returns (19 Nov 2026) — the
    old report hid the per-model lines the models needed to answer
    'what did Opus cost me this week'."""
    now = datetime.now()
    if period == "today":
        prefix, label = now.strftime("%Y-%m-%d"), f"today ({now:%b %-d})"
    elif period == "month":
        prefix, label = now.strftime("%Y-%m"), now.strftime("%B %Y")
    else:
        prefix, label = period, period

    ensure_db()
    conn = sqlite3.connect(USAGE_DB)
    by_model = conn.execute(
        "SELECT model, COUNT(*), SUM(input_tokens), SUM(output_tokens) "
        "FROM usage_log WHERE ts LIKE ? GROUP BY model "
        "ORDER BY SUM(input_tokens+output_tokens) DESC",
        (f"{prefix}%",)).fetchall()
    by_user = conn.execute(
        "SELECT sender, model, SUM(input_tokens), SUM(output_tokens) "
        "FROM usage_log WHERE ts LIKE ? GROUP BY sender, model",
        (f"{prefix}%",)).fetchall()
    conn.close()
    if not by_model:
        return f"No usage recorded for {label}."

    def _cost(model, inp, out):
        p = PRICING.get(model, {"input": 0, "output": 0})
        return (inp or 0) / 1e6 * p["input"] + (out or 0) / 1e6 * p["output"]

    lines, total = [f"API usage — {label}", "", "BY MODEL:"], 0.0
    for model, calls, inp, out in by_model:
        c = _cost(model, inp, out)
        total += c
        lines.append(f"  {model}: {calls} calls · "
                     f"{(inp or 0)/1000:.1f}k in / {(out or 0)/1000:.1f}k out · ${c:.3f}")
    lines.append(f"  TOTAL: ${total:.3f}")

    # sender column holds names (trace label) or phones depending on path
    user_costs = {}
    for sender, model, inp, out in by_user:
        from chip_config import name_by_phone
        key = (name_by_phone(sender) or sender or "system").lower()
        user_costs[key] = user_costs.get(key, 0.0) + _cost(model, inp, out)
    lines.append("")
    lines.append("BY USER: " + "  ".join(
        f"{u}: ${c:.3f}" for u, c in
        sorted(user_costs.items(), key=lambda x: -x[1])))
    return "\n".join(lines)


def get_monthly_report(year=None, month=None, verbose=False):
    now    = datetime.now()
    year   = year or now.year
    month  = month or now.month
    prefix = f"{year}-{month:02d}"

    ensure_db()
    conn = sqlite3.connect(USAGE_DB)
    rows = conn.execute("""
        SELECT model, provider, SUM(input_tokens), SUM(output_tokens), COUNT(*)
        FROM usage_log WHERE ts LIKE ?
        GROUP BY model ORDER BY SUM(input_tokens + output_tokens) DESC
    """, (f"{prefix}%",)).fetchall()
    conn.close()

    if not rows:
        return f"No usage recorded for {prefix}."

    # Aggregate by provider
    totals = {"anthropic": {"cost": 0.0, "tokens": 0, "calls": 0},
              "gemini":    {"cost": 0.0, "tokens": 0, "calls": 0}}
    model_lines = []

    for model, provider, inp, out, calls in rows:
        inp      = inp or 0
        out      = out or 0
        p        = PRICING.get(model, {"input": 0, "output": 0})
        cost     = (inp / 1_000_000 * p["input"]) + (out / 1_000_000 * p["output"])
        bucket   = provider if provider in totals else "gemini"
        totals[bucket]["cost"]   += cost
        totals[bucket]["tokens"] += inp + out
        totals[bucket]["calls"]  += calls
        model_lines.append(
            f"  {model}: {calls} calls · {(inp+out):,} tok · ${cost:.4f}"
        )

    total_cost  = totals["anthropic"]["cost"] + totals["gemini"]["cost"]
    total_calls = totals["anthropic"]["calls"] + totals["gemini"]["calls"]

    # Single clean summary — no duplication
    lines = [
        f"{prefix}  {total_calls} calls  ${total_cost:.4f} est.",
        f"  Claude:  {totals['anthropic']['calls']} calls · "
        f"{totals['anthropic']['tokens']:,} tok · ${totals['anthropic']['cost']:.4f}",
        f"  Gemini:  {totals['gemini']['calls']} calls · "
        f"{totals['gemini']['tokens']:,} tok · ${totals['gemini']['cost']:.4f}",
    ]
    # Heal and build runs (Claude Code sessions) are billed outside the call
    # log above, so they are counted here, once, from the fix index (spec D.7).
    try:
        from skills import fix_index
        heal_cost, heal_runs = fix_index.spend_since(f"{prefix}-01T00:00:00")
        if heal_runs:
            lines.append(f"  Heals:   {heal_runs} run(s) · ${heal_cost:.2f} "
                         f"(Claude Code sessions, not in the totals above)")
    except Exception:
        pass

    if verbose:
        lines.append("")
        lines.append("By model:")
        lines.extend(model_lines)

    return "\n".join(lines)

# ─── Scheduled weekly report (Friday 0900 local) ──────────────────────────────

async def weekly_report_task(session):
    """Background task — started in coordinator main()."""
    from coordinator import send_signal, USERS
    print("📊 Weekly usage reporter online.")
    while True:
        now    = datetime.now()          # this machine's own zone
        # Next Friday 09:00
        days_ahead = (4 - now.weekday()) % 7 or 7  # 4 = Friday
        # Date arithmetic, not replace(day=…): when next Friday fell in the
        # next month, replace() put the target in the PAST, the sleep returned
        # at once, and the loop resent the report with no wait at all — every
        # admin, as fast as Signal would take it (found 20 Nov 2026, would
        # first have fired 27 Nov). The floor below makes a past target
        # impossible whatever the arithmetic does.
        from datetime import timedelta as _td
        target = (now + _td(days=days_ahead)).replace(
            hour=9, minute=0, second=0, microsecond=0)
        wait   = max((target - now).total_seconds(), 3600)
        await asyncio.sleep(wait)
        report = get_monthly_report(verbose=False)
        for phone, info in USERS.items():
            if info["tier"] == "admin":
                await send_signal(session, f"[Chip] Weekly usage:\n{report}",
                                  recipient=phone, kind="scheduled")

# ─── Handler ──────────────────────────────────────────────────────────────────

@register("usage", help="API usage: !usage [YYYY-MM] [-v]")
async def handle_usage(session, sender, clean_text, rag_context, history):
    verbose = "-v" in (clean_text or "")
    text    = (clean_text or "").replace("-v", "").strip()

    year, month = None, None
    if text:
        try:
            parts = text.split("-")
            year  = int(parts[0])
            month = int(parts[1]) if len(parts) > 1 else None
        except Exception:
            pass

    loop   = asyncio.get_event_loop()
    report = await loop.run_in_executor(None, get_monthly_report, year, month, verbose)
    return report, False
