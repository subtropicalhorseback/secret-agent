"""
skills/llm.py — the single cloud-LLM client for the whole codebase
===================================================================
Written 19 Nov 2026 during the premier-model upgrade. Before this, five files
each carried their own claude_sync/gemini wrapper with its own retry, auth and
logging — which is how the audit's H5 (untracked spend) and the stale Opus 4.6
references happened. Every model migration was a patch script across 27 call
sites; now it's an edit to the constants below.

Model policy (19 Nov 2026):
  - Claude surfaces run Opus 5.5 (29 Nov 2026; was Opus 5), effort HIGH —
    set explicitly (Opus 5.5 defaults to medium); research runs XHIGH.
  - Fable 5.2 is the adjudicator/advisor everywhere, default effort XHIGH:
    pipelines call it directly for arbitration steps; chat attaches it as a
    server-side advisor tool so Opus consults it mid-turn when stuck.
  - Gemini surfaces run 3.5 Flash (3.5 Flash-Lite for cheap classification).

API notes that bit us or will (verified live on this Pi, SDK 0.97.0):
  - Opus 5 / Fable 5: budget_tokens and temperature/top_p/top_k are REMOVED
    (400 if sent). Effort lives in output_config.
  - Fable 5: thinking is always on — omit the thinking param entirely.
    {"type": "disabled"} is a 400.
  - Advisor tool is beta "advisor-tool-2026-03-01"; Opus5→Fable5 is a valid
    pairing. The Fable advisor's output comes back ENCRYPTED
    (advisor_redacted_result) — replay it, never try to read it.
  - max_tokens exhaustion with adaptive thinking can eat the whole budget and
    return zero text (the Patch D failure). claude_sync retries once at double
    cap — this closes audit gap M4 for every caller at once.
"""
import os
import asyncio
import json
import requests

import skills.call_logger as call_logger

import os as _os, sys as _sys
_cc = _os.path.dirname(_os.path.abspath(__file__))
while _cc != "/" and not _os.path.exists(_os.path.join(_cc, "chip_config.py")):
    _cc = _os.path.dirname(_cc)
if _cc not in _sys.path:
    _sys.path.insert(0, _cc)
from chip_config import WORKSPACE
def _load_env():
    """Coordinator loads dotenv; cron/standalone callers may not."""
    if os.getenv("ANTHROPIC_API_KEY") and os.getenv("GEMINI_API_KEY"):
        return
    try:
        for line in open(f"{WORKSPACE}/.env"):
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.strip().split("=", 1)
                os.environ.setdefault(k, v.strip().strip('"').strip("'"))
    except Exception:
        pass


_load_env()

# ─── Model constants — THE place model strings live ──────────────────────────
# 29 Nov 2026: current generation — cheaper and newer.
# Rollback is one line each: claude-opus-5 / claude-fable-5 / claude-sonnet-5.
OPUS   = "claude-opus-5-5"     # $4/$20 per MTok, cache reads $0.20 (was Opus 5, $5/$25)
FABLE  = "claude-fable-5-2"    # $8/$40 (was Fable 5, $10/$50); advisor to Opus 5.5 is a valid pairing
SONNET = "claude-sonnet-5-5"   # thinking can't be 'disabled' — use {"type": "between_tools"}
HAIKU  = "claude-haiku-5-5"   # pipeline extract/tag/feature calls (grounded docs; K1 checked 24 Nov 2026)
# Gemini (21 Dec 2026): every Gemini path runs Helium, except the second admin's
# day-to-day conversation, which runs Neon. Rough mapping: Helium ~ Sonnet,
# Neon ~ Opus, Carbon ~ Fable. gemini-3.5-flash had already been retired by
# Google (its calls were routed to gemini-3.6-flash). GFLASH / GLITE stay as
# aliases so every existing caller follows without a rename.
GHELIUM = "gemini-helium"      # $1.50/$7.50 per MTok (thinking billed as output)
GNEON   = "gemini-4-neon"      # $3/$15 — the second admin's conversation only
GFLASH  = GHELIUM
GLITE   = GHELIUM
REFUSAL_FALLBACK = SONNET

# Per-surface model overrides. The browse agent loop (skills/browse.py) runs
# mechanical navigation steps — click ref N, read, scroll, type — and re-sends
# its whole transcript every step, so it is the most input-token-hungry surface
# in the codebase and the least capability-sensitive. It runs on Sonnet; the
# user-facing finish() deliverable is generated separately on OPUS. Change the
# loop model HERE, not inside browse.py.
BROWSE_LOOP_MODEL = SONNET

