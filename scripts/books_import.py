#!/usr/bin/env python3
"""
scripts/books_import.py — load the admin's books into Chip's ledger (books plan Phase A, 4 Dec 2026)
====================================================================================================
Code only, no model calls. Reads, from syncthing/receipts (or receipts/_imported after a real run):
  * The owner's workbook (names in config/books_import_map.py): the chart, the journal (posted exactly),
    the asset register, the herd register, the inputs and policies, the open items (they become D-items with
    the workbook's numbering), and the cached figures, which the imported ledger must reproduce TO THE CENT
    (trial balance per account, both income-statement views, balance sheet, cash view, herd tie-out,
    depreciation, funding).
  * The prior year's software export (transactions; the P&L and Schedule F exports are the checks): every
    row stored verbatim, and posted as that year's book AS IT WAS RECORDED (categories mapped by the
    export's own Schedule F box; no policy reclassification). Checks: the P&L net, the Schedule F boxes,
    transfers net to zero. The bridge to the next opening is a report.
  * Chip's own 2026 receipts not already in the journal (date + vendor + amount): posted.
  * receipts/unsorted/*.pdf: scans with no text layer, so matched by the date and vendor in the
    file name; moved (real run only) to <year>/<MM Month>/ inside receipts/. Nothing leaves syncthing.

  --dry-run   everything on a temp copy of the database; workbooks written to a temp folder and
              recalculated by headless LibreOffice to prove the formulas give code's figures;
              nothing in syncthing moves. Prints the report. Run this first; show the admin.
  --run       the real thing (after the owner's OK): backs up the database, imports in one transaction,
              moves the PDFs and the input files (into receipts/_imported/), writes the workbooks.
Re-running is safe: every entry, row, decision and file is keyed by its source; a changed input
file (different sha256) is refused.
"""
import argparse
import hashlib
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import date, datetime

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# The import's household mapping (account/category/vendor maps, workbook names, the open items'
# wording) is data, not code: config/books_import_map.py (gitignored; invented shape in
# config/books_import_map.example.py), run here as if written inline.
_MAP = os.environ.get("CHIP_BOOKS_IMPORT_MAP") or os.path.join(_ROOT, "config", "books_import_map.py")
if not os.path.exists(_MAP):
    if os.path.exists(os.path.join(_ROOT, "data", "memory", "chip_receipts.db")):
        raise SystemExit(f"books_import: {_MAP} is missing (the shape is in books_import_map.example.py)")
    _MAP = os.path.join(_ROOT, "config", "books_import_map.example.py")
exec(compile(open(_MAP).read(), _MAP, "exec"), globals())


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def vendor_key(s):
    n = _norm(s)
    for k in sorted(VENDOR_ALIASES, key=len, reverse=True):
        if n.startswith(k):
            return VENDOR_ALIASES[k]
    return n


def entry_keys(text):
    """Vendor keys an entry's text can answer to (its description, vendor, words)."""
    t = _norm(text)
    keys = {v for k, v in VENDOR_ALIASES.items() if k in t or v in t}
    for word, key in ENTRY_KEY_WORDS:
        if word in t:
            keys.add(key)
    return keys


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def find_input(src, name, kept=None):
    import glob
    p = os.path.join(src, name)
    if os.path.exists(p):
        return p
    hits = sorted(glob.glob(os.path.join(glob.escape(os.path.join(src, IMPORTED)),
                                         glob.escape(kept or name).replace("{date}", "*"))))
    return hits[0] if hits else None


# ─── read the workbook ────────────────────────────────────────────────────────

def _iso(v):
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    raise ValueError(f"not a date: {v!r}")


def _num(v):
    if v is None or v == "":
        return None
    return str(v)


