"""Gemini models (21 Dec 2026): every Gemini call is Gemini Helium except the other admin's own
conversation, which is Gemini 4 Neon. Reasoning calls think at "high" (the 75% level), yes/no
checks at "low"; thinking tokens are billed as output and counted. Standalone, no pytest, no
network (requests and the aiohttp session are faked), invented fixtures. Exits non-zero on failure.
"""
import asyncio
import io
import os
import sys
import tempfile
import tokenize

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="gemini_models_")
for k, v in {"CHIP_WORKLOG_DIR": "worklog", "CHIP_BUFFER_DIR": "buffers", "CHIP_WEBLOG_DIR": "weblog",
             "CHIP_WEB_DB": "web.db", "CHIP_WORK_DB": "work.db"}.items():
    os.environ[k] = os.path.join(TMP, v)

import coordinator as c  # noqa: E402
import chip_config  # noqa: E402
from skills import llm, call_logger, usage_tracker, model_check  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  [{detail}]" if not cond and detail else ""))
    if not cond:
        FAILS.append(name)


print("model names")
check("Helium id", llm.GHELIUM == "gemini-helium", llm.GHELIUM)
check("Neon id", llm.GNEON == "gemini-4-neon", llm.GNEON)
check("GFLASH and GLITE follow Helium", llm.GFLASH == llm.GLITE == llm.GHELIUM)
check("cloud_default and cloud_basic are Helium",
      c.MODELS["cloud_default"] == c.MODELS["cloud_basic"] == llm.GHELIUM)
check("cloud_neon is Neon", c.MODELS.get("cloud_neon") == llm.GNEON)
check("g: routes to the Helium tier", c.MODELS[c.COMMAND_MAP["g"][1]] == llm.GHELIUM)

print("no Gemini model id written outside skills/llm.py")
ALLOWED = {"skills/llm.py", "skills/usage_tracker.py", "skills/call_logger.py"}
bad = []
for base in ("coordinator.py", "dream_cycle.py", "dispatcher.py", "skills", "scripts"):
    path = os.path.join(ROOT, base)
    files = [path] if os.path.isfile(path) else [
        os.path.join(d, f) for d, _, fs in os.walk(path) for f in fs if f.endswith(".py")]
    for fp in files:
        rel = os.path.relpath(fp, ROOT)
        if rel in ALLOWED:
            continue
        try:
            toks = tokenize.generate_tokens(io.StringIO(open(fp, encoding="utf-8").read()).readline)
            for t in toks:
                if t.type == tokenize.STRING:
                    lit = t.string.strip("rbuRBU").strip("\"'")
                    if lit.startswith("gemini-") and " " not in lit:
                        bad.append(f"{rel}:{t.start[0]} {lit}")
        except (tokenize.TokenError, SyntaxError, UnicodeDecodeError):
            pass
check("every Gemini id comes from skills/llm.py", not bad, "; ".join(bad[:6]))

print("who gets which model (from config/users.json)")
neon = [p for p, u in chip_config.USERS.items() if u.get("default_model") == "cloud_neon"]
check("exactly one person is on Neon", len(neon) == 1, len(neon))
check("Neon is not the primary admin's tier", chip_config.ADMIN_PHONE not in neon)
check("Neon is not a child's tier", not any(chip_config.is_child(p) for p in neon))
kids = [p for p in chip_config.USERS_FULL if chip_config.is_child(p)]
check("every child is on Helium",
      all(c.MODELS.get(chip_config.USERS[p]["default_model"]) == llm.GHELIUM for p in kids))
check("the primary admin stays on Claude",
      str(c.MODELS.get(chip_config.USERS[chip_config.ADMIN_PHONE]["default_model"])).startswith("claude"))

print("tags")
check("Neon tag", c._model_tag(llm.GNEON) == "[G·Neon]", c._model_tag(llm.GNEON))
check("Helium tag", c._model_tag(llm.GHELIUM) == "[G·Helium]", c._model_tag(llm.GHELIUM))
check("Helium fallback tag", c._model_tag(llm.GHELIUM, fallback=True) == "[G·Helium·fb]")
check("Claude tags unchanged", c._model_tag(llm.OPUS) == "[Opus]" and c._model_tag(llm.FABLE) == "[Fable]")

print("media paths follow the person's tier")
check("cloud_neon photos go to Neon", c.gemini_model_for("cloud_neon") == llm.GNEON)
check("Claude tiers' Gemini fallback is Helium", c.gemini_model_for("cloud_heavy") == llm.GHELIUM)
check("no tier = Helium", c.gemini_model_for(None) == llm.GHELIUM)

print("help names the person's default")
neon_help = c.get_help_text(neon[0]) if neon else ""
check("help shows Neon for the Neon user", "Gemini 4 Neon [G·Neon]" in neon_help)
check("help no longer says 3.5 Flash", "3.5 Flash" not in c.HELP_TEXT)