DEFAULT_EFFORT = "high"    # house default per the admin, 19 Nov 2026
FABLE_EFFORT   = "xhigh"   # Fable always runs hotter
MAX_TOKENS     = 16000
ADVISOR_BETA   = "advisor-tool-2026-03-01"

EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")


def advisor_tool(max_uses=2, max_tokens=3000):
    """Fable-5 advisor tool definition — attach to any Opus executor call."""
    return {
        "type": "advisor_20260301", "name": "advisor", "model": FABLE,
        "max_uses": max_uses, "max_tokens": max_tokens,
        "caching": {"type": "ephemeral", "ttl": "5m"},
    }


# ─── Claude ───────────────────────────────────────────────────────────────────

class LLMSchemaError(Exception):
    """A structured-output call came back refused, empty, or unparseable."""


def _has_citations(messages):
    for m in messages or []:
        content = m.get("content") if isinstance(m, dict) else None
        if isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and (b.get("citations") or {}).get("enabled"):
                    return True
    return False


def for_other_model(messages):
    """The conversation as another model may receive it: thinking blocks are
    tied to the model that wrote them (Opus 5.5 / Fable 5.2), and advisor turns
    need the advisor tool, which a fallback call doesn't carry — both dropped.
    An assistant turn left empty becomes a short text so roles still alternate."""
    drop = {"thinking", "redacted_thinking", "advisor_tool_result"}
    out = []
    for m in messages or []:
        content = m.get("content")
        if m.get("role") != "assistant" or not isinstance(content, list):
            out.append(m)
            continue
        kept = []
        for b in content:
            t = getattr(b, "type", None) or (b.get("type") if isinstance(b, dict) else None)
            name = getattr(b, "name", None) or (b.get("name") if isinstance(b, dict) else None)
            if t in drop or (t == "server_tool_use" and name == "advisor"):
                continue
            kept.append(b)
        out.append(dict(m, content=kept or [{"type": "text", "text": "(continuing)"}]))
    return out


def _log_refusal(resp, model, messages, system):
    """Record what a refusal looked like (29 Nov 2026: Opus declined six harmless
    turns in a few days and nothing was kept
    to find the pattern). The API's own category/explanation, the last user text
    (short), and which context blocks were present; never the full prompt."""
    try:
        import json as _json
        from datetime import datetime as _dt
        det = getattr(resp, "stop_details", None)
        det = det.model_dump() if hasattr(det, "model_dump") else (det if isinstance(det, dict) else None)
        last = next((m for m in reversed(messages or []) if m.get("role") == "user"), {})
        content = last.get("content")
        if isinstance(content, list):
            texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
            kinds = sorted({b.get("type", "?") for b in content if isinstance(b, dict)})
            content = " ".join(texts)
        else:
            kinds = ["text"]
        sys_text = system if isinstance(system, str) else " ".join(
            b.get("text", "") for b in (system or []) if isinstance(b, dict))
        markers = [m for m in ("external_content", "TOOLS HELD BACK", "MEDIA CATALOG", "Facts", "vault")
                   if m in sys_text]
        rec = {"ts": _dt.now().isoformat(timespec="seconds"), "model": model, "stop_details": det,
               "last_user": str(content or "")[:200], "last_user_blocks": kinds,
               "turns": len(messages or []), "system_chars": len(sys_text), "system_markers": markers}
        path = os.getenv("CHIP_REFUSAL_LOG") or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "logs", "refusals.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write(_json.dumps(rec, default=str) + "\n")
    except Exception as e:
        print(f"⚠️ refusal log: {e}")