def read_workbook(path):
    import openpyxl
    from skills.books import to_cents
    wb = openpyxl.load_workbook(path, data_only=True)

    def need(ws, cell, text):
        v = str(ws[cell].value or "")
        if text.lower() not in v.lower():
            raise SystemExit(f"{ws.title}!{cell} should say {text!r}; the workbook layout changed ({v[:40]!r}).")

    out = {}
    ws = wb["Chart of accounts"]
    need(ws, "A4", "Acct")
    out["chart"] = []
    for r in range(5, ws.max_row + 1):
        a = ws.cell(r, 1).value
        if isinstance(a, (int, float)):
            out["chart"].append((int(a), ws.cell(r, 2).value, ws.cell(r, 3).value, ws.cell(r, 4).value or ""))

    ws = wb["Journal"]
    need(ws, "A4", "Entry")
    need(ws, "L4", "Notes")
    entries = {}
    for r in range(5, ws.max_row + 1):
        v = [ws.cell(r, k).value for k in range(1, 13)]
        if v[0] is None and v[7] is None:
            continue
        n = int(v[0])
        e = entries.setdefault(n, {"j": n, "date": _iso(v[1]), "type": v[3], "ref": v[4] or "", "funding": v[5] or "",
                                   "description": v[6] or "", "notes": v[11] or "", "lines": [], "rows": []})
        for k, key in ((1, "date"), (3, "type"), (4, "ref"), (5, "funding"), (6, "description"), (11, "notes")):
            val = _iso(v[k]) if k == 1 else (v[k] or "")
            if val != e[key]:
                raise SystemExit(f"Journal row {r}: {key} differs from the rest of entry {n}; not imported.")
        e["lines"].append({"acct": int(v[7]), "debit": to_cents(v[9]), "credit": to_cents(v[10]), "basis": v[2]})
        e["rows"].append(r)
    out["entries"] = [entries[k] for k in sorted(entries)]

    ws = wb["Assets & herd"]
    need(ws, "A4", "Asset")
    out["assets"], out["pending"] = [], []
    r = 5
    while ws.cell(r, 1).value and str(ws.cell(r, 1).value).strip() != "Total":
        g = lambda k: ws.cell(r, k).value  # noqa: E731
        out["assets"].append({"row": r, "name": g(1), "acct": int(g(2)) if g(2) else None, "cost": to_cents(g(3)),
                              "in_service": _iso(g(4)), "life_years": float(g(5)) if g(5) else None,
                              "disposed": _iso(g(6)), "tax_note": g(14) or "", "notes": g(15) or "",
                              "K": to_cents(g(11)), "L": to_cents(g(12)), "M": to_cents(g(13)), "I": to_cents(g(9))})
        r += 1
    for rr in range(r + 1, ws.max_row + 1):
        a = ws.cell(rr, 1).value
        if a and not str(a).startswith("Pending purchases"):
            out["pending"].append({"row": rr, "name": a, "notes": ws.cell(rr, 15).value or "Pending"})

    ws = wb["Herd"]
    need(ws, "A3", "Ear tag")
    out["herd"] = []
    for r in range(4, ws.max_row + 1):
        t = ws.cell(r, 1).value
        if t is None or not re.fullmatch(r"\w+", str(t)):
            if out["herd"]:
                break
            continue
        out["herd"].append({"tag": str(t), "sex": ws.cell(r, 2).value, "class": ws.cell(r, 3).value,
                            "arrived": _iso(ws.cell(r, 4).value), "cost": to_cents(ws.cell(r, 5).value),
                            "origin": ws.cell(r, 6).value or "", "notes": ws.cell(r, 7).value or ""})
    out["herd_check"] = (to_cents(ws["E12"].value), to_cents(ws["E13"].value), ws["E14"].value)

    ws = wb["Basis & inputs"]
    need(ws, "A3", "Input")
    out["inputs"] = []
    for r, key in INPUT_KEYS.items():
        v = ws.cell(r, 2).value
        out["inputs"].append((key, ws.cell(r, 1).value, _iso(v) if isinstance(v, datetime) else _num(v), r))
    out["policies"] = [ws.cell(r, 1).value for r in range(19, ws.max_row + 1) if ws.cell(r, 1).value]

    ws = wb["Adjustments"]
    out["adjustments"] = [(key, ws.cell(r, 1).value, _num(ws.cell(r, 2).value), ws.cell(r, 3).value or "", r)
                          for r, key in ADJ_KEYS.items()]

    ws = wb["Funding tie-out"]
    need(ws, "A3", "Funding source")
    out["funding"], out["funding_cached"] = [], {}
    for r in range(4, 14):
        a = ws.cell(r, 1).value
        out["funding"].append((a, _num(ws.cell(r, 3).value), ws.cell(r, 5).value or "", r))
        out["funding_cached"][a] = to_cents(ws.cell(r, 2).value)
    out["funding_other"] = to_cents(ws["B14"].value)
    out["funding_total"] = to_cents(ws["B15"].value)

    ws = wb["Cash view (Sch F)"]
    out["memo"] = [(ws.cell(r, 1).value, _num(ws.cell(r, 3).value), ws.cell(r, 4).value or "", r)
                   for r in range(23, ws.max_row + 1) if ws.cell(r, 1).value]
    out["cash_view"] = {"expenses": to_cents(ws["C19"].value), "net": to_cents(ws["C20"].value),
                        "revenue": to_cents(ws["C5"].value)}

    ws = wb["Open items"]
    need(ws, "A3", "#")
    out["open_items"] = []
    for r in range(4, ws.max_row + 1):
        if ws.cell(r, 1).value is not None:
            out["open_items"].append((int(ws.cell(r, 1).value), ws.cell(r, 2).value, ws.cell(r, 3).value,
                                      ws.cell(r, 4).value))

    ws = wb["Trial balance"]
    need(ws, "F4", "GAAP balance")
    out["tb"] = {}
    for r in range(5, 36):
        a = ws.cell(r, 1).value
        if isinstance(a, (int, float)):
            g = ws.cell(r, 7).value
            out["tb"][int(a)] = (to_cents(ws.cell(r, 4).value), to_cents(ws.cell(r, 5).value),
                                 to_cents(ws.cell(r, 6).value), None if g is None else to_cents(g))
    out["tb_totals"] = (to_cents(ws["D36"].value), to_cents(ws["E36"].value), ws["D37"].value)
    ws = wb["Income statement"]
    out["is_net"] = (to_cents(ws["B25"].value), to_cents(ws["C25"].value))
    ws = wb["Balance sheet"]
    out["bs"] = (to_cents(ws["B16"].value), to_cents(ws["B30"].value), ws["B31"].value)
    return out


# ─── import steps ─────────────────────────────────────────────────────────────

def record_source(c, name, path, summary=""):
    from skills import books as B
    h = sha256(path)
    old = c.execute("SELECT sha256 FROM ledger_sources WHERE name=?", (name,)).fetchone()
    if old and old["sha256"] != h:
        raise SystemExit(f"{name} changed since it was imported (sha256 differs). Not importing it again: "
                         "the books are the record now; tell the admin what changed.")
    if not old:
        c.execute("INSERT INTO ledger_sources (name, sha256, path, imported, summary) VALUES (?,?,?,?,?)",
                  (name, h, os.path.basename(path), B._now(), summary))
    return not old          # True the first time this file is imported


