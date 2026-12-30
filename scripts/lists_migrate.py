#!/usr/bin/env python3
"""
scripts/lists_migrate.py — move the wine list out of memory facts (27 Dec 2026; skills/lists_migrate.py)

  --dry-run --facts N[,M]   stage 1: read the inventory facts into wines (one Gemini Helium call), check
                            them, save data/lists_migrate/stage1_plan.json and print the table. Writes no
                            database. Also prints the media catalog's titles that group several entries.
  --stage1                  apply exactly the saved stage-1 plan (backups first; runs once)
  --stage2-dry --owner NAME stage 2: label NAME's wine facts (Helium), save stage2_plan.json, print counts
  --stage2-form --owner NAME  make the approval form from the saved stage-2 plan and text its link to NAME
                            (their ticks are applied by Chip when they press Send)
"""
import argparse
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from skills import lists_migrate as LM  # noqa: E402
from skills import wine_list as WL  # noqa: E402


def media_groups():
    from skills import media_list as ML, media_review as MR
    if not os.path.exists(MR.DB_PATH):
        return "media catalog: not found"
    import sqlite3
    con = sqlite3.connect(f"file:{MR.DB_PATH}?mode=ro", uri=True)
    try:
        have = {r[1] for r in con.execute("PRAGMA table_info(media_reviews)")}
        where = "removed_at IS NULL" if "removed_at" in have else "1=1"
        cols = [c.strip() for c in ML.COLS.split(",")]
        sel = ", ".join(c if c in have else f"NULL AS {c}" for c in cols)
        cur = con.execute(f"SELECT {sel} FROM media_reviews WHERE {where} ORDER BY id")
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        con.close()
    gs = ML.groups(rows)
    multi = [g for g in gs if len(g) > 1]
    out = [f"media catalog: {len(rows)} entries, {len(gs)} titles; {len(multi)} titles with several entries:"]
    for g in multi:
        out.append(f"  {ML.head(g)}: " + "; ".join(f"#{r['id']} {WL.display(r['user'])} "
                                                  f"{'' if r['rating'] is None else str(r['rating']) + '/10'}"
                                                  for r in g))
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--stage1", action="store_true")
    ap.add_argument("--stage2-dry", action="store_true")
    ap.add_argument("--stage2-form", action="store_true")
    ap.add_argument("--facts", default="")
    ap.add_argument("--owner", default="")
    a = ap.parse_args()
    try:
        if a.dry_run:
            ids = [int(x) for x in a.facts.replace("#", "").split(",") if x.strip()]
            if not ids:
                sys.exit("--dry-run needs --facts")
            plan = LM.stage1_plan(ids)
            p = LM.save_plan(plan, "stage1_plan.json")
            print(LM.plan_table(plan))
            print(f"\nplan saved: {p}")
            print("\n" + media_groups())
        elif a.stage1:
            r = LM.apply_stage1(LM.load_plan("stage1_plan.json"))
            print(f"stage 1 applied: {r['wines']} wines, {r['facts_archived']} facts archived")
            for b in r["backups"]:
                print(f"  backup: {b}")
        elif a.stage2_dry:
            owner = a.owner.strip().lower()
            plan = LM.stage2_plan(owner)
            p = LM.save_plan(plan, LM.STAGE2_PLAN)
            print(f"stage 2 plan for {owner}: {LM.stage2_counts(plan)}")
            for it in plan["items"]:
                tag = f"C{it['wine']}" if it.get("wine") else ("new " + " ".join(
                    str(x) for x in it["new_wine"].values() if x) if it.get("new_wine") else "")
                print(f"  #{it['id']} {it['kind']}{' ' + tag if tag else ''}"
                      f"{' ' + it['verdict'] if it.get('verdict') else ''}: {it['text'][:110]}")
            print(f"\nplan saved: {p}")
        elif a.stage2_form:
            import chip_config
            from skills import forms, outbox
            owner = a.owner.strip().lower()
            plan = LM.load_plan(LM.STAGE2_PLAN)
            if plan.get("owner") != owner:
                sys.exit(f"the saved plan is for {plan.get('owner')}")
            others = [WL.display(p) for p in WL.people() if p != owner]
            spec = LM.form_spec(plan, " and ".join(others) or "the household")
            phone = chip_config.phone_by_name(owner)
            fid, token, exp = forms.create(phone, spec, purpose="wine_notes", hours=168)
            text = (f"Claude Code here (the admin session), not Chip. Wine notes to share: {len(plan['items'])} of "
                    f"your memory facts mention wine. Tick the ones that move to the shared wine list as your notes "
                    f"(the rest stay private): {forms.url(token)} (tailnet only, one send, good until "
                    f"{forms.when(exp)})")
            ok = outbox.direct_send(text, recipient=phone)
            print(f"form F{fid} made; sent: {ok}")
        else:
            ap.print_help()
    except LM.MigrateError as e:
        sys.exit(f"stopped: {e}")


if __name__ == "__main__":
    main()
