"""A refusal is recorded for diagnosis (29 Nov 2026). Standalone, no network:
a fake response object; the log goes to a temp file. Exits non-zero on failure."""
import json
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
LOG = os.path.join(tempfile.mkdtemp(prefix="refusal_"), "refusals.jsonl")
os.environ["CHIP_REFUSAL_LOG"] = LOG
from skills import llm  # noqa: E402

resp = types.SimpleNamespace(stop_details={"type": "refusal", "category": "example", "explanation": "test"})
llm._log_refusal(resp, "claude-opus-5", [{"role": "user", "content": "what are good names for a kayak?"}],
                 [{"type": "text", "text": "stable prompt with Facts and vault notes"}])
rec = json.loads(open(LOG).read().splitlines()[-1])
ok = (rec["stop_details"]["category"] == "example" and rec["last_user"].startswith("what are good names")
      and "Facts" in rec["system_markers"] and rec["model"] == "claude-opus-5")
print(f"  {'PASS' if ok else 'FAIL'}  a refusal is logged with the API's category, the last user text and context markers")
if not ok:
    print(rec); sys.exit(1)
print("\nall checks passed")