def import_workbook(c, wbd):
    from skills import books as B
    for acct, name, type_, schedf in wbd["chart"]:
        B.add_account(c, acct, name, type_, schedf, source=SRC_WB)
    posted = 0
    for e in wbd["entries"]:
        lines = []
        special_sale = e["type"] == "Sale" and SALE_WORD in e["description"].lower()
        for ln in e["lines"]:
            ent = ACCT_ENTERPRISE.get(ln["acct"])
            if special_sale and ln["acct"] in (4010, 5070):
                ent = SALE_ENTERPRISE
            lines.append(dict(ln, enterprise=ent, enterprise_by="import" if ent else None))
        _, new = B.post(c, 2026, type=e["type"], lines=lines, date=e["date"], ref=e["ref"], funding=e["funding"],
                        description=e["description"], notes=e["notes"], source=SRC_WB, source_id=f"J{e['j']}",
                        j=e["j"])
        posted += new
    for i, a in enumerate(wbd["assets"], 1):
        c.execute("INSERT OR IGNORE INTO ledger_assets (book, pos, name, acct, cost, in_service, life_years, "
                  "disposed, tax_note, notes, status, source, source_id) VALUES (2026,?,?,?,?,?,?,?,?,?,'booked',?,?)",
                  (i, a["name"], a["acct"], a["cost"], a["in_service"], a["life_years"], a["disposed"],
                   a["tax_note"], a["notes"], SRC_WB, f"A{a['row']}"))
    for i, a in enumerate(wbd["pending"], 100):
        c.execute("INSERT OR IGNORE INTO ledger_assets (book, pos, name, status, notes, source, source_id) "
                  "VALUES (2026,?,?,'pending',?,?,?)", (i, a["name"], a["notes"], SRC_WB, f"A{a['row']}"))
    for h in wbd["herd"]:
        c.execute("INSERT OR IGNORE INTO ledger_herd (book, tag, sex, class, arrived, cost, origin, notes, source) "
                  "VALUES (2026,?,?,?,?,?,?,?,?)", (h["tag"], h["sex"], h["class"], h["arrived"], h["cost"],
                                                   h["origin"], h["notes"], SRC_WB))
    ins = lambda key, label, value, note, kind, pos: c.execute(  # noqa: E731
        "INSERT OR IGNORE INTO ledger_inputs (book, key, label, value, note, kind, pos, source) "
        "VALUES (2026,?,?,?,?,?,?,?)", (key, label, value, note, kind, pos, SRC_WB))
    for key, label, value, r in wbd["inputs"]:
        ins(key, label, value, "", "input", r)
    for i, t in enumerate(wbd["policies"]):
        ins(f"policy{i + 1}", t, None, "", "policy", i)
    for key, label, value, note, r in wbd["adjustments"]:
        ins(key, label, value, note, "adjustment", r)
    for label, value, note, r in wbd["funding"]:
        ins(f"funding{r}", label, value, note, "funding", r)
    for label, value, note, r in wbd["memo"]:
        ins(f"memo{r}", label, value, note, "memo", r)
    return posted


def reconcile_2026(c, wbd):
    """The imported ledger against the workbook's own cached figures, to the cent. Returns
    (checks run, problems). Must run before anything else is posted to 2026."""
    from skills import books as B
    probs, n = [], 0

    def eq(what, got, want):
        nonlocal n
        n += 1
        if got != want:
            probs.append(f"{what}: ledger {B.money(got)} vs workbook {B.money(want)}")
    bal = B.balances(c, 2026)
    for a, (dr, cr, f, g) in wbd["tb"].items():
        eq(f"TB {a} debits", bal[a]["dr"], dr)
        eq(f"TB {a} credits", bal[a]["cr"], cr)
        eq(f"TB {a} GAAP balance", bal[a]["gaap"], f)
        if g is not None:
            eq(f"TB {a} cash view", bal[a]["cash"], g)
    eq("TB total debits", sum(b["dr"] for b in bal.values()), wbd["tb_totals"][0])
    eq("TB total credits", sum(b["cr"] for b in bal.values()), wbd["tb_totals"][1])
    inc = B.income_statement(c, 2026)
    eq("Net income, GAAP", inc["net"][0], wbd["is_net"][0])
    eq("Net income, cash view", inc["net"][1], wbd["is_net"][1])
    bs = B.balance_sheet(c, 2026)
    eq("Total assets", bs["total_assets"], wbd["bs"][0])
    eq("Total liabilities and equity", bs["total_liabilities"] + bs["total_equity"], wbd["bs"][1])
    cv = B.cash_view(c, 2026)
    eq("Cash view expenses", cv["total_expense"], wbd["cash_view"]["expenses"])
    eq("Cash view net", cv["net"], wbd["cash_view"]["net"])
    breed = sum(h["cost"] or 0 for h in B.herd(c, 2026) if h["class"] == "Breeding herd")
    eq("Herd: breeding herd cost", breed, wbd["herd_check"][0])
    eq("Herd: account 1500", bal[1500]["gaap"], wbd["herd_check"][1])
    reg = {a["source_id"]: a for a in B.register(c, 2026)}
    for a in wbd["assets"]:
        x = reg[f"A{a['row']}"]
        eq(f"Register row {a['row']} acc dep 12/31/25", x["acc_prior"], a["I"])
        eq(f"Register row {a['row']} acc dep to period end", x["acc_end"], a["K"])
        eq(f"Register row {a['row']} 2026 depreciation", x["year"], a["L"])
        eq(f"Register row {a['row']} net book value", x["nbv"], a["M"])
    fu = B.funding(c, 2026)
    got = dict(fu["rows"])
    for k, v in wbd["funding_cached"].items():
        eq(f"Funding: {k}", got.get(k, 0), v)
    eq("Funding: non-cash and other", fu["other"], wbd["funding_other"])
    eq("Funding: total", fu["total"], wbd["funding_total"])
    probs += B.verify(c, 2026)
    return n, probs