def claude_raw_sync(messages, system=None, model=OPUS, effort=None,
                    max_tokens=MAX_TOKENS, tools=None, advisor=False,
                    cache=False, output_format=None):
    """Full-control Claude call returning the raw response object.

    Handles the per-model parameter quirks and the max-tokens backstop;
    logs usage through call_logger (the single H5 funnel). Callers that just
    want text should use claude_sync/claude below.

    cache=True turns on Anthropic prompt caching for this call: the API places
    an ephemeral breakpoint on the last cacheable block, which is exactly right
    for an append-only transcript (every turn re-sends the previous turn's
    prefix and reads it from cache at ~0.1x). Caching is a PREFIX match — a
    caller that rewrites earlier turns invalidates everything after the edit,
    so only set this where history is appended, not mutated.
    """
    # Client/model mismatch guard (20 Nov 2026). handle_machine_turn passed
    # "gemini-3.5-flash" here; the API answered 404, the caller swallowed it,
    # and every browse summary since FIX-0006 silently fell back to a raw
    # dump. Refuse a non-Claude name before spending a round trip on it.
    if not str(model).startswith("claude"):
        raise ValueError(f"claude_raw_sync called with non-Claude model "
                         f"{model!r} — route it through the matching client")

    import anthropic
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    if effort is None:
        effort = FABLE_EFFORT if model == FABLE else DEFAULT_EFFORT

    kw = dict(model=model, max_tokens=max_tokens, messages=messages,
              output_config={"effort": effort})
    if output_format is not None:
        # Structured output (grounded-documents spec 4.1). The API refuses it
        # together with citations (400, K2 checked 24 Nov 2026), so refuse here
        # first with a clear error. Objects need additionalProperties: false.
        if _has_citations(messages):
            raise ValueError("output_format cannot be combined with citations-enabled documents")
        kw["output_config"]["format"] = {"type": "json_schema", "schema": output_format}
    if model != FABLE:               # Fable: thinking always on, param omitted
        kw["thinking"] = {"type": "adaptive"}
    if system is not None:
        # Long string systems get a cache breakpoint automatically; callers
        # that pass a pre-built block list (chat path) keep their own layout.
        if isinstance(system, str) and len(system) > 4000:
            system = [{"type": "text", "text": system,
                       "cache_control": {"type": "ephemeral"}}]
        kw["system"] = system

    tool_list = list(tools) if tools else []
    use_beta  = False
    if advisor and model != FABLE:   # Fable advising itself is pointless
        tool_list.append(advisor_tool())
        use_beta = True
    if tool_list:
        kw["tools"] = tool_list
    if cache:
        kw["cache_control"] = {"type": "ephemeral"}

    def _call():
        # Long outputs must stream (the SDK refuses a non-streaming call that
        # could pass 10 minutes); get_final_message() returns the same Message.
        big = int(kw.get("max_tokens") or 0) > 21000
        if use_beta:
            if big:
                with client.beta.messages.stream(betas=[ADVISOR_BETA], **kw) as st:
                    return st.get_final_message()
            return client.beta.messages.create(betas=[ADVISOR_BETA], **kw)
        if big:
            with client.messages.stream(**kw) as st:
                return st.get_final_message()
        return client.messages.create(**kw)

    resp = _call()
    text_blocks = [b for b in resp.content if b.type == "text"]

    # Backstop (audit M4): adaptive thinking can exhaust max_tokens before any
    # text lands — the Patch D empty-reply failure. One retry at double cap.
    if resp.stop_reason == "max_tokens" and not text_blocks and max_tokens < 64000:
        call_logger.log_model_call(
            model=model, thinking=True,
            tokens_in=resp.usage.input_tokens, tokens_out=resp.usage.output_tokens,
            stop_reason="max_tokens_empty_retry", tools=[])
        kw["max_tokens"] = max_tokens * 2
        resp = _call()

    # A safety-classifier decline (stop_reason "refusal") returns HTTP 200 with
    # no text. Unhandled, the chat path delivered a bare "..." to the user
    # (19 Nov 2026). Retry once on the fallback model before giving up.
    if resp.stop_reason == "refusal" and model != REFUSAL_FALLBACK:
        messages = for_other_model(messages)
        call_logger.log_model_call(
            model=model, thinking=True,
            tokens_in=resp.usage.input_tokens, tokens_out=resp.usage.output_tokens,
            stop_reason="refusal_fallback", tools=[])
        _log_refusal(resp, model, messages, system)
        return claude_raw_sync(messages, system=system, model=REFUSAL_FALLBACK,
                               effort=effort if effort != "xhigh" else "high",
                               max_tokens=max_tokens, tools=tools, advisor=False,
                               cache=cache, output_format=output_format)

    tool_names = [b.name for b in resp.content if b.type in ("tool_use", "server_tool_use")]
    call_logger.log_model_call(
        model=model, thinking=True,
        tokens_in=resp.usage.input_tokens, tokens_out=resp.usage.output_tokens,
        stop_reason=resp.stop_reason, tools=tool_names,
        cache_read=getattr(resp.usage, "cache_read_input_tokens", 0) or 0,
        cache_write=getattr(resp.usage, "cache_creation_input_tokens", 0) or 0,
        cache_write_1h=getattr(getattr(resp.usage, "cache_creation", None), "ephemeral_1h_input_tokens", 0) or 0)
    return resp


