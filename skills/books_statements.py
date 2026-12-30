"""Books statements (4 Dec 2026, Phase B): profit and loss (GAAP and cash views), profit and loss by
enterprise, balance sheet, cash flows, trial balance and the Schedule F view, for any period, every
figure computed by code from the journal (skills/books.py). Plain text for Signal; a PDF (fpdf2) kept
in syncthing/receipts/<year>/Statements/; books.send_statements emails it to the admin. The model only
turns his words into a period and a list of statements.

Cash flows: the books have no bank account (every purchase is credited to owner contributions), so
the statement is sources and uses of funds. Opening-basis lines are the opening position and
accrual-only lines (depreciation, carrying value) are non-cash, so both are left out; what remains
balances entry by entry, which makes sources - uses = the change in 1010 (checks not yet deposited)
an identity. A miss is printed on the page and alerted; it never stops a statement.
"""
import os
from datetime import date

from skills import books as B

KINDS = ("pnl", "enterprises", "balance", "cash_flow", "tb", "schedule_f")
LABEL = {"pnl": "Profit and loss", "enterprises": "Profit and loss by enterprise", "balance": "Balance sheet",
         "cash_flow": "Cash flows (sources and uses of funds)", "tb": "Trial balance",
         "schedule_f": "Schedule F view (cash)"}
SHORT = {"pnl": "P&L", "enterprises": "P&L by enterprise", "balance": "Balance sheet", "cash_flow": "Cash flows",
         "tb": "Trial balance", "schedule_f": "Schedule F"}
CASH = 1010                      # checks received, not yet deposited: the only money the books hold
FONT_DIR = "/usr/share/fonts/truetype/dejavu"


def period(start=None, end=None, as_of=None, today=None):
    """(start, end, as_of) as ISO dates. No dates: this year to today. as_of alone: its year to as_of."""
    today = today or date.today()
    start, end, as_of = B._iso(start), B._iso(end), B._iso(as_of)
    if not (start or end):
        end = as_of or today.isoformat()
        start = end[:4] + "-01-01"
    start = start or (end[:4] + "-01-01")
    end = end or today.isoformat()
    if start > end:
        raise ValueError(f"the period starts ({start}) after it ends ({end})")
    return start, end, as_of or end


def _notes(c, start, end, book=None):
    """The period's caveats: undated entries it leaves out (with what they come to together), and
    2025's basis."""
    out = []
    left = B.undated_outside(c, book, start, end)
    if left:
        accts, net = B.accounts(c), {}
        for b, j, _, _ in left:
            for acct, v in c.execute("SELECT l.acct, sum(l.debit - l.credit) FROM ledger_lines l JOIN "
                                     "ledger_entries e ON e.id=l.entry WHERE e.book=? AND e.j=? GROUP BY l.acct",
                                     (b, j)):
                net[acct] = net.get(acct, 0) + v
        names = ", ".join(f"{b} J{j}" for b, j, _, _ in left)
        effect = "; ".join(f"{a} {accts[a]['name']} {'Dr' if v > 0 else 'Cr'} {B.money(abs(v))}"
                           for a, v in sorted(net.items()) if v)
        out.append(f"Not in this period because they have no date (they count only in whole-year figures): {names}"
                   + (f". Together they come to {effect}." if effect else ". Together they come to nothing."))
    if any(ln["book"] == 2025 for ln in B.lines(c, None, start, end)):
        out.append(B.TXT["stmt_note_2025"])
    return out


def _j_range(c, start, end):
    rows = c.execute("SELECT book, min(j), max(j) FROM ledger_entries WHERE (date BETWEEN ? AND ?) OR "
                     "(date IS NULL AND book BETWEEN ? AND ?) GROUP BY book ORDER BY book",
                     (start, end, int(start[:4]), int(end[:4]))).fetchall()
    return ", ".join(f"{b} J{a}-J{z}" for b, a, z in rows) or "no entries"


def pnl(c, start, end):
    inc = B.income_statement(c, None, start=start, end=end)
    return {"kind": "pnl", "rows": inc, "notes": _notes(c, start, end)}