def read_ambrook(path):
    import openpyxl
    from skills.books import to_cents
    ws = openpyxl.load_workbook(path, data_only=True).active
    rows = list(ws.iter_rows(values_only=True))
    h = {k: i for i, k in enumerate(rows[0])}
    for col in ("ID", "Root Transaction ID", "Account", "Date", "Category Tag", "Amount", "Split Amount",
                "Ledger Entry Type", "Enterprise Tag", "Schedule F Box", "Customer / Vendor"):
        if col not in h:
            raise SystemExit(f"Ambrook export: no column {col!r}")
    seen, out = {}, []
    for pos, r in enumerate(rows[1:], 1):
        if not any(v is not None for v in r):
            continue
        g = lambda k: r[h[k]]  # noqa: E731
        rid = g("ID")
        seen[rid] = seen.get(rid, 0) + 1
        cat, split = g("Category Tag"), g("Split Amount")
        if split is None and cat is None:
            kind = "parent"
        elif cat == "Equity Transfer":
            kind = "equity"
        elif cat in ("Asset Transfer", "Liability Transfer"):
            kind = "transfer"
        else:
            kind = "pl"
        amt = split if split is not None else g("Amount")
        out.append({"row_id": f"{rid}#{seen[rid]}", "pos": pos, "kind": kind, "root_id": g("Root Transaction ID"),
                    "account": g("Account"), "date": _iso(g("Date")), "description": g("Description") or "",
                    "root_description": g("Root Description") or "", "category": cat,
                    "schedf_box": None if g("Schedule F Box") is None else str(g("Schedule F Box")).replace(".0", ""),
                    "enterprise": g("Enterprise Tag"), "vendor": g("Customer / Vendor") or "",
                    "attachments": g("Attachments") or "", "amount": to_cents(amt),
                    "root_amount": to_cents(g("Root Transaction Amount")), "entry_type": g("Ledger Entry Type")})
    return out


def read_ambrook_checks(pl_path, sf_path):
    import openpyxl
    from skills.books import to_cents
    net = None
    for r in openpyxl.load_workbook(pl_path, data_only=True).active.iter_rows(values_only=True):
        if r[0] == "Net Income":
            net = to_cents(r[11])
    boxes, cur = {}, None
    for r in openpyxl.load_workbook(sf_path, data_only=True).active.iter_rows(values_only=True):
        if r[0] and str(r[0]).startswith("Box "):
            cur = re.match(r"Box (\w+):", str(r[0])).group(1)
        elif r[0] == "Total" and cur:
            nums = [v for v in r[1:] if isinstance(v, (int, float))]
            boxes[cur] = to_cents(nums[-1]) if nums else 0      # the Running Total column
            cur = None
    return net, boxes


def import_ambrook(c, rows):
    """Store every row verbatim; post that year's book as the export recorded it. Returns entries posted."""
    from skills import books as B
    for acct, name, type_, schedf in NEW_ACCOUNTS:
        B.add_account(c, acct, name, type_, schedf, source=B.AMBROOK)
    for r in rows:
        if r["kind"] in ("pl", "transfer"):
            if r["account"] not in AMB_ACCOUNT:
                raise SystemExit(f"Ambrook account {r['account']!r} has no mapping; not imported.")
            if r["category"] not in AMB_CATEGORY:
                raise SystemExit(f"Ambrook category {r['category']!r} has no mapping; not imported.")
        pa = AMB_ACCOUNT.get(r["account"])
        pc = AMB_CATEGORY.get(r["category"])
        c.execute("INSERT OR IGNORE INTO ledger_source_rows (source, row_id, book, pos, kind, root_id, account, date, "
                  "description, root_description, category, schedf_box, enterprise, vendor, attachments, amount, "
                  "root_amount, proposed_acct, proposed_counter, proposed_enterprise) "
                  "VALUES (?,?,2025,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (B.AMBROOK, r["row_id"], r["pos"], r["kind"], r["root_id"], r["account"], r["date"],
                   r["description"], r["root_description"], r["category"], r["schedf_box"], r["enterprise"],
                   r["vendor"], r["attachments"], r["amount"], r["root_amount"], pa, pc,
                   AMB_ENTERPRISE.get(r["enterprise"] or "")))
    groups = {}
    for r in rows:
        if r["kind"] in ("pl", "transfer"):
            groups.setdefault(r["root_id"], []).append(r)
    order = sorted(groups.values(), key=lambda g: (g[0]["date"], g[0]["pos"]))
    posted = 0
    for j, g in enumerate(order, 1):
        lines = []
        for r in g:
            a, k = AMB_ACCOUNT[r["account"]], AMB_CATEGORY[r["category"]]
            ent = AMB_ENTERPRISE.get(r["enterprise"] or "")
            amt = r["amount"]
            if not amt:
                continue
            acct_type = B.accounts(c)[k]["type"]
            tag_k = ent if acct_type in ("Revenue", "Expense", "Asset") and k != 1990 else None
            side_a = {"acct": a, "debit": amt if amt > 0 else 0, "credit": -amt if amt < 0 else 0, "basis": "Both"}
            side_k = {"acct": k, "debit": -amt if amt < 0 else 0, "credit": amt if amt > 0 else 0, "basis": "Both",
                      "enterprise": tag_k, "enterprise_by": "ambrook" if tag_k else None}
            lines += [side_a, side_k]
        if not lines:
            continue
        r0 = g[0]
        cats = {r["category"] for r in g}
        typ = ("Transfer" if cats <= {"Asset Transfer", "Liability Transfer"} else
               "Sale" if cats & {"Product Sales"} else "Purchase")
        desc = r0["root_description"] or r0["description"]
        if r0["vendor"]:
            desc = f"{r0['vendor']} - {desc}"
        _, new = B.post(c, 2025, type=typ, lines=lines, date=r0["date"], ref="Ambrook",
                        funding=f"Ambrook: {r0['account']}", description=desc[:200],
                        notes=AMBROOK_NOTE, source=B.AMBROOK,
                        source_id=r0["root_id"], j=j)
        posted += new
    return posted