def claude_json(messages_or_prompt, schema, model=HAIKU, system=None, max_tokens=4000,
                effort="low"):
    """One structured-output call (no tools) returning the parsed dict.
    Raises LLMSchemaError on a refusal, an empty reply, or a parse failure."""
    import json as _json
    msgs = (messages_or_prompt if isinstance(messages_or_prompt, list)
            else [{"role": "user", "content": str(messages_or_prompt)}])
    resp = claude_raw_sync(msgs, system=system, model=model, effort=effort,
                           max_tokens=max_tokens, output_format=schema)
    if resp.stop_reason == "refusal":
        raise LLMSchemaError("refused")
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    if not text:
        raise LLMSchemaError(f"empty reply (stop_reason={resp.stop_reason})")
    try:
        return _json.loads(text)
    except ValueError as e:
        raise LLMSchemaError(f"unparseable reply: {e}")


def text_of(resp):
    """The reply's text blocks joined. Never resp.content[0].text: with thinking on, the first
    block can be a ThinkingBlock (6 Dec 2026: two Signal PDF summaries crashed on it)."""
    return "\n".join(b.text for b in resp.content if getattr(b, "type", None) == "text")


def claude_sync(prompt=None, system=None, model=OPUS, effort=None,
                max_tokens=MAX_TOKENS, messages=None, advisor=False):
    """Claude call returning joined text. Drop-in for the five old wrappers."""
    msgs = messages or [{"role": "user", "content": prompt}]
    resp = claude_raw_sync(msgs, system=system, model=model, effort=effort,
                           max_tokens=max_tokens, advisor=advisor)
    return "\n".join(b.text for b in resp.content if b.type == "text")


async def claude(prompt=None, system=None, model=OPUS, effort=None,
                 max_tokens=MAX_TOKENS, messages=None, advisor=False):
    return await asyncio.to_thread(
        claude_sync, prompt, system, model, effort, max_tokens, messages, advisor)


def adjudicate_sync(prompt, system=None, max_tokens=MAX_TOKENS):
    """The house arbitration call: Fable 5 at xhigh. Use for every crosscheck,
    arbitration, review and synthesis step (19 Nov 2026)."""
    return claude_sync(prompt, system=system, model=FABLE,
                       effort=FABLE_EFFORT, max_tokens=max_tokens)


async def adjudicate(prompt, system=None, max_tokens=MAX_TOKENS):
    return await asyncio.to_thread(adjudicate_sync, prompt, system, max_tokens)


# ─── Gemini ───────────────────────────────────────────────────────────────────
# Thinking (21 Dec 2026): reasoning calls run at the 75% level,
# "high" (4th of minimal/low/medium/high/xhigh); simple yes/no checks run "low".
# Gemini 4 counts thinking inside maxOutputTokens, so a caller's answer budget
# gets THINK_ROOM added on top (a 20-token cap at "high" returned an empty
# answer, finishReason MAX_TOKENS, in the 21 Dec probe). Neon rejects
# "minimal" (HTTP 400), so it is raised to "low" there.

G_REASON = "high"
G_YESNO  = "low"
THINK_ROOM = {"minimal": 0, "low": 4096, "medium": 12288, "high": 24576, "xhigh": 40960}
G_MAX_OUT = 65536
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
_NO_MINIMAL = {GNEON}


def gemini_config(model=GHELIUM, thinking=G_REASON, answer_tokens=None, json_mode=False,
                  schema=None, temperature=None):
    """The generationConfig for one call: thinking level, an output cap with
    room for thinking, JSON mode or a JSON schema."""
    level = thinking or G_REASON
    if level == "minimal" and model in _NO_MINIMAL:
        level = "low"
    cfg = {"thinkingConfig": {"thinkingLevel": level}}
    if answer_tokens:
        cfg["maxOutputTokens"] = min(G_MAX_OUT, int(answer_tokens) + THINK_ROOM.get(level, 24576))
    if schema is not None:
        cfg["responseMimeType"] = "application/json"
        cfg["responseJsonSchema"] = schema
    elif json_mode:
        cfg["responseMimeType"] = "application/json"
    if temperature is not None:
        cfg["temperature"] = temperature
    return cfg


def gemini_text(data):
    """The answer text of a generateContent reply: every text part that is not
    a thought summary, joined. '' when there is none."""
    try:
        parts = data["candidates"][0].get("content", {}).get("parts", [])
    except (KeyError, IndexError, TypeError):
        return ""
    return "\n".join(p["text"] for p in parts if "text" in p and not p.get("thought")).strip()