def enterprises(c, start, end):
    """Rows (name, revenue, expense, net) in both views, Beef group subtotalled, the reported-apart enterprise on its own."""
    def row(name, **kw):
        inc = B.income_statement(c, None, start=start, end=end, **kw)
        return {"name": name, "revenue": inc["total_revenue"], "expense": inc["total_expense"], "net": inc["net"]}
    beef = [e for e, g in B.ENTERPRISES.items() if g == "Beef"]
    rest = [e for e, g in B.ENTERPRISES.items() if g != "Beef" and e not in B.REPORTED_APART]
    rows = [row(e, enterprise=e) for e in beef] + [dict(row("Beef group", group="Beef"), subtotal=True)]
    rows += [row(e + (" (closed)" if e in B.CLOSED_ENTERPRISES else ""), enterprise=e) for e in rest]
    apart = B.REPORTED_APART[0]
    cap = row(apart, enterprise=apart)
    total = B.income_statement(c, None, start=start, end=end)
    tagged = [r for r in rows if not r.get("subtotal")] + [cap]
    untagged = {k: tuple(total[f"total_{k}" if k != "net" else "net"][i] - sum(r[k][i] for r in tagged)
                         for i in (0, 1)) for k in ("revenue", "expense", "net")}
    keep = [r for r in rows if any(r["revenue"]) or any(r["expense"]) or r.get("subtotal")]
    return {"kind": "enterprises", "rows": keep, "apart": cap,
            "untagged": dict(untagged, name="Not tagged to an enterprise yet"),
            "total": {"name": "All enterprises", "revenue": total["total_revenue"],
                      "expense": total["total_expense"], "net": total["net"]},
            "notes": _notes(c, start, end)}


def balance(c, as_of):
    book = int(as_of[:4])
    bs = B.balance_sheet(c, book, as_of=as_of)
    return {"kind": "balance", "book": book, "rows": bs,
            "notes": _notes(c, f"{book}-01-01", as_of, book)
            + ([] if bs["balanced"] else ["OUT OF BALANCE: assets don't equal liabilities plus equity."])}


def tb(c, as_of):
    book = int(as_of[:4])
    bal, accts = B.balances(c, book, end=as_of), B.accounts(c)
    rows = [(a, accts[a]["name"], b["dr"], b["cr"], b["gaap"]) for a, b in bal.items() if b["dr"] or b["cr"]]
    tdr, tcr = sum(r[2] for r in rows), sum(r[3] for r in rows)
    return {"kind": "tb", "book": book, "rows": rows, "debits": tdr, "credits": tcr,
            "notes": _notes(c, f"{book}-01-01", as_of, book) + ([] if tdr == tcr else ["OUT OF BALANCE."])}


def schedule_f(c, start, end):
    return {"kind": "schedule_f", "rows": B.cash_view(c, None, start, end), "notes": _notes(c, start, end)}


def _group(acct, atype):
    """(section, label) for one account in the cash-flow statement; None for the cash account itself."""
    if acct == CASH:
        return None
    if acct == B.OWNER:
        return ("source", "Owner contributions")
    if 2300 <= acct <= 2399:
        return ("loan", "Loans")
    if atype == "Liability":
        return ("source", B.TXT["credit_source"])
    if acct in B.FORM_4797_ONLY:
        return ("source", "Assets sold")
    if atype == "Revenue":
        return ("source", "Income received")
    if acct == 3020:
        return ("use", "Owner draws (personal items)")
    if atype == "Equity":
        return ("source", "Other equity")
    if atype == "Expense":
        return ("use", "Operating costs")
    if 1900 <= acct <= 1999:
        return ("use", "Suspense and clearing")
    return ("use", "Capital purchases and stock")