def check_ambrook(c, rows, net_export, boxes):
    from skills import books as B
    probs, n = [], 0

    def eq(what, got, want):
        nonlocal n
        n += 1
        if got != want:
            probs.append(f"{what}: {B.money(got)} vs {B.money(want)}")
    pl = [r for r in rows if r["kind"] == "pl"]
    src_net = sum(r["amount"] for r in pl)
    eq("Ambrook rows: P&L net vs the P&L export", src_net, net_export)
    draw = sum(r["amount"] for r in pl if r["category"] == "Owner's Draw")
    inc = B.income_statement(c, 2025)
    eq("2025 book: net + owner's draw vs Ambrook net", inc["net"][0] + draw, net_export)
    bal = B.balances(c, 2025)
    eq("2025 book: transfers clearing nets to zero", bal[1990]["gaap"], 0)
    accts = B.accounts(c)
    by_box = {}
    for a, b in bal.items():
        line = B.schedf_line(accts[a]["schedf"])
        if accts[a]["type"] == "Expense" and B.in_cash_view(accts[a]) and a not in B.GAAP_ONLY and line:
            by_box[line] = by_box.get(line, 0) + b["cash"]
    want_by = {}
    for box, want in boxes.items():      # the chart has one interest line (21); the export splits 21a/21b
        k = "21" if box in ("21a", "21b") else box
        want_by[k] = want_by.get(k, 0) + want
    for box in sorted(set(want_by) | set(by_box)):
        if want_by.get(box) or by_box.get(box):
            eq(f"Schedule F box {box}", by_box.get(box, 0), want_by.get(box, 0))
    probs += B.verify(c, 2025)
    return n, probs


def post_receipts(c, today):
    """Chip's 2026 receipts not already in the journal (same date, vendor and amount)."""
    from skills import books as B
    from skills import receipts as R
    done, skipped = [], []
    j2026 = B.lines(c, 2026)
    for rc in c.execute("SELECT * FROM receipts WHERE mode IN ('test','2026') AND status='logged' ORDER BY n"):
        tag = f"2026 #{rc['n']}"
        if c.execute("SELECT 1 FROM ledger_entries WHERE receipt=?", (tag,)).fetchone():
            continue
        dup = [ln for ln in j2026 if ln["date"] == rc["date"] and ln["acct"] == B.OWNER
               and ln["credit"] == rc["total_cents"]
               and (vendor_key(rc["vendor"]) in entry_keys(ln["description"]) or not rc["vendor"])]
        if dup:
            skipped.append(f"#{rc['n']} already in the journal as J{dup[0]['j']}")
            continue
        acct = LINE_ACCT.get(rc["line"] or "")
        if not acct:
            skipped.append(f"#{rc['n']} line {rc['line']!r} has no account yet (Phase B asks)")
            continue
        note = rc["note"] or ""
        if rc["card"]:
            fund = f"Card ...{rc['card']}"
        elif re.search(r"\bpaid (in )?cash\b", note, re.I):
            fund = "Cash"
        else:
            fund = "Not shown / method unknown"
        label = {5010: "Feed, hay & minerals", 5040: "Supplies & small tools"}.get(acct, B.accounts(c)[acct]["name"])
        _, new = B.post(c, 2026, type="Purchase", date=rc["date"], ref=f"Receipt #{rc['n']}", funding=fund,
                        description=f"{rc['vendor']} - {label}"[:200],
                        notes=(f"Chip receipt {tag} (Q4 #{rc['n']}). " + note.split("\n")[0])[:500],
                        lines=[{"acct": acct, "debit": rc["total_cents"], "basis": "Both"},
                               {"acct": B.OWNER, "credit": rc["total_cents"], "basis": "Both"}],
                        source="receipt", source_id=tag, receipt=tag)
        if new:
            done.append(f"#{rc['n']} {rc['vendor']} {R.money(rc['total_cents'])} -> {acct}, {fund}")
    return done, skipped