def gemini_log(model, data, tools=None, round_num=1):
    """Usage for one Gemini reply into the call log and the usage ledger:
    thinking tokens count as output (Google bills them at the output rate) and
    implicitly cached input is billed at the cache rate."""
    u = (data or {}).get("usageMetadata", {}) or {}
    cached = u.get("cachedContentTokenCount", 0) or 0
    try:
        stop = data["candidates"][0].get("finishReason", "?")
    except (KeyError, IndexError, TypeError):
        stop = "?"
    call_logger.log_model_call(
        model=model, thinking=bool(u.get("thoughtsTokenCount")),
        tokens_in=max(0, (u.get("promptTokenCount", 0) or 0) - cached),
        tokens_out=(u.get("candidatesTokenCount", 0) or 0) + (u.get("thoughtsTokenCount", 0) or 0),
        stop_reason=stop, tools=tools or [], round_num=round_num, cache_read=cached)


def gemini_headers():
    return {"x-goog-api-key": os.environ.get("GEMINI_API_KEY", "")}


def gemini_post(model, payload, timeout=90):
    """POST one generateContent payload; logs usage; returns the reply dict."""
    resp = requests.post(GEMINI_URL.format(model), json=payload, headers=gemini_headers(),
                         timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    gemini_log(model, data)
    return data


def gemini_sync(prompt, model=GHELIUM, system=None, timeout=90, json_mode=False,
                thinking=G_REASON, answer_tokens=None, temperature=None):
    """Simple Gemini generateContent returning text. systemInstruction is the
    real field (audit M8 — the old path smuggled system prompts in as a fake
    user turn)."""
    payload = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
               "generationConfig": gemini_config(model, thinking, answer_tokens, json_mode,
                                                 temperature=temperature)}
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    return gemini_text(gemini_post(model, payload, timeout))


async def gemini(prompt, model=GHELIUM, system=None, timeout=90, json_mode=False,
                 thinking=G_REASON, answer_tokens=None, temperature=None):
    return await asyncio.to_thread(
        gemini_sync, prompt, model, system, timeout, json_mode, thinking, answer_tokens, temperature)


def gemini_json(prompt, schema, model=GHELIUM, system=None, timeout=240, thinking=G_REASON):
    """One structured-output Gemini call returning the parsed dict (the Gemini
    twin of claude_json). Raises LLMSchemaError on an empty or unparseable reply."""
    payload = {"contents": [{"role": "user", "parts": [{"text": str(prompt)}]}],
               "generationConfig": gemini_config(model, thinking, schema=schema)}
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    data = gemini_post(model, payload, timeout)
    text = gemini_text(data)
    if not text:
        raise LLMSchemaError(f"empty reply ({_finish(data)})")
    try:
        return json.loads(text)
    except ValueError as e:
        raise LLMSchemaError(f"unparseable JSON: {e}")


def _finish(data):
    try:
        return data["candidates"][0].get("finishReason", "?")
    except (KeyError, IndexError, TypeError):
        return "no candidates"


def gemini_vision_sync(prompt, image_path, model=GHELIUM, system=None,
                       timeout=90, json_mode=False, thinking=G_REASON):
    """Same call as gemini_sync, with one image read from disk alongside it.

    Takes a PATH, not bytes: callers (skills/browse_vision.py) reference
    captures by path precisely so image data never crosses an agent boundary,
    and reading it here keeps that true right up to the HTTP request.
    """
    import base64 as _b64
    import mimetypes as _mt
    parts = []
    # A list of paths sends several images in order (deck slides, 1 Dec 2026).
    for path in (image_path if isinstance(image_path, (list, tuple)) else [image_path]):
        with open(path, "rb") as f:
            parts.append({"inline_data": {"mime_type": _mt.guess_type(path)[0] or "image/png",
                                          "data": _b64.b64encode(f.read()).decode()}})
    payload = {"contents": [{"role": "user", "parts": parts + [{"text": prompt}]}],
               "generationConfig": gemini_config(model, thinking, json_mode=json_mode)}
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    return gemini_text(gemini_post(model, payload, timeout))


async def gemini_vision(prompt, image_path, model=GHELIUM, system=None,
                        timeout=90, json_mode=False, thinking=G_REASON):
    return await asyncio.to_thread(
        gemini_vision_sync, prompt, image_path, model, system, timeout, json_mode, thinking)