print("generationConfig")
cfg = llm.gemini_config(llm.GHELIUM, "high", answer_tokens=1000)
check("high thinking level", cfg["thinkingConfig"]["thinkingLevel"] == "high", cfg)
check("output cap leaves room for thinking", cfg["maxOutputTokens"] == 1000 + llm.THINK_ROOM["high"], cfg)
check("Neon never gets minimal", llm.gemini_config(llm.GNEON, "minimal")["thinkingConfig"]["thinkingLevel"] == "low")
check("Helium keeps minimal", llm.gemini_config(llm.GHELIUM, "minimal")["thinkingConfig"]["thinkingLevel"] == "minimal")
sch = llm.gemini_config(llm.GHELIUM, "low", schema={"type": "object"})
check("a schema is sent as responseJsonSchema", sch.get("responseJsonSchema") == {"type": "object"}
      and sch.get("responseMimeType") == "application/json", sch)
check("the defaults are the admin's levels", llm.G_REASON == "high" and llm.G_YESNO == "low")

print("thinking tokens are counted")
REPLY = {"candidates": [{"content": {"parts": [{"text": "(thinking summary)", "thought": True},
                                              {"text": "The answer."}]},
                         "finishReason": "STOP"}],
         "usageMetadata": {"promptTokenCount": 1000, "cachedContentTokenCount": 400,
                           "candidatesTokenCount": 50, "thoughtsTokenCount": 200}}
LOGGED = []
real_log = call_logger.log_model_call
call_logger.log_model_call = lambda **kw: LOGGED.append(kw)
try:
    llm.gemini_log(llm.GHELIUM, REPLY)
finally:
    call_logger.log_model_call = real_log
got = LOGGED[0] if LOGGED else {}
check("input = prompt minus cached", got.get("tokens_in") == 600, got)
check("output = answer + thinking", got.get("tokens_out") == 250, got)
check("cached input reported", got.get("cache_read") == 400, got)
check("thought parts are not the answer", llm.gemini_text(REPLY) == "The answer.", llm.gemini_text(REPLY))
check("Helium and Neon priced", usage_tracker.PRICING.get(llm.GHELIUM, {}).get("output") == 7.50
      and usage_tracker.PRICING.get(llm.GNEON, {}).get("output") == 15.00)
check("implicit cache billed at 5%", call_logger.CACHE_READ_RATE.get(llm.GHELIUM) == 0.05
      and call_logger.CACHE_READ_RATE.get(llm.GNEON) == 0.05)

print("gemini_sync sends the thinking level")
SENT = []


class FakeResp:
    def __init__(self, data):
        self._d = data

    def raise_for_status(self):
        pass

    def json(self):
        return self._d


real_post = llm.requests.post
llm.requests.post = lambda url, json=None, headers=None, timeout=None: (
    SENT.append((url, json, headers)) or FakeResp(REPLY))
call_logger.log_model_call = lambda **kw: None
try:
    out = llm.gemini_sync("Is this a receipt?", thinking=llm.G_YESNO, timeout=5)
finally:
    llm.requests.post = real_post
    call_logger.log_model_call = real_log
url, payload, headers = SENT[0]
check("posted to Helium", url.endswith("/gemini-helium:generateContent"), url)
check("low thinking for a yes/no", payload["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "low")
check("key in the header, never the URL", "key=" not in url and "x-goog-api-key" in headers)
check("answer text returned", out == "The answer.", out)

print("the async media helper")


class FakeAioResp:
    def __init__(self, data):
        self._d = data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    async def json(self):
        return self._d


class FakeSession:
    def __init__(self, data):
        self.data, self.calls = data, []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append((url, json))
        return FakeAioResp(self.data)


call_logger.log_model_call = lambda **kw: LOGGED.append(kw)
try:
    s = FakeSession(REPLY)
    text = asyncio.run(c.gemini_generate(s, llm.GNEON, [{"role": "user", "parts": [{"text": "hi"}]}]))
    check("Neon called with high thinking", s.calls[0][0].endswith("/gemini-4-neon:generateContent")
          and s.calls[0][1]["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "high", s.calls)
    check("answer without the thought part", text == "The answer.", text)
    empty = {"candidates": [{"content": {"parts": []}, "finishReason": "MAX_TOKENS"}], "usageMetadata": {}}
    try:
        asyncio.run(c.gemini_generate(FakeSession(empty), llm.GHELIUM, []))
        check("an empty answer raises", False)
    except RuntimeError as e:
        check("an empty answer raises, naming why", "MAX_TOKENS" in str(e), str(e))
finally:
    call_logger.log_model_call = real_log

print("model_check looks up the new names")
names = model_check.configured_names()
check("Helium and Neon are checked", llm.GHELIUM in names and llm.GNEON in names, sorted(names))

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: " + ", ".join(FAILS))
    sys.exit(1)
print("ALL PASS")