# ─── PDFs: matched by the date and vendor in the file name ───────────────────

_FN = re.compile(r"^(\d{1,2})([A-Za-z]{3,4})(\d{2})\s+(.+?)(?:_(\d)|\s\((\d)\))?$")
_MON = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "july": 7, "aug": 8, "sep": 9,
        "sept": 9, "oct": 10, "nov": 11, "dec": 12}


def parse_name(fn):
    base = fn[:-4] if fn.lower().endswith(".pdf") else fn
    m = _FN.match(base)
    if m and m.group(2).lower() in _MON:
        d = date(2000 + int(m.group(3)), _MON[m.group(2).lower()], int(m.group(1)))
        return d, m.group(4).strip()
    m = re.match(r"^(\d{4}) Miles through (\d{1,2})([A-Za-z]{3})", base)
    if m:
        return date(int(m.group(1)), _MON[m.group(3).lower()], int(m.group(2))), "Miles"
    return None, base.split(" - ")[0].strip()


def match_pdfs(c, folder):
    """[(filename, sha, date, vendor, book, entry_id or None, how)] for every PDF in folder."""
    from skills import books as B
    ents = []
    for e in c.execute("SELECT id, book, j, date, description, funding FROM ledger_entries"):
        ents.append(dict(e, keys=entry_keys(e["description"])))
    out = []
    for fn in sorted(os.listdir(folder)):
        if not fn.lower().endswith(".pdf"):
            continue
        p = os.path.join(folder, fn)
        d, vend = parse_name(fn)
        vk = vendor_key(vend)
        cands = [e for e in ents if vk in e["keys"]]
        if d:
            near = [(abs((date.fromisoformat(e["date"]) - d).days), e) for e in cands if e["date"]]
            near = [x for x in near if x[0] <= 5]
            best = min((x[0] for x in near), default=None)
            hits = [e for k, e in near if k == best]
            if not hits:      # an entry with no vendor at all, on the same date (export rows without one)
                hits = [e for e in ents if e["date"] == d.isoformat() and not e["keys"]
                        and e["book"] == d.year and e["description"].split(" - ")[0] == e["description"]]
                how = "date only (entry has no vendor)" if len(hits) == 1 else ""
                hits = hits if len(hits) == 1 else []
            else:
                how = "date + vendor" if best == 0 else f"vendor, {best} day(s) apart"
        else:
            hits = cands if len(cands) == 1 else []
            how = "vendor only (no date in the name)" if hits else ""
            if not hits and len(cands) > 1:
                hits = cands
        if len(hits) == 1:
            e = hits[0]
            out.append((fn, sha256(p), d.isoformat() if d else e["date"], vend, e["book"], e["id"], how))
        else:
            js = ", ".join(f"{e['book']} J{e['j']}" for e in hits)
            out.append((fn, sha256(p), d.isoformat() if d else None, vend, d.year if d else None, None,
                        f"ambiguous: {js}" if hits else "no entry"))
    return out


def dest_of(row, c):
    """Where a PDF goes inside receipts/: <year>/<MM Month>/<name>, or None (stays in unsorted)."""
    from skills import receipts as R
    fn, _, d, _, book, eid, _ = row
    if not eid:         # ambiguous or no entry: it stays in unsorted/ (a D-item lists it)
        return None
    if d:
        dd = date.fromisoformat(d)
        return os.path.join(str(dd.year), R.month_folder(dd), fn)
    if eid:
        return os.path.join(str(book), "undated", fn)
    return None


def register_docs(c, matched):
    from skills import books as B
    n = 0
    for row in matched:
        fn, h, d, vend, book, eid, how = row
        rel = dest_of(row, c) or os.path.join("unsorted", fn)
        cur = c.execute("INSERT OR IGNORE INTO ledger_docs (book, path, sha256, date, vendor, entry, match, created) "
                        "VALUES (?,?,?,?,?,?,?,?)", (book, rel, h, d, vend, eid, how, B._now()))
        n += cur.rowcount
    return n


# ─── decisions ────────────────────────────────────────────────────────────────

def _tag_proposal(c):
    from skills import books as B
    out = []
    for ln in B.lines(c, 2026):
        if ln["enterprise"] or ln["acct_type"] not in B.PL_TYPES:
            continue
        d = (ln["description"] or "").lower()
        if any(w in d for w in PROPOSE_WORDS):
            ent = PROPOSE_ENT["by_word"]
        elif ln["acct"] in (5010, 5030):
            ent = PROPOSE_ENT["feed_vet"]
        else:
            ent = PROPOSE_ENT["other"]
        out.append([ln["id"], ent])
    return out


def herd_differences(c, today):
    """The workbook's herd register against the herd book (chip_herd.db), read-only."""
    from skills import books as B
    out = []
    try:
        from skills.herd import store as H
        hc = sqlite3.connect(f"file:{H.db_path()}?mode=ro", uri=True)     # read-only: never the herd book's writer
        hc.row_factory = sqlite3.Row
        hb = {r["tag"]: dict(r) for r in hc.execute("SELECT tag, name, sex, species FROM animals "
                                                    "WHERE species='cattle'")}
        hc.close()
    except Exception as e:
        return [("herd book", f"Couldn't read the herd book ({type(e).__name__}).")]
    reg = {h["tag"]: h for h in B.herd(c, 2026)}
    for tag, h in reg.items():
        a = hb.get(tag)
        if not a:
            out.append((f"#{tag}", f"#{tag} is in the books' herd register but not the herd book."))
        elif (a["sex"] or "").lower() != (h["sex"] or "").lower():
            out.append((f"#{tag}", f"#{tag}: the books say {h['sex']}, the herd book says {a['sex']}."))
    for tag, a in hb.items():
        if tag not in reg:
            out.append((f"#{tag}", f"#{tag}{' ' + a['name'] if a['name'] else ''} ({a['sex']}) is in the herd "
                                   "book but not in the books: when was it bought, for how much, and how was it "
                                   "paid? (A calf born on the place has no cost.)"))
    return out


