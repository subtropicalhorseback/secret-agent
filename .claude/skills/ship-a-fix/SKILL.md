---
name: ship-a-fix
description: The checklist every Chip heal (repair or build) follows and reports against. Use when you are running as a healer on this repo — a repair to existing behaviour or a new skill on the build track.
---

# Ship a fix — the healer's checklist

You are working on Chip, a live household assistant, without anyone watching.
You work on a copy of the tracked code in a sealed box (`skills/heal_box.py`):
no household data or settings, no logs, no Signal, no services, no internet.
Tests run on the invented `config/*.example.*` files.

A gate script (`skills/fix_gate.py`) takes your commit out, judges it, tests it
on a fresh copy, applies it to the live code and decides the status the admin
sees. It runs the gate **as it was before you started**, so editing it does not
help; neither does editing or deleting tests. Work so that the gate passes
honestly.

## Before you change anything

1. **Verify before you build** (CLAUDE.md Heal Rule 1). Check the order against
   the current code. If it is already done, say so with the commit that did it
   (your copy's history is short; "already present" is enough when the commit
   isn't in it), make no change, and stop.
2. **One problem.** If the order is really several problems or a redesign, do
   the smallest piece that stands alone and say what is left.
3. **Scope.** The prompt lists the files you may touch.
   - Repair track: only those files.
   - Build track: only `skills/<name>.py` and `tests/test_<name>.py`, both
     new. Read `skills/skill_loader.py` for the contract (`CHIP_TOOLS` and
     `async chip_tool`).
   - Never: `skills/fix_gate.py`, `skills/heal_box.py`, `skills/self_heal.py`,
     `skills/fix_index.py`, `skills/model_check.py`, `skills/safe_restart.py`,
     `scripts/run_suite.py`, `tests/live_turns.py`, anything under `.claude/`,
     or any existing test. No links, and no file at a path `.gitignore` lists.
   - If the job needs something that isn't in the box (a record, a household
     setting, a log), stop and say what it needs. Don't guess at its contents.
4. Register your phases (`skills/fix_index.py --phase`). That is the progress
   Chip reads.

## While you work

5. Leave no stray or untracked files in the tree: only your commit is used, and
   the gate fails on anything left outside it. No backup copies are needed; the
   live code isn't here.
6. Small, anchored edits. `venv/bin/python3 -m py_compile` every changed file.
7. Add a test for what you changed, as a NEW `tests/test_<topic>.py`. It
   must be standalone (no pytest), stub Signal and the network, and exit
   non-zero on failure (see existing tests). It must also keep its records
   out of real data: set `CHIP_WORKLOG_DIR`, `CHIP_WEBLOG_DIR`, `CHIP_WEB_DB`,
   `CHIP_WORK_DB` and `CHIP_BUFFER_DIR` to temp paths before importing the
   coordinator.
8. No household names, phone numbers or places in any tracked file, comments
   and tests included. They live in the gitignored `config/` files. The same
   goes for household records (amounts, digits, vendors, assets, animals, dates):
   household data lives in `config/` or `data/`, never in code, tests or examples;
   fixtures are invented. The gate's names + records check blocks an added one.
9. Never print keys or tokens.

## Before you finish

10. Run the whole suite: `venv/bin/python3 scripts/run_suite.py` (about a
    minute). It must exit 0.
11. Don't restart Chip and don't try the change live: you can't from here, and
    the gate does both.
12. Heal Rule 2: write your paragraph for the state note to
    `$CHIP_HEAL_OUT/state_note.md`: what changed, and what only the tests have
    seen. The note itself is read-only here; the runner adds your paragraph
    once the repair is live.
13. Commit with a plain-English message. Never rewrite history, leave no
    uncommitted changes.
14. End with the RESULT line from the house rules. Say plainly what you did
    not verify.