def cash_flow(c, start, end):
    """Sources and uses of funds for the period (see the module docstring), with its tie check."""
    accts = B.accounts(c)
    src, use, by_fund, detail = {}, {}, {}, {}
    loans_in = loans_out = cash = financed = 0
    entries = {}
    for ln in B.lines(c, None, start, end):
        if ln["basis"] in ("Opening", "Accrual only"):
            continue
        entries.setdefault(ln["entry"], []).append(ln)
        g = _group(ln["acct"], accts[ln["acct"]]["type"])
        if g is None:
            cash += ln["debit"] - ln["credit"]
            continue
        sec, label = g
        if sec == "loan":
            loans_in += ln["credit"]
            loans_out += ln["debit"]
        elif sec == "source":
            src[label] = src.get(label, 0) + ln["credit"] - ln["debit"]
            if label == "Owner contributions":
                f = ln["funding"] or "Not shown"
                by_fund[f] = by_fund.get(f, 0) + ln["credit"] - ln["debit"]
        else:
            use[label] = use.get(label, 0) + ln["debit"] - ln["credit"]
            k = (label, ln["acct"], accts[ln["acct"]]["name"])
            detail[k] = detail.get(k, 0) + ln["debit"] - ln["credit"]
    for lns in entries.values():       # bought with the lender's money directly: no funds passed through
        fin = sum(ln["credit"] for ln in lns if 2300 <= ln["acct"] <= 2399)
        cap = sum(ln["debit"] for ln in lns if 1100 <= ln["acct"] <= 1799)
        financed += min(fin, cap)
    if loans_in:
        src["Loans received"] = loans_in
    if loans_out:
        use["Loan principal paid"] = loans_out
    ts, tu = sum(src.values()), sum(use.values())
    notes = _notes(c, start, end)
    if financed:
        notes.append(f"{B.money(financed)} of the capital purchases was financed directly by the lender: it is in "
                     "both Loans received and Capital purchases, though no money passed through the books.")
    tie = ts - tu == cash
    if not tie:
        notes.append(f"CHECK: sources less uses ({B.money(ts - tu)}) doesn't equal the change in checks on hand "
                     f"({B.money(cash)}); an entry's lines don't balance outside its opening/accrual lines.")
    return {"kind": "cash_flow", "sources": src, "uses": use, "by_funding": by_fund, "detail": detail,
            "total_sources": ts, "total_uses": tu, "change_in_cash": cash, "tie": tie, "financed": financed,
            "notes": notes}


def build(c, kinds, start=None, end=None, as_of=None, today=None):
    """{'start','end','as_of','jrange','statements':[...]} for the kinds asked (in KINDS order)."""
    start, end, as_of = period(start, end, as_of, today)
    want = [k for k in KINDS if k in (kinds or KINDS)] or list(KINDS)
    out = []
    for k in want:
        if k == "pnl":
            out.append(pnl(c, start, end))
        elif k == "enterprises":
            out.append(enterprises(c, start, end))
        elif k == "balance":
            out.append(balance(c, as_of))
        elif k == "cash_flow":
            out.append(cash_flow(c, start, end))
        elif k == "tb":
            out.append(tb(c, as_of))
        elif k == "schedule_f":
            out.append(schedule_f(c, start, end))
    return {"start": start, "end": end, "as_of": as_of, "jrange": _j_range(c, start, end), "statements": out,
            "open_d": len(B.decisions(c, "open"))}


def period_text(s):
    return B.period_label(None, s["start"], s["end"])


def _asof_text(s):
    return f"{B._d(s['as_of']):%-d %b %Y}"


# ─── plain text (Signal) ──────────────────────────────────────────────────────

def text(s, view="both"):
    m, out, said = B.money, [], set()
    for st in s["statements"]:
        k = st["kind"]
        if k == "pnl":
            inc = st["rows"]
            out.append(f"{LABEL[k]}, {period_text(s)} (GAAP accrual | cash view):")
            for a, name, g, cs in inc["revenue"] + inc["expense"]:
                if g or cs:
                    out.append(f"  {a} {name}: {m(g)} | {m(cs)}")
            out.append(f"  Revenue {m(inc['total_revenue'][0])} | {m(inc['total_revenue'][1])}; "
                       f"expenses {m(inc['total_expense'][0])} | {m(inc['total_expense'][1])}")
            out.append(f"  Net {m(inc['net'][0])} | {m(inc['net'][1])}")
        elif k == "enterprises":
            out.append(f"{LABEL[k]}, {period_text(s)} (net, GAAP | cash):")
            for r in st["rows"] + [st["apart"], st["untagged"], st["total"]]:
                if any(r["net"]) or r is st["total"]:
                    out.append(f"  {r['name']}: {m(r['net'][0])} | {m(r['net'][1])}")
        elif k == "balance":
            bs = st["rows"]
            out.append(f"{LABEL[k]} as of {_asof_text(s)} (GAAP, at cost):")
            out += [f"  {a} {n}: {m(v)}" for a, n, v in bs["assets"] if v]
            out.append(f"  Total assets {m(bs['total_assets'])}")
            out += [f"  {a} {n}: {m(v)}" for a, n, v in bs["liabilities"] if v]
            out += [f"  {a} {n}: {m(v)}" for a, n, v in bs["equity"] if v]
            out.append(f"  Net income to date {m(bs['net'])}; liabilities {m(bs['total_liabilities'])}, equity "
                       f"{m(bs['total_equity'])}")
        elif k == "cash_flow":
            out.append(f"{LABEL[k]}, {period_text(s)}:")
            out += [f"  + {n}: {m(v)}" for n, v in st["sources"].items() if v]
            out += [f"  - {n}: {m(v)}" for n, v in st["uses"].items() if v]
            out.append(f"  Change in checks on hand {m(st['change_in_cash'])}"
                       + ("" if st["tie"] else " (DOESN'T TIE - see the note)"))
        elif k == "tb":
            out.append(f"{LABEL[k]}, {st['book']} book through {_asof_text(s)} (GAAP, Dr +):")
            out += [f"  {a} {n}: {m(bal)}" for a, n, dr, cr, bal in st["rows"] if bal]
            out.append(f"  Debits {m(st['debits'])}, credits {m(st['credits'])}")
        elif k == "schedule_f":
            cv = st["rows"]
            out.append(f"{LABEL[k]}, {period_text(s)}:")
            out += [f"  Income {a} {n}: {m(v)}" for a, n, v in cv["revenue"] if v]
            out += [f"  Line {ln or '?'} {n}: {m(v)}" for ln, a, n, v in cv["expense"] if v]
            out.append(f"  Expenses before depreciation {m(cv['total_expense'])}; net {m(cv['net'])}")
        for n in st["notes"]:
            if n not in said:
                said.add(n)
                out.append(f"  Note: {n}")
    out.append(f"From the journal ({s['jrange']}); {s['open_d']} decision(s) still open.")
    return "\n".join(out)