# ─── workbook proof: LibreOffice recalculates, every formula must give code's figure ──

_XCU = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema">
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="OOXMLRecalcMode" oor:op="fuse"><value>0</value></prop></item>
</oor:items>
"""


def prove_workbook(path, tmp):
    """Recalculate `path` in headless LibreOffice (forced recalc on load) and compare every
    formula cell's result with the cached value code wrote. Returns (cells compared, problems)."""
    import openpyxl
    prof = os.path.join(tmp, "lo-profile")
    os.makedirs(os.path.join(prof, "user"), exist_ok=True)
    with open(os.path.join(prof, "user", "registrymodifications.xcu"), "w") as f:
        f.write(_XCU)
    out = os.path.join(tmp, "recalc")
    os.makedirs(out, exist_ok=True)
    subprocess.run(["soffice", f"-env:UserInstallation=file://{prof}", "--headless", "--norestore",
                    "--convert-to", "xlsx", "--outdir", out, path], capture_output=True, timeout=180)
    rp = os.path.join(out, os.path.basename(path))
    if not os.path.exists(rp):
        return 0, ["LibreOffice did not convert the workbook"]
    mine = openpyxl.load_workbook(path, data_only=True)
    theirs = openpyxl.load_workbook(rp, data_only=True)
    forms = openpyxl.load_workbook(path)
    n, probs = 0, []
    for ws in forms.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    a = mine[ws.title][cell.coordinate].value
                    b = theirs[ws.title][cell.coordinate].value
                    n += 1
                    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
                        if abs(a - b) > 0.005:
                            probs.append(f"{ws.title}!{cell.coordinate}: code {a} vs formula {b}")
                    elif (a or "") != (b or "") and not (a in (None, "", 0) and b in (None, "", 0)):
                        probs.append(f"{ws.title}!{cell.coordinate}: code {a!r} vs formula {b!r}")
    return n, probs


# ─── the run ──────────────────────────────────────────────────────────────────

def run(src, dry, today, tmp):
    from skills import books as B
    report = []
    wb_path = find_input(src, WB_NAME, WB_KEPT)
    if not wb_path:
        raise SystemExit(f"No {WB_NAME} in {src} or {src}/{IMPORTED}.")
    amb = {k: find_input(src, v) for k, v in AMBROOK.items()}
    if not all(amb.values()):
        raise SystemExit(f"Ambrook files missing: {[AMBROOK[k] for k, v in amb.items() if not v]}")
    wbd = read_workbook(wb_path)
    rows = read_ambrook(amb["tx"])
    net_export, boxes = read_ambrook_checks(amb["pl"], amb["sf"])
    unsorted = os.path.join(src, "unsorted")

    c = B.connect()
    c.isolation_level = None
    c.execute("BEGIN IMMEDIATE")
    try:
        wb_new = record_source(c, SRC_WB, wb_path, f"{len(wbd['entries'])} entries")
        amb_new = [record_source(c, AMBROOK[k], amb[k]) for k in AMBROOK]
        posted = import_workbook(c, wbd)
        report.append(f"2026 workbook: {posted} entries posted ({len(wbd['entries'])} in the file), "
                      f"{len(wbd['assets'])} register rows + {len(wbd['pending'])} pending, {len(wbd['herd'])} cattle, "
                      f"{len(wbd['open_items'])} open items.")
        if wb_new:
            n, probs = reconcile_2026(c, wbd)
            report.append(f"2026 reconciliation: {n} figures compared to the workbook's own, "
                          f"{'ALL MATCH to the cent' if not probs else str(len(probs)) + ' DIFFER'}.")
            report += [f"  ! {p}" for p in probs]
            if probs:
                raise SystemExit("\n".join(report + ["Stopped: the 2026 import does not reproduce the workbook."]))
        else:       # the same file again: reconciled when it went in; the book has moved on since
            report.append("2026 workbook: already imported (same file); nothing re-posted, not re-reconciled.")
        posted = import_ambrook(c, rows)
        kinds = {}
        for r in rows:
            kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
        report.append(f"Ambrook 2025: {len(rows)} rows stored ({', '.join(f'{v} {k}' for k, v in sorted(kinds.items()))}); "
                      f"{posted} entries posted to the 2025 book as Ambrook kept it.")
        if any(amb_new):
            n, probs = check_ambrook(c, rows, net_export, boxes)
            report.append(f"2025 checks: {n} ({'all pass' if not probs else str(len(probs)) + ' FAIL'}).")
            report += [f"  ! {p}" for p in probs]
            if probs:
                raise SystemExit("\n".join(report + ["Stopped: the 2025 book does not reproduce Ambrook."]))
        done, skipped = post_receipts(c, today)
        report.append(f"Receipts posted to 2026: {len(done)}" + "".join(f"\n  {d}" for d in done) +
                      "".join(f"\n  skipped {s}" for s in skipped))
        matched = match_pdfs(c, unsorted) if os.path.isdir(unsorted) else []
        register_docs(c, matched)
        hows = {}
        for m in matched:
            k = "matched" if m[5] else m[6].split(":")[0]
            hows[k] = hows.get(k, 0) + 1
        report.append(f"PDFs in unsorted/: {len(matched)} ({', '.join(f'{v} {k}' for k, v in sorted(hows.items()))}).")
        hd = herd_differences(c, today)
        seed_decisions(c, wbd, hd, matched, today)
        report.append("Herd register vs herd book: " + ("same" if not hd else "; ".join(w for _, w in hd)))
        ds = B.decisions(c)
        report.append(f"Decisions: {len(ds)} ({sum(d['status'] in ('open', 'asked') for d in ds)} open, "
                      f"{sum(d['status'] == 'waiting' for d in ds)} waiting on {B.PREPARER_SHORT} or documents, "
                      f"{sum(d['status'] in ('closed', 'answered') for d in ds)} closed).")
        for line in B.verify(c):
            report.append(f"  ! {line}")
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise
    inc26, inc25 = B.income_statement(c, 2026), B.income_statement(c, 2025)
    report.append(f"2026 now (workbook + receipts): GAAP net {B.money(inc26['net'][0])}, cash view "
                  f"{B.money(inc26['net'][1])}.  2025 (Ambrook): net {B.money(inc25['net'][0])}.")
    report.append("Bridge, Ambrook 2025 -> 1/1/26 opening:")
    report += [f"  {k}: {B.money(v)}" for k, v in B.bridge_lines(B.bridge_2025(c))]
    c.isolation_level = ""
    return c, matched, report


def move_files(src, matched, c, today):
    """Real run only: PDFs into <year>/<MM Month>/ and his inputs into _imported/, all inside receipts/."""
    moved, left = [], []
    for m in matched:
        rel = dest_of(m, c)
        a = os.path.join(src, "unsorted", m[0])
        if not rel or not os.path.exists(a):
            left.append(m[0])
            continue
        b = os.path.join(src, rel)
        if os.path.exists(b):
            left.append(f"{m[0]} (a file of that name is already in {os.path.dirname(rel)})")
            continue
        os.makedirs(os.path.dirname(b), exist_ok=True)
        os.rename(a, b)
        moved.append(rel)
    imp = os.path.join(src, IMPORTED)
    os.makedirs(imp, exist_ok=True)
    kept_wb = WB_KEPT.format(date=today.isoformat())
    for name, kept in [(WB_NAME, kept_wb)] + [(v, v) for v in AMBROOK.values()] + [(n, n) for n in NOTES_MD]:
        a, b = os.path.join(src, name), os.path.join(imp, kept)
        if os.path.exists(a) and not os.path.exists(b):
            os.rename(a, b)
    return moved, left


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--run", action="store_true")
    ap.add_argument("--today", help="YYYY-MM-DD (tests)")
    ap.add_argument("--no-proof", action="store_true", help="skip the LibreOffice recalculation (tests)")
    args = ap.parse_args()
    today = date.fromisoformat(args.today) if args.today else date.today()
    from skills import receipts as R
    src = R.out_root()
    tmp = tempfile.mkdtemp(prefix="books_import_")
    if args.dry_run:
        live = R.db_path()
        copy = os.path.join(tmp, "chip_receipts.db")
        if os.path.exists(live):
            s, d = sqlite3.connect(live), sqlite3.connect(copy)
            s.backup(d)
            s.close()
            d.close()
        os.environ["CHIP_RECEIPTS_DB"] = copy
        os.environ["CHIP_RECEIPTS_DIR"] = os.path.join(tmp, "out")
        os.makedirs(os.environ["CHIP_RECEIPTS_DIR"], exist_ok=True)
        # the workbook reader looks in the REAL folder; outputs go to the temp one
        c, matched, report = run(src, True, today, tmp)
    else:
        live = R.db_path()
        if os.path.exists(live):
            bak = f"{live}.bak_{datetime.now():%Y%m%d_%H%M%S}"
            s, d = sqlite3.connect(live), sqlite3.connect(bak)
            s.backup(d)
            s.close()
            d.close()
            print(f"Database backed up to {bak}")
        c, matched, report = run(src, False, today, tmp)
        moved, left = move_files(src, matched, c, today)
        report.append(f"Moved {len(moved)} PDFs into their year/month folders; {len(left)} stay in unsorted/.")
    from skills import books as B
    for book in (2026, 2025):
        p = B.write_workbook(c, book)
        if args.no_proof:
            report.append(f"Workbook {os.path.relpath(p, os.environ.get('CHIP_RECEIPTS_DIR') or src)} written "
                          "(not proved: --no-proof).")
            continue
        n, probs = prove_workbook(p, tmp)
        report.append(f"Workbook {os.path.relpath(p, os.environ.get('CHIP_RECEIPTS_DIR') or src)}: {n} formulas "
                      f"recalculated by LibreOffice, {'all equal code' if not probs else str(len(probs)) + ' DIFFER'}.")
        report += [f"  ! {x}" for x in probs[:20]]
    if args.dry_run:
        report.append(f"DRY RUN: nothing in syncthing changed. Temp copy and workbooks: {tmp}")
    print("\n".join(report))


if __name__ == "__main__":
    main()