# ─── PDF ──────────────────────────────────────────────────────────────────────

def file_name(s):
    kinds = [st["kind"] for st in s["statements"]]
    what = "Statements" if len(kinds) > 2 else " and ".join(SHORT[k] for k in kinds)
    if set(kinds) <= {"balance", "tb"}:
        when = s["as_of"]
    else:
        when = f"{s['start']} to {s['end']}"
    return f"{B.WB_PREFIX} {what} {when}.pdf"


def save_path(s):
    return os.path.join(B.R.out_root(), s["end"][:4], "Statements", file_name(s))


def render_pdf(s, path=None):
    """Write the statements as a PDF (one statement a page). Returns the path."""
    from fpdf import FPDF

    class Doc(FPDF):
        def footer(self):
            self.set_y(-14)
            self.set_font("DejaVu", "", 7)
            self.set_text_color(120, 120, 120)
            self.cell(0, 4, f"Prepared by Chip from the journal ({s['jrange']}); every figure computed by code. "
                            f"{s['open_d']} decision(s) open. Page {self.page_no()}.", align="L")
            self.set_text_color(0, 0, 0)

    path = path or save_path(s)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    m = B.money
    pdf = Doc(format="letter")
    pdf.set_auto_page_break(True, margin=18)
    pdf.add_font("DejaVu", "", os.path.join(FONT_DIR, "DejaVuSans.ttf"))
    pdf.add_font("DejaVu", "B", os.path.join(FONT_DIR, "DejaVuSans-Bold.ttf"))
    W = pdf.w - 2 * pdf.l_margin

    def head(title, sub):
        pdf.add_page()
        pdf.set_font("DejaVu", "B", 14)
        pdf.cell(W, 8, title, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("DejaVu", "", 9)
        pdf.set_text_color(90, 90, 90)
        pdf.multi_cell(W, 4.5, sub, new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)
        pdf.ln(3)

    def cols(*heads, widths):
        pdf.set_font("DejaVu", "B", 9)
        for h, w in zip(heads, widths):
            pdf.cell(w, 6, h, border="B", align="L" if w == widths[0] else "R")
        pdf.ln()

    def row(cells, widths, bold=False, top=False):
        pdf.set_font("DejaVu", "B" if bold else "", 9)
        for i, (v, w) in enumerate(zip(cells, widths)):
            pdf.cell(w, 5.5, v, border="T" if top else 0, align="L" if i == 0 else "R")
        pdf.ln()

    def notes(st):
        if not st["notes"]:
            return
        pdf.ln(3)
        pdf.set_font("DejaVu", "", 8)
        pdf.set_text_color(90, 90, 90)
        for n in st["notes"]:
            pdf.multi_cell(W, 4.2, n, new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)

    basis_pl = "GAAP accrual and the modified-cash (Schedule F) view side by side"
    for st in s["statements"]:
        k = st["kind"]
        if k == "pnl":
            inc = st["rows"]
            head(LABEL[k], f"{period_text(s)}. {basis_pl}.")
            wd = (W * 0.56, W * 0.22, W * 0.22)
            cols("Account", "GAAP", "Cash view", widths=wd)
            for label, part, tot in (("Revenue", "revenue", "total_revenue"), ("Expenses", "expense", "total_expense")):
                row([label, "", ""], wd, bold=True)
                for a, name, g, cs in inc[part]:
                    if g or cs:
                        row([f"  {a} {name}", m(g), m(cs)], wd)
                row([f"Total {label.lower()}", m(inc[tot][0]), m(inc[tot][1])], wd, bold=True, top=True)
                pdf.ln(2)
            row(["Net profit (loss)", m(inc["net"][0]), m(inc["net"][1])], wd, bold=True, top=True)
        elif k == "enterprises":
            head(LABEL[k], f"{period_text(s)}. Net by enterprise; the Beef group is subtotalled and "
                           f"{B.REPORTED_APART[0]} is reported apart, never spread.")
            wd = (W * 0.34, W * 0.165, W * 0.165, W * 0.165, W * 0.165)
            cols("Enterprise", "Revenue", "Expenses", "Net GAAP", "Net cash", widths=wd)
            for r in st["rows"]:
                row([("" if r.get("subtotal") else "  ") + r["name"], m(r["revenue"][0]), m(r["expense"][0]),
                     m(r["net"][0]), m(r["net"][1])], wd, bold=bool(r.get("subtotal")), top=bool(r.get("subtotal")))
            pdf.ln(2)
            for r in (st["apart"], st["untagged"]):
                row([r["name"], m(r["revenue"][0]), m(r["expense"][0]), m(r["net"][0]), m(r["net"][1])], wd)
            t = st["total"]
            row([t["name"], m(t["revenue"][0]), m(t["expense"][0]), m(t["net"][0]), m(t["net"][1])], wd,
                bold=True, top=True)
        elif k == "balance":
            bs = st["rows"]
            head(LABEL[k], f"As of {_asof_text(s)}, {st['book']} book. GAAP, at cost; {B.TXT['stmt_balance_scope']}")
            wd = (W * 0.75, W * 0.25)
            cols("Account", "Amount", widths=wd)
            for label, part, tot in (("Assets", "assets", "total_assets"), ("Liabilities", "liabilities",
                                                                             "total_liabilities")):
                row([label, ""], wd, bold=True)
                for a, n, v in bs[part]:
                    if v:
                        row([f"  {a} {n}", m(v)], wd)
                row([f"Total {label.lower()}", m(bs[tot])], wd, bold=True, top=True)
                pdf.ln(2)
            row(["Equity", ""], wd, bold=True)
            for a, n, v in bs["equity"]:
                if v:
                    row([f"  {a} {n}", m(v)], wd)
            row(["  Net income to date", m(bs["net"])], wd)
            row(["Total equity", m(bs["total_equity"])], wd, bold=True, top=True)
            row(["Liabilities and equity", m(bs["total_liabilities"] + bs["total_equity"])], wd, bold=True, top=True)
        elif k == "cash_flow":
            head(LABEL[k], f"{period_text(s)}. The books hold no bank account: purchases are paid personally and "
                           "credited to owner contributions. Opening balances and non-cash (accrual) lines are left out.")
            wd = (W * 0.75, W * 0.25)
            cols("", "Amount", widths=wd)
            row(["Sources of funds", ""], wd, bold=True)
            for n, v in st["sources"].items():
                if v:
                    row([f"  {n}", m(v)], wd)
                    if n == "Owner contributions":
                        for f, fv in sorted(st["by_funding"].items(), key=lambda x: -x[1]):
                            if fv:
                                row([f"      {f}", m(fv)], wd)
            row(["Total sources", m(st["total_sources"])], wd, bold=True, top=True)
            pdf.ln(2)
            row(["Uses of funds", ""], wd, bold=True)
            for n, v in st["uses"].items():
                if v:
                    row([f"  {n}", m(v)], wd)
                    for (lab, a, an), dv in sorted(st["detail"].items()):
                        if lab == n and dv:
                            row([f"      {a} {an}", m(dv)], wd)
            row(["Total uses", m(st["total_uses"])], wd, bold=True, top=True)
            pdf.ln(2)
            row(["Change in checks on hand (1010)", m(st["change_in_cash"])], wd, bold=True, top=True)
        elif k == "tb":
            head(LABEL[k], f"{st['book']} book through {_asof_text(s)}. GAAP; debits and credits.")
            wd = (W * 0.52, W * 0.16, W * 0.16, W * 0.16)
            cols("Account", "Debits", "Credits", "Balance", widths=wd)
            for a, n, dr, cr, bal in st["rows"]:
                row([f"{a} {n}", m(dr), m(cr), m(bal)], wd)
            row(["Totals", m(st["debits"]), m(st["credits"]), ""], wd, bold=True, top=True)
        elif k == "schedule_f":
            cv = st["rows"]
            head(LABEL[k], f"{period_text(s)}. The modified-cash view by Schedule F line; Schedule C ({B.TXT['schedule_c_word']}) "
                           f"and GAAP-only accounts left out. Tax depreciation is {B.PREPARER}'s.")
            wd = (W * 0.75, W * 0.25)
            cols("Line", "Amount", widths=wd)
            row(["Income", ""], wd, bold=True)
            for a, n, v in cv["revenue"]:
                if v:
                    row([f"  {a} {n}", m(v)], wd)
            row(["Expenses", ""], wd, bold=True)
            for ln, a, n, v in cv["expense"]:
                if v:
                    row([f"  Line {ln or '?'}: {n}", m(v)], wd)
            row(["Total expenses before depreciation", m(cv["total_expense"])], wd, bold=True, top=True)
            row(["Net", m(cv["net"])], wd, bold=True, top=True)
        notes(st)
    tmp = path + ".part"
    pdf.output(tmp)
    os.replace(tmp, path)
    return path


# ─── the monthly email's books section (receipts.report_facts / report_text) ──

def month_bounds(year, month=None):
    import calendar
    if not month:
        return f"{year}-01-01", f"{year}-12-31"
    return f"{year}-{month:02d}-01", f"{year}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"


def month_summary(c, year, month=None):
    """The books for a month (or year): the period and the year to date in both views, the same period last
    year, net by enterprise for the year to date, open decisions. Every figure from the journal."""
    s0, s1 = month_bounds(year, month)
    y0 = f"{year}-01-01"

    def nets(a, b):
        inc = B.income_statement(c, None, start=a, end=b)
        return {"revenue": inc["total_revenue"], "expense": inc["total_expense"], "net": inc["net"]}
    ly0, ly1 = month_bounds(year - 1, month)
    has_ly = bool(B.lines(c, None, ly0, ly1))
    ent = enterprises(c, y0, s1)
    return {"period": nets(s0, s1), "ytd": nets(y0, s1) if month else None,
            "last_year": nets(ly0, ly1) if has_ly else None, "last_year_2025": year - 1 == 2025,
            "enterprises": ent, "open_d": len(B.decisions(c, "open")), "notes": _notes(c, s0, s1),
            "start": s0, "end": s1, "ytd_start": y0, "checklist": B.checklist(c, year, month)}


def summary_lines(m, label):
    """Plain-text lines for the email."""
    mo = B.money
    p = m["period"]
    out = ["The books (from the journal; GAAP accrual | cash view):",
           f"- {label}: revenue {mo(p['revenue'][0])} | {mo(p['revenue'][1])}; expenses {mo(p['expense'][0])} | "
           f"{mo(p['expense'][1])}; net {mo(p['net'][0])} | {mo(p['net'][1])}"]
    if m["ytd"]:
        y = m["ytd"]
        out.append(f"- Year to date: revenue {mo(y['revenue'][0])} | {mo(y['revenue'][1])}; net {mo(y['net'][0])} | "
                   f"{mo(y['net'][1])}")
    if m["last_year"]:
        ly = m["last_year"]
        yr = m["start"][:4]
        out.append(f"- {label.replace(yr, str(int(yr) - 1))}: net {mo(ly['net'][0])} | {mo(ly['net'][1])}"
                   + (B.TXT["stmt_last_year_2025"] if m["last_year_2025"] else ""))
    e = m["enterprises"]
    rows = [r for r in e["rows"] + [e["apart"]] if any(r["net"])]
    if rows:
        out.append("- By enterprise, year to date (net GAAP): " + "; ".join(f"{r['name']} {mo(r['net'][0])}"
                                                                          for r in rows))
    if any(e["untagged"]["net"]):
        out.append(f"- Not tagged to an enterprise yet: {mo(e['untagged']['net'][0])} net")
    out += [f"- {n}" for n in m["notes"]]
    if m.get("checklist"):
        out += ["", "Month-end checklist:"] + [f"- [{'done' if ok else 'to do'}] {t}" for ok, t in m["checklist"]]
    else:
        out.append(f"- Open decisions: {m['open_d']}" + (" (Chip asks them a few at a time)" if m["open_d"] else ""))
    return out
