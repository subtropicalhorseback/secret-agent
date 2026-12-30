"""
skills/project_model.py — Monte Carlo project-finance model of the ranch's cattle options
==========================================================================================
Built 15 Dec 2026 (FIX-0019, build track; replaces FIX-0018's generic buy-in model).

One tool, run_project_model: 10 years, annual steps, four options run on the SAME input
draws (common random numbers, so "A beats B" is a fair comparison):
  A  keep the herd: home-raised market animals sold as shares, heifer calves retained up to a cow ceiling
     (else sold at weaning), bought feeders fill the rest
  B  sell the breeders now (their sale value is real cash), bought feeders only, full capacity
  C  A plus embryo transfer and AI to a premium breed, the original cows sold later
  D  commercial cow-calf: the same herd, every calf sold at weaning, no feeders unless switched on
  The years and limits of each option are config (books.yaml project_model).

Real data, READ-ONLY (never books.connect(): it runs schema and migrations):
  * the books (receipts DB, mode=ro): asset register via books.register / books.depreciation, loans
    (23xx), P&L by enterprise, owner contributions; the breeders' cost basis (register rows, else the
    journal line naming the tag)
  * the herd book (herd store, mode=ro): active cattle, sex, birth -> roles and ages at exposure
  * equipment package: register rows matched by KEYWORD (a pending row with no cost = ASSUMED; once a
    booked row with a cost appears, it is used automatically)
Defaults (ranges from the owner's documents, or ASSUMED) live
below; the data-side override file data/project_model/inputs.yaml (gitignored; written as a template
on first run; CHIP_PROJECT_MODEL_CONFIG points elsewhere) changes any of them without a code change.
Opportunity basis: breeders kept are charged at their sale value at the start and credited at their
market value at the end; the equipment package is sunk in the incremental view and carried in the
whole-ranch view (cash-paid part at the start, the note's payments through its end year).
No household names here: animals are read from the herd book, names from the books.
"""
import asyncio
import base64
import copy
import io
import os
import re
import sqlite3
import sys
import time
from datetime import date, datetime

import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from chip_config import WORKSPACE  # noqa: E402
from skills import books_config  # noqa: E402

CONFIG_DEFAULT = f"{WORKSPACE}/data/project_model/inputs.yaml"
OPTION_KEYS = ("A", "B", "C", "D")
COLORS = {"A": "#0072B2", "B": "#E69F00", "C": "#009E73", "D": "#CC79A7"}   # Okabe-Ito, colour-blind safe
SEND_FILE = None        # tests replace it; else coordinator.send_signal_file
INGEST = None           # tests replace it; else documents.ingest_produced

# The model's inputs and defaults are the owner's figures: config/books.yaml project_model (gitignored;
# shape and invented values in config/books.example.yaml). INPUTS: name -> [low, mode, high, unit, source, label].
_PM = books_config.load()["project_model"]
INPUTS = {k: list(v) for k, v in _PM["inputs"].items()}
DEFAULTS = copy.deepcopy(_PM["defaults"])
DEFAULTS["inputs"] = {k: v[:3] for k, v in INPUTS.items()}
PM_TXT = _PM["text"]


# ─── config ──────────────────────────────────────────────────────────────────

def config_path():
    return os.getenv("CHIP_PROJECT_MODEL_CONFIG") or CONFIG_DEFAULT


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def load_config(overrides=None, write_template=True):
    """Defaults <- the data-side file (template written if absent) <- the tool call's overrides."""
    import yaml
    cfg, p = copy.deepcopy(DEFAULTS), config_path()
    if os.path.exists(p):
        try:
            cfg = _merge(cfg, yaml.safe_load(open(p)) or {})
        except Exception as e:
            cfg["_config_error"] = f"{os.path.basename(p)} not read: {e}"
    elif write_template:
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write("# project_model inputs: edit any value; [low, mode, high] for uncertain inputs.\n"
                        "# animals: {tag: role} with role breeder | herd_sire | extra_bull | market | keep\n")
                yaml.safe_dump(DEFAULTS, f, sort_keys=False)
        except Exception:
            pass
    cfg = _merge(cfg, overrides or {})
    for k, v in list(cfg["inputs"].items()):
        if isinstance(v, dict):
            v = [v.get("low"), v.get("mode"), v.get("high")]
        lo, mo, hi = sorted(float(x) for x in v)
        cfg["inputs"][k] = [lo, mo, hi]
    cfg["herd"]["restoration_acres"] = {int(k): float(v) for k, v in cfg["herd"]["restoration_acres"].items()}
    return cfg


def years_of(cfg):
    return list(range(int(cfg["start_year"]), int(cfg["start_year"]) + int(cfg["years"])))


# ─── real data (read-only) ───────────────────────────────────────────────────

def _ro(path):
    if not path or not os.path.exists(path):
        return None
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def _date(s):
    s = str(s or "").strip()
    for fmt, n in (("%Y-%m-%d", 10), ("%Y-%m", 7)):
        try:
            d = datetime.strptime(s[:n], fmt).date()
            return d if n == 10 else d.replace(day=15)
        except ValueError:
            continue
    return None


def _months(born, at):
    return (at.year - born.year) * 12 + at.month - born.month + (at.day - born.day) / 30.0


def _tag_pat(tag):
    t = re.escape(str(tag))
    return re.compile(rf"#{t}(?!\w)" if str(tag).isdigit() else rf"(?<![\w#]){t}(?!\w)", re.I)


def read_herd(cfg):
    from skills.herd import store
    out, gaps = [], []
    c = store._read_only()
    if c is None:
        return out, ["herd book not available: no animals read"]
    try:
        rows = [dict(r) for r in c.execute("SELECT * FROM animals WHERE status='active'")]
    finally:
        c.close()
    roles = {str(k): v for k, v in (cfg.get("animals") or {}).items()}
    cattle = [r for r in rows if (r.get("species") or "").lower() == "cattle"]
    bulls = sorted([r for r in cattle if (r.get("sex") or "").lower() == "bull"],
                   key=lambda r: _date(r.get("birth")) or date(1900, 1, 1))
    for r in cattle:
        sex = (r.get("sex") or "").lower()
        role = ("breeder" if sex in ("heifer", "cow") else
                "herd_sire" if bulls and r is bulls[0] else "extra_bull" if sex == "bull" else "keep")
        role = roles.get(str(r["tag"]), role)
        born = _date(r.get("birth"))
        if born is None:
            gaps.append(f"tag {r['tag']}: no birth date in the herd book; age ASSUMED 12 months")
            born = date(int(cfg["start_year"]) - 1, int(cfg["herd"]["exposure_month"]), 1)
        out.append({"tag": str(r["tag"]), "name": r.get("name") or "", "sex": sex, "breed": r.get("breed") or "",
                    "birth": born, "role": role})
    return out, gaps


def read_books(cfg, animals):
    """Register, loans, P&L, owner contributions, breeder basis and equipment matches. Never writes."""
    from skills import books as B, receipts as R
    yr = int(cfg["start_year"]) - 1
    info = {"register": [], "loans": [], "pnl": {}, "owner": None, "equipment": {}, "basis": {}, "gaps": [],
            "book": yr, "db": False}
    c = _ro(R.db_path())
    if c is None:
        info["gaps"].append("books not available: register, loans and basis are ASSUMED")
    else:
        info["db"] = True
        try:
            info["register"] = B.register(c, yr)
            info["loans"] = B.loans(c, yr)
            for b in (yr - 1, yr):
                try:
                    info["pnl"][b] = {"all": B.income_statement(c, b)["net"][0],
                                      "beef": B.income_statement(c, b, group="Beef")["net"][0]}
                except Exception as e:
                    info["gaps"].append(f"P&L {b} not read: {type(e).__name__}")
            try:
                info["owner"] = B.funding(c, yr)["total"]
            except Exception:
                pass
            for a in animals:
                if a["role"] not in ("breeder", "herd_sire", "extra_bull"):
                    continue
                pat = _tag_pat(a["tag"])
                rows = [r for r in info["register"] if r.get("acct") == 1500 and r.get("cost") and pat.search(r["name"] or "")]
                if rows:
                    r = rows[0]
                    n = max(1, sum(1 for x in animals if _tag_pat(x["tag"]).search(r["name"] or "")))
                    info["basis"][a["tag"]] = {"cost": r["cost"] / 100.0 / n, "source": "register", "row": r}
                    continue
                cost = 0
                for e in c.execute("SELECT id, j, description FROM ledger_entries WHERE book=?", (yr,)):
                    if pat.search(e["description"] or ""):
                        cost = sum(ln["debit"] for ln in c.execute(
                            "SELECT debit FROM ledger_lines WHERE entry=? AND acct IN (1200,1500)", (e["id"],)))
                        if cost:
                            info["basis"][a["tag"]] = {"cost": cost / 100.0, "source": f"journal J{e['j']} (no register row)"}
                            info["gaps"].append(f"tag {a['tag']}: no register row; cost from journal J{e['j']}")
                            break
                if not cost:
                    info["gaps"].append(f"tag {a['tag']}: no register row or journal cost; basis ASSUMED")
        finally:
            c.close()
    # equipment package: booked register rows with a cost, matched by keyword; else ASSUMED
    eq = cfg["equipment"]
    known, assumed = 0.0, {}
    for k, it in eq["items"].items():
        hit = [r for r in info["register"] if r.get("status") == "booked" and r.get("cost")
               and any(w.lower() in (r.get("name") or "").lower() for w in it["match"])]
        if hit:
            info["equipment"][k] = {"cost": sum(r["cost"] for r in hit) / 100.0, "source": "register",
                                    "rows": hit, "life": it["life"], "financed": it["financed"]}
            known += info["equipment"][k]["cost"]
        else:
            assumed[k] = float(it["assumed"])
    scale = max(0.0, float(eq["package_total"]) - known) / sum(assumed.values()) if assumed else 1.0
    for k, v in assumed.items():
        it = eq["items"][k]
        pend = [r for r in info["register"] if r.get("status") == "pending"
                and any(w.lower() in (r.get("name") or "").lower() for w in it["match"])]
        info["equipment"][k] = {"cost": round(v * scale, 2), "life": it["life"], "financed": it["financed"],
                                "source": "ASSUMED (package total less booked items" +
                                          ("; register row pending)" if pend else "; no register row)")}
    # the equipment note: a loan account naming it, with a balance, gives the principal
    note = dict(cfg["note"])
    note["source"] = "ASSUMED: financed items' cost, terms not in the books"
    fin = sum(v["cost"] for v in info["equipment"].values() if v["financed"])
    note_p = note.get("principal")
    for ln in info["loans"]:
        if any(w.lower() in (ln.get("name") or "").lower() for w in note["match"]) and ln.get("balance", 0) > 0:
            note_p, note["source"] = ln["balance"] / 100.0, f"books ({ln['acct']} balance)"
    if note.get("principal") is not None:
        note["source"] = "data file"
    note["principal"] = float(note_p if note_p is not None else fin)
    info["note"] = note
    return info


# ─── inputs ──────────────────────────────────────────────────────────────────

def _sample(rng, lo, mo, hi, n, kind):
    if hi <= lo:
        return np.full(n, lo)
    if kind == "triangular":
        return rng.triangular(lo, min(max(mo, lo), hi), hi, n)
    a = 1 + 4 * (mo - lo) / (hi - lo)
    b = 1 + 4 * (hi - mo) / (hi - lo)
    return lo + rng.beta(a, b, n) * (hi - lo)


def draw_inputs(cfg, n, rng):
    return {k: _sample(rng, *cfg["inputs"][k], n, cfg["distribution"]) for k in sorted(cfg["inputs"])}


def quantiles(cfg):
    """P10/P50/P90 of each input's distribution (fixed sample, so the tornado is deterministic)."""
    rng = np.random.default_rng(12345)
    return {k: np.quantile(_sample(rng, *cfg["inputs"][k], 40000, cfg["distribution"]), [0.1, 0.5, 0.9])
            for k in sorted(cfg["inputs"])}


# ─── the engine ──────────────────────────────────────────────────────────────

def _bino(rng, n, p):
    n = np.maximum(n, 0.0)
    p = np.clip(p, 0.0, 1.0)
    if rng is None:
        return n * p
    return rng.binomial(np.rint(n).astype(np.int64), p).astype(float)


def _harvest_year(born, cfg):
    for y in years_of(cfg):
        if _months(born, date(y, 10, 15)) >= cfg["herd"]["min_harvest_months"]:
            return y
    return None


def _steer_sale(rng, n, D, H, price_key):
    """n finished steers: shares with prob sell_through, else the cash fed-cattle market."""
    shares = _bino(rng, n, D["sell_through"])
    cash = n - shares
    rev = shares * D["hanging_wt"] * D[price_key] + cash * D["hanging_wt"] / H["dress"] * D["fed_price_lb"]
    cost = shares * D["processing_head"] + n * D["grain_cost_head"]
    return rev, cost


def simulate(opt, D, cfg, ctx, rng=None):
    """One option over the draws D (each an (N,) array). rng=None = expected values (tornado).
    Returns per-year (N, T) arrays: cf (incremental operating cash), dep (kept breeders' depreciation),
    whole_extra (cash only in the whole-ranch view: breeders sold for B), head; cf0 (opportunity) and
    terminal (herd value at the end, already inside the last cf)."""
    H, yrs = cfg["herd"], years_of(cfg)
    N, T = len(D["discount"]), len(yrs)
    Z = lambda: np.zeros(N)  # noqa: E731
    cf, dep, head_t, extra = np.zeros((N, T)), np.zeros((N, T)), np.zeros((N, T)), np.zeros((N, T))
    breeders = [a for a in ctx["animals"] if a["role"] in ("breeder", "herd_sire", "extra_bull")]
    heifers = [a for a in breeders if a["role"] == "breeder"]
    sire = next((a for a in breeders if a["role"] == "herd_sire"), None)
    extras = [a for a in breeders if a["role"] == "extra_bull"]
    v0 = len(heifers) * D["heifer_value"] + (len(extras) + (1 if sire else 0)) * D["bull_value"]
    keep = opt.get("breeders", "keep") == "keep"
    cf0 = -v0 if keep else Z()
    if not keep:
        extra[:, 0] += v0
        basis = sum(ctx["basis"].get(a["tag"], {}).get("cost", float(cfg["inputs"]["heifer_value"][1]))
                    for a in breeders)
        dep[:, 0] -= v0 - basis          # B's sale: a gain is taxed (negative "depreciation" = taxable)
    # first exposure by heifer age; depreciation of kept breeders (register terms, else ASSUMED)
    first = {}
    for a in heifers:
        for y in yrs:
            m = _months(a["birth"], date(y, int(H["exposure_month"]), 1))
            if m >= H["min_heifer_months"]:
                key = (y, m < H["young_heifer_months"])
                first[key] = first.get(key, 0) + 1
                break
    if keep:
        from skills import books as B
        for a in breeders:
            bs = ctx["basis"].get(a["tag"])
            if not bs:
                continue
            r = bs.get("row") or {}
            fy = min([y for (y, _) in first] or [yrs[0]]) + 1
            row = {"cost": int(bs["cost"] * 100), "in_service": r.get("in_service") or f"{fy}-01-15",
                   "life_years": r.get("life_years") or H["breeding_life"], "disposed": None}
            for t, y in enumerate(yrs):
                dep[:, t] += _dep_year(row, y)
    if not keep:
        heifers, sire, extras, first = [], None, [], {}
    groups = {"o": Z(), "e": Z()}           # cows that have calved / are bred: o = all but ET-derived, e = ET-derived
    pend = []                               # (first-calf, cows, group, kind) pregnancies calving next winter
    repl = {}                               # (year, group) -> first-time heifers to expose
    steers_next = {}                        # harvest year -> (count, elite?)
    sire_on = sire is not None
    sire_age_ref = sire["birth"] if sire else None
    sire_start = yrs[0]
    au = H["au"]
    et_year, ai_from, sell_orig = opt.get("et_year"), opt.get("ai_from"), opt.get("sell_originals")
    term = Z()
    for t, y in enumerate(yrs):
        rev, cost, head = Z(), Z(), Z()
        if t == 0 and extras:
            rev += len(extras) * D["bull_value"]          # extra bulls sold after the first season
        # 1. calves born this winter, weaned this fall
        for pf, pc, g, kind in pend:
            live = _bino(rng, pf, 1 - D["calf_loss"] * H["first_calf_loss_mult"]) + _bino(rng, pc, 1 - D["calf_loss"])
            if g == "o" and sell_orig and y == sell_orig:
                bred = pf + pc
                rev += live * D["pair_value"] + (bred - live) * D["cull_cow"]
                groups["o"] = np.maximum(groups["o"] - bred, 0)
                continue
            head += live * 0.3
            if kind == "et":
                repl[(y + 1, "e")] = repl.get((y + 1, "e"), Z()) + live
                continue
            st = _bino(rng, live, 0.5)
            hf = live - st
            if opt.get("calves") == "wean":
                rev += st * D["weaned_price"]
            else:
                c, el = steers_next.get(y + 1, (Z(), kind == "f1"))
                steers_next[y + 1] = (c + st, el)
            if opt.get("heifer_calves") == "retain" and kind != "f1":
                room = np.maximum(H["cow_herd_max"] - groups["o"] - groups["e"] - repl.get((y + 1, "o"), Z()), 0)
                kept = np.minimum(hf, room)
                repl[(y + 1, "o")] = repl.get((y + 1, "o"), Z()) + kept
                hf = hf - kept
            rev += hf * D["weaned_price"]
        pend = []
        # 2. deaths among the cows
        for g in groups:
            dead = _bino(rng, groups[g], D["death_loss"])
            groups[g] = groups[g] - dead
        # 3. the sire: replaced every sire_years; none once AI takes over
        if sire_on and ai_from and y >= ai_from:
            rev += D["cull_bull"]
            sire_on = False
        elif sire_on and y - sire_start >= H["sire_years"]:
            rev += D["cull_bull"]
            cost += D["bull_cost"]
            sire_start, sire_age_ref = y, None
        # 4. exposure this spring
        exp_day = date(y, int(H["exposure_month"]), 1)
        bf = D["yearling_bull"] if (sire_age_ref and _months(sire_age_ref, exp_day) < H["yearling_bull_months"]) else 1.0
        new = {g: (first.get((y, False), 0) if g == "o" else 0) + repl.pop((y, g), Z()) for g in ("o", "e")}
        young = first.get((y, True), 0)
        ai = bool(ai_from and y >= ai_from)
        if sire_on and not ai and (groups["o"] + groups["e"] + sum(new.values()) + young).max() > 0:
            cost += D["bse_cost"]
        for g in ("o", "e"):
            n_new, n_young, n_cow = new[g], (young if g == "o" else 0), groups[g]
            exposed = n_new + n_young + n_cow
            if not np.any(exposed > 0):
                continue
            if ai:
                p2 = 1 - (1 - D["ai_rate"]) ** 2
                cost += exposed * (2 - D["ai_rate"]) * D["ai_cost"]
                pf = _bino(rng, n_new, p2 * 0.95) + _bino(rng, n_young, p2 * D["young_heifer"])
                pc = _bino(rng, n_cow, p2)
                pend.append((pf, pc, g, "f1"))
            elif sire_on:
                if et_year and y == et_year and g == "o":
                    cost += n_cow * D["et_cost"]
                    pe = _bino(rng, n_cow, D["et_rate"])
                    pend.append((Z(), pe, g, "et"))
                    n_cow = n_cow - pe
                    pc = _bino(rng, n_cow, D["conc_cow"] * bf)
                    pf = _bino(rng, n_new, D["conc_heifer"] * bf) + _bino(rng, n_young, D["conc_heifer"] * D["young_heifer"] * bf)
                    pend.append((pf, pc, g, "nat"))
                    groups[g] = pe + pf + pc
                    rev += (exposed - pe - pf - pc) * D["cull_cow"]
                    continue
                pf = _bino(rng, n_new, D["conc_heifer"] * bf) + _bino(rng, n_young, D["conc_heifer"] * D["young_heifer"] * bf)
                pc = _bino(rng, n_cow, D["conc_cow"] * bf)
                pend.append((pf, pc, g, "nat"))
            else:
                pf, pc = Z(), Z()
            groups[g] = pf + pc
            rev += np.maximum(exposed - pf - pc, 0) * D["cull_cow"]       # open females culled in the fall
        later = {k: v for k, v in first.items() if k[0] > y}
        later_n = sum(later.values())
        # 5. home-raised steers finished this year
        on_place_steers = sum(c for yy, (c, _) in steers_next.items() if yy > y)
        if y in steers_next:
            n, elite = steers_next.pop(y)
            n = n - _bino(rng, n, D["death_loss"])
            r, c = _steer_sale(rng, n, D, H, "elite_price_hlb" if elite else "share_price_hlb")
            rev, cost = rev + r, cost + c
            head += n * 0.8
        # 6. bought feeders against deposits, into whatever capacity is left
        cows_now = groups["o"] + groups["e"] + sum(v for (yy, _), v in repl.items() if yy > y) + later_n
        bulls_now = 1.0 if sire_on else 0.0
        au_used = cows_now * au["cow"] + bulls_now * au["bull"] + on_place_steers * au["yearling"]
        head += cows_now + bulls_now + on_place_steers
        if opt.get("feeders"):
            cap_au = H["base_acres"] / D["acres_per_au"]
            room = np.minimum((cap_au - au_used) / au["feeder"], H["head_ceiling"] - head)
            nf = np.clip(np.floor(room) if rng is not None else room, 0, opt.get("max_feeders", H["head_ceiling"]))
            cost += nf * D["feeder_price_lb"] * H["feeder_weight"]
            live = nf - _bino(rng, nf, D["death_loss"])
            r, c = _steer_sale(rng, live, D, H, "share_price_hlb")
            rev, cost = rev + r, cost + c
            head += nf * 8 / 12
        # 7. hay and vet on everything on the place
        short = 1 - min(1.0, H["restoration_acres"].get(y, H["base_acres"]) / H["base_acres"])
        days = D["hay_days"] + (365 - D["hay_days"]) * short
        cost += head * D["hay_lb_day"] * days / H["bale_lb"] * D["hay_price"] + head * D["vet_head"]
        if t == T - 1 and keep:            # the herd's market value at the end (not cash, not profit)
            term = (groups["o"] + groups["e"] + sum(v for v in repl.values()) + later_n) * D["heifer_value"]
            term = term + bulls_now * D["cull_bull"] + sum(c for (c, _) in steers_next.values()) * D["weaned_price"]
            rev += term
        cf[:, t] = rev - cost
        head_t[:, t] = head
    term = term if keep else Z()
    return {"cf0": cf0, "cf": cf, "dep": dep, "whole_extra": extra, "head": head_t, "terminal": term}


def common_ranch(D, cfg, ctx, rng=None):
    """Whole-ranch items shared by every option: existing market steers and kept animals, overhead,
    the equipment note, register depreciation. Returns (N, T) arrays and the starting cash."""
    H, yrs = cfg["herd"], years_of(cfg)
    N, T = len(D["discount"]), len(yrs)
    cash, interest, payment = np.zeros((N, T)), np.zeros((N, T)), np.zeros((N, T))
    for a in ctx["animals"]:
        if a["role"] == "market":
            hy = _harvest_year(a["birth"], cfg)
            if hy:
                t = yrs.index(hy)
                r, c = _steer_sale(rng, np.ones(N), D, H, "share_price_hlb")
                cash[:, t] += r - c
        if a["role"] in ("market", "keep"):
            for t, y in enumerate(yrs):
                if a["role"] == "keep" or y <= (_harvest_year(a["birth"], cfg) or 0):
                    cash[:, t] -= D["hay_lb_day"] * D["hay_days"] / H["bale_lb"] * D["hay_price"] + D["vet_head"]
    cash -= D["overhead"][:, None]
    note = ctx["note"]
    p, months = note["principal"], int(note["months"])
    first_y = int(note["end_year"]) - months // 12 + 1
    r = D["note_apr"] / 12.0
    pmt = np.where(r > 0, p * r / (1 - (1 + np.maximum(r, 1e-12)) ** -months), p / months)
    bal = np.full(N, p)
    for m in range(months):
        y = first_y + m // 12
        if y in yrs:
            t = yrs.index(y)
            i = bal * r
            interest[:, t] += i
            payment[:, t] += pmt
        bal = bal - (pmt - bal * r)
    cash -= payment
    from skills import books as B
    depr = np.zeros(T)
    rows = [r for r in ctx["register"] if r.get("status") == "booked" and r.get("cost")]
    ins = cfg["equipment"]["in_service"]
    for k, e in ctx["equipment"].items():
        if e["source"] != "register":
            rows.append({"cost": int(e["cost"] * 100), "in_service": ins, "life_years": e["life"], "disposed": None})
    for t, y in enumerate(yrs):
        depr[t] = sum(_dep_year(r, y) for r in rows if r.get("acct") != 1500)
    paid = sum(e["cost"] for e in ctx["equipment"].values() if not e["financed"])
    start = -(paid + sum(e["cost"] for e in ctx["equipment"].values() if e["financed"]) - note["principal"])
    return {"cash": cash, "interest": interest, "payment": payment, "depr": depr, "start": start}


def _dep_year(row, y):
    """The register's straight-line depreciation for year y, in dollars; 0 once disposed or done."""
    from skills import books as B
    gone = _date(row.get("disposed"))
    if gone and gone < date(y, 1, 1):
        return 0.0
    return max(0, B.depreciation(row, y, date(y, 12, 31))["year"]) / 100.0


def _disc(D, T):
    return (1 + D["discount"][:, None]) ** np.arange(1, T + 1)[None, :]


def _irr(flows):
    """Vectorized bisection; NaN where the flows don't change sign."""
    n = flows.shape[1]
    tt = np.arange(n)[None, :]
    f = lambda r: (flows / (1 + r[:, None]) ** tt).sum(1)  # noqa: E731
    lo, hi = np.full(len(flows), -0.9), np.full(len(flows), 3.0)
    flo, fhi = f(lo), f(hi)
    ok = (flo * fhi < 0) & (flows.min(1) < 0) & (flows.max(1) > 0)
    for _ in range(60):
        mid = (lo + hi) / 2
        fm = f(mid)
        left = flo * fm <= 0
        hi, lo = np.where(left, mid, hi), np.where(left, lo, mid)
        flo = np.where(left, flo, fm)
    return np.where(ok, (lo + hi) / 2, np.nan)


def _first_year(cum, yrs):
    out = np.full(len(cum), np.nan)
    for t in range(cum.shape[1] - 1, -1, -1):
        out = np.where(cum[:, t] >= 0, yrs[t], out)
    return out


def run_model(cfg, ctx, n=None, seed=None):
    yrs = years_of(cfg)
    T, n = len(yrs), int(n or cfg["iterations"])
    seed = int(cfg["seed"] if seed is None else seed)
    D = draw_inputs(cfg, n, np.random.default_rng(seed))
    tax = float(cfg["tax"]["rate"])
    common = common_ranch(D, cfg, ctx, np.random.default_rng(seed + 1))
    res = {"years": yrs, "n": n, "seed": seed, "options": {}, "common": common, "target": cfg["target"]}
    for k in OPTION_KEYS:
        opt = cfg["options"].get(k)
        if not opt:
            continue
        s = simulate(opt, D, cfg, ctx, np.random.default_rng(seed + 2))      # same stream for every option
        disc = _disc(D, T)
        npv = s["cf0"] + (s["cf"] / disc).sum(1)
        after = s["cf"] - tax * (s["cf"] - s["dep"])
        npv_tax = s["cf0"] + (after / disc).sum(1)
        cum_disc = np.concatenate([s["cf0"][:, None], s["cf0"][:, None] + np.cumsum(s["cf"] / disc, 1)], 1)
        inc_cum = s["cf0"][:, None] + np.cumsum(s["cf"], 1)
        ops = s["cf"].copy()
        ops[:, -1] -= s["terminal"]                     # the end herd value is not cash or profit
        whole = ops + s["whole_extra"] + common["cash"]
        whole_cum = common["start"] + np.cumsum(whole, 1)
        profit = ops + common["cash"] + common["payment"] - common["interest"] - common["depr"][None, :] \
            - s["dep"].clip(min=0)
        loss_years = (profit < 0).sum(1)
        last5 = (profit[:, -5:] > 0).sum(1) >= 3
        res["options"][k] = {
            "label": opt.get("label", k), "npv": npv, "npv_tax": npv_tax, "cum_disc": cum_disc,
            "irr": _irr(np.concatenate([s["cf0"][:, None], s["cf"]], 1)),
            "payback": _first_year(inc_cum, yrs), "whole_cum": whole_cum, "whole_payback": _first_year(whole_cum, yrs),
            "profit": profit, "loss_years": loss_years, "safe_harbor": last5, "head": s["head"]}
    return res


def tornado(cfg, ctx, keys=OPTION_KEYS):
    """One input at a time to its P10 and P90, the rest at medians; expected-value engine."""
    q = quantiles(cfg)
    names = sorted(q)
    m = 1 + 2 * len(names)
    D = {k: np.full(m, q[k][1]) for k in names}
    for i, k in enumerate(names):
        D[k][1 + 2 * i], D[k][2 + 2 * i] = q[k][0], q[k][2]
    T = len(years_of(cfg))
    out = {}
    for k in keys:
        if not cfg["options"].get(k):
            continue
        s = simulate(cfg["options"][k], D, cfg, ctx, None)
        npv = s["cf0"] + (s["cf"] / _disc(D, T)).sum(1)
        bars = [(cfg_label(n_), npv[1 + 2 * i], npv[2 + 2 * i]) for i, n_ in enumerate(names)]
        bars.sort(key=lambda b: -abs(b[2] - b[1]))
        out[k] = {"base": float(npv[0]), "bars": bars}
    return out


def cfg_label(name):
    return INPUTS.get(name, [None] * 6)[5] or name


# ─── stats, charts, report ───────────────────────────────────────────────────

def stats(res):
    out = {}
    for k, o in res["options"].items():
        p = np.percentile(o["npv"], [10, 25, 50, 75, 90])
        irr = o["irr"][~np.isnan(o["irr"])]
        out[k] = {"mean": float(o["npv"].mean()), "p10": float(p[0]), "p50": float(p[2]), "p90": float(p[4]),
                  "p_neg": float((o["npv"] < 0).mean()),
                  "tax_p50": float(np.median(o["npv_tax"])), "tax_mean": float(o["npv_tax"].mean()),
                  "irr_share": len(irr) / len(o["irr"]),
                  "irr": [float(x) for x in np.percentile(irr, [10, 50, 90])] if len(irr) else None,
                  "payback": _pay(o["payback"]), "whole_payback": _pay(o["whole_payback"]),
                  "profit_last": float(np.median(o["profit"][:, -1])),
                  "p_target": float((o["profit"][:, -1] >= res["target"][0]).mean()),
                  "loss_years": float(np.median(o["loss_years"])), "safe_harbor": float(o["safe_harbor"].mean())}
    keys = list(res["options"])
    out["_h2h"] = {(a, b): float((res["options"][a]["npv"] > res["options"][b]["npv"]).mean())
                   for a in keys for b in keys if a != b}
    return out


def _pay(v):
    ok = v[~np.isnan(v)]
    return {"median": (int(np.median(ok)) if len(ok) > len(v) / 2 else None), "share": len(ok) / len(v)}


def _png(fig):
    b = io.BytesIO()
    fig.savefig(b, format="png", dpi=130, facecolor="white", bbox_inches="tight")
    import matplotlib.pyplot as plt
    plt.close(fig)
    from PIL import Image
    im = Image.open(io.BytesIO(b.getvalue())).convert("RGB")     # no alpha: one image object each
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()


def _k(x, _=None):
    return f"${x / 1000:,.0f}k"


def charts(res, tor, st):
    """PNG bytes, in report order: fan, NPV distributions, one tornado per option, head-to-head, whole ranch."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter
    plt.rcParams.update({"font.size": 9, "axes.spines.top": False, "axes.spines.right": False,
                         "axes.grid": True, "grid.alpha": 0.25})
    yrs, out = res["years"], []
    x = [yrs[0] - 1] + yrs
    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    for k, o in res["options"].items():
        c, q = COLORS[k], np.percentile(o["cum_disc"], [10, 25, 50, 75, 90], axis=0)
        ax.fill_between(x, q[0], q[4], color=c, alpha=0.12, lw=0)
        ax.fill_between(x, q[1], q[3], color=c, alpha=0.25, lw=0)
        ax.plot(x, q[2], color=c, lw=2, label=o["label"])
    ax.axhline(0, color="#444", lw=0.8)
    ax.set_title("Cumulative discounted cash, incremental (median; bands P25-P75 and P10-P90)")
    ax.yaxis.set_major_formatter(FuncFormatter(_k))
    ax.set_xticks(x)
    ax.set_xticklabels(["start"] + [str(y) for y in yrs], fontsize=8)
    ax.legend(frameon=False, fontsize=8, loc="upper left")
    out.append(_png(fig))
    fig, ax = plt.subplots(figsize=(7.5, 4.0))
    allv = np.concatenate([o["npv"] for o in res["options"].values()])
    bins = np.linspace(*np.percentile(allv, [0.5, 99.5]), 60)
    for k, o in res["options"].items():
        ax.hist(o["npv"], bins=bins, histtype="step", lw=1.8, color=COLORS[k], label=o["label"], density=True)
        ax.axvline(np.median(o["npv"]), color=COLORS[k], ls="--", lw=1)
    ax.axvline(0, color="#444", lw=0.8)
    ax.set_title("Incremental NPV, pre-tax (dashed = median)")
    ax.xaxis.set_major_formatter(FuncFormatter(_k))
    ax.set_yticks([])
    ax.legend(frameon=False, fontsize=8)
    out.append(_png(fig))
    for k, tv in tor.items():
        bars = tv["bars"][:10][::-1]
        fig, ax = plt.subplots(figsize=(7.5, 3.6))
        for i, (lab, lo, hi) in enumerate(bars):
            ax.barh(i, lo - tv["base"], left=tv["base"], color="#9aa5b1", height=0.6)
            ax.barh(i, hi - tv["base"], left=tv["base"], color=COLORS[k], height=0.6)
        ax.axvline(tv["base"], color="#444", lw=0.8)
        ax.set_yticks(range(len(bars)))
        ax.set_yticklabels([b[0] for b in bars], fontsize=8)
        ax.xaxis.set_major_formatter(FuncFormatter(_k))
        ax.set_title(f"Tornado, {res['options'][k]['label']}: NPV with each input at P10 (grey) and P90 (colour)")
        out.append(_png(fig))
    keys = list(res["options"])
    M = np.array([[np.nan if a == b else st["_h2h"][(a, b)] for b in keys] for a in keys])
    fig, ax = plt.subplots(figsize=(5.2, 4.2))
    ax.imshow(np.nan_to_num(M, nan=0.5), cmap="Blues", vmin=0, vmax=1)
    ax.grid(False)
    for i in range(len(keys)):
        for j in range(len(keys)):
            ax.text(j, i, "-" if i == j else f"{M[i, j]:.0%}", ha="center", va="center",
                    color="white" if i != j and M[i, j] > 0.6 else "#222", fontsize=10)
    ax.set_xticks(range(len(keys)), keys)
    ax.set_yticks(range(len(keys)), keys)
    ax.set_xlabel("column option")
    ax.set_ylabel("row option")
    ax.set_title("P(row option's NPV beats the column's)")
    out.append(_png(fig))
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(7.5, 7.0), sharex=True)
    for k, o in res["options"].items():
        q = np.percentile(o["whole_cum"], [10, 50, 90], axis=0)
        a1.fill_between(yrs, q[0], q[2], color=COLORS[k], alpha=0.12, lw=0)
        a1.plot(yrs, q[1], color=COLORS[k], lw=2, label=o["label"])
        a2.plot(yrs, np.median(o["profit"], 0), color=COLORS[k], lw=2, marker="o", ms=3, label=o["label"])
    pay = np.median(res["common"]["payment"], 0)
    a1.bar(yrs, -pay, color="#7f7f7f", alpha=0.5, width=0.5, label="equipment note payment")
    a1.axhline(0, color="#444", lw=0.8)
    a1.set_title("Whole ranch: cumulative cash after equipment package and note (median, P10-P90)")
    a1.yaxis.set_major_formatter(FuncFormatter(_k))
    a1.legend(frameon=False, fontsize=7, loc="lower left")
    lo, hi = res["target"]
    a2.axhspan(lo, hi, color="#2ca02c", alpha=0.12, lw=0, label="operating-plan target")
    a2.axhline(0, color="#444", lw=0.8)
    a2.set_title("Whole ranch: annual profit after depreciation and interest (median)")
    a2.yaxis.set_major_formatter(FuncFormatter(_k))
    a2.set_xticks(yrs)
    a2.legend(frameon=False, fontsize=7, loc="upper left")
    out.append(_png(fig))
    return out


def _m(v):
    return ("-$" if v < 0 else "$") + f"{abs(v):,.0f}"


def report_text(cfg, ctx, res, st, tor):
    """Markdown blocks; ('img', i) marks where chart i goes."""
    yrs, B = res["years"], []
    add = B.append
    best = max(res["options"], key=lambda k: st[k]["p50"])
    add(f"Monte Carlo model of the cattle options, {yrs[0]}-{yrs[-1]}, {res['n']:,} iterations, seed {res['seed']}, "
        f"run {datetime.now():%-d %b %Y %H:%M}. Every option runs on the same input draws. Incremental NPV is what "
        f"each option adds from here: breeders kept are charged at today's sale value and credited at the end; the "
        f"equipment package is sunk there and carried in the whole-ranch view. Highest median NPV: "
        f"{res['options'][best]['label'].split('  ')[0]}.")
    add("## Results per option\n\n| Option | Mean | P10 | P50 | P90 | P(NPV<0) | After-tax P50 | IRR P50 (defined) | Payback |"
        "\n|---|---|---|---|---|---|---|---|---|")
    for k, s in ((k, st[k]) for k in res["options"]):
        irr = f"{s['irr'][1]:.0%} ({s['irr_share']:.0%})" if s["irr"] else "n/a"
        pb = s["payback"]["median"] or f"after {yrs[-1]}"
        add(f"| {res['options'][k]['label']} | {_m(s['mean'])} | {_m(s['p10'])} | {_m(s['p50'])} | {_m(s['p90'])} | "
            f"{s['p_neg']:.0%} | {_m(s['tax_p50'])} | {irr} | {pb} |")
    add(f"After-tax: ranch losses offset {PM_TXT['offset_income']} at {cfg['tax']['rate']:.0%}; kept breeders' depreciation from the "
        "register (straight line; tax MACRS timing differs); option B's sale gain is taxed in year one. Payback = the "
        "first year cumulative undiscounted incremental cash is at or above zero (median of the runs that get there).")
    add(("img", 0))
    add(("img", 1))
    add("## Whole ranch\n\n| Option | Payback year (cash) | P(payback by end) | Profit last year (P50) | "
        f"P(last year >= {_m(res['target'][0])}) | Loss years (P50) | P(profit 3 of last 5) |\n|---|---|---|---|---|---|---|")
    for k, s in ((k, st[k]) for k in res["options"]):
        wp = s["whole_payback"]
        add(f"| {res['options'][k]['label']} | {wp['median'] or 'not by ' + str(yrs[-1])} | {wp['share']:.0%} | "
            f"{_m(s['profit_last'])} | {s['p_target']:.0%} | {s['loss_years']:.0f} of {len(yrs)} | {s['safe_harbor']:.0%} |")
    add(f"Cash starts at {_m(res['common']['start'])} (the cash-paid part of the equipment package) and carries the "
        f"equipment note ({_m(ctx['note']['principal'])} over {ctx['note']['months']} months to {ctx['note']['end_year']}), "
        f"overhead, and the existing market and kept animals. Profit is after register depreciation and interest; "
        f"{PM_TXT['not_modelled']} are not modelled. IRC 183 profile: the loss-year count and the chance of a "
        f"profit in 3 of the last 5 years (the section 183(d) presumption) per option. Target band "
        f"{_m(res['target'][0])}-{_m(res['target'][1])} from the operating plan.")
    add(("img", 2 + len(tor)))
    add(("img", 3 + len(tor)))
    add("## Sensitivity")
    for i, k in enumerate(tor):
        top = ", ".join(b[0].lower() for b in tor[k]["bars"][:3])
        add(f"{res['options'][k]['label']}: base NPV {_m(tor[k]['base'])}; largest swings: {top}.")
        add(("img", 2 + i))
    add("## Inputs\n\n| Input | Low | Mode | High | Unit | Source |\n|---|---|---|---|---|---|")
    for k in sorted(cfg["inputs"], key=cfg_label):
        lo, mo, hi = cfg["inputs"][k]
        src = INPUTS.get(k, [0] * 5)[4] if cfg["inputs"][k] == DEFAULTS["inputs"].get(k) else "data file / override"
        add(f"| {cfg_label(k)} | {lo:g} | {mo:g} | {hi:g} | {INPUTS.get(k, [0] * 4)[3]} | {src} |")
    add(f"Distribution: {cfg['distribution']} (low/mode/high). Fixed: head ceiling {cfg['herd']['head_ceiling']} "
        f"(operating plan); grazing base {cfg['herd']['base_acres']} acres, restoration years "
        f"{', '.join(f'{y}: {a:g} ac' for y, a in sorted(cfg['herd']['restoration_acres'].items()))} (operating plan; "
        f"hay covers the gap); bale {cfg['herd']['bale_lb']} lb effective; dress {cfg['herd']['dress']:.0%}; "
        f"cow ceiling {cfg['herd']['cow_herd_max']} (ASSUMED); sire kept {cfg['herd']['sire_years']} years.")
    add("## Real data used\n\n| Item | Value | Source |\n|---|---|---|")
    for k, e in ctx["equipment"].items():
        add(f"| Equipment: {k} | {_m(e['cost'])}, {e['life']}-yr life{', financed' if e['financed'] else ''} | {e['source']} |")
    add(f"| Equipment note principal | {_m(ctx['note']['principal'])} | {ctx['note']['source']} |")
    for ln in ctx["loans"]:
        add(f"| Loan {ln['acct']} {ln['name']} | balance {_m(ln['balance'] / 100)} | books ({ctx['book']}) |")
    for b, p in sorted(ctx["pnl"].items()):
        add(f"| Net income {b}, GAAP (Beef group / all) | {_m(p['beef'] / 100)} / {_m(p['all'] / 100)} | books |")
    if ctx.get("owner") is not None:
        add(f"| Owner contributions {ctx['book']} | {_m(ctx['owner'] / 100)} | books |")
    booked = [r for r in ctx["register"] if r.get("status") == "booked" and r.get("cost")]
    add(f"| Register rows depreciated | {len(booked)} booked, {_m(sum(r['cost'] for r in booked) / 100)} cost | register |")
    for a in ctx["animals"]:
        bs = ctx["basis"].get(a["tag"])
        add(f"| Tag {a['tag']} {a['name']} ({a['sex']}, born {a['birth']:%b %Y}) | role {a['role']}"
            f"{', basis ' + _m(bs['cost']) if bs else ''} | herd book{'; ' + bs['source'] if bs else ''} |")
    gaps = ctx["gaps"] + ([cfg["_config_error"]] if cfg.get("_config_error") else [])
    add("## Gaps and assumptions\n\n" + "\n".join(f"- {g}" for g in gaps + [
        "Roles come from the herd book (heifers breed, the oldest bull is the herd sire, other bulls are sold after "
        "the first season, other animals default to keep); the data file's animals: map sets any role (breeder, "
        "herd_sire, extra_bull, market, keep).",
        "Option D runs no bought feeders unless the data file turns them on; option C's ET calves are all heifers.",
        f"Overrides: {config_path()} (written as a template on first run)."]))
    return B


def render_pdf(cfg, ctx, res, st, tor, out_path):
    pngs = charts(res, tor, st)
    blocks = report_text(cfg, ctx, res, st, tor)
    md, plain = [], []
    for b in blocks:
        if isinstance(b, tuple):
            md.append(f'<img src="data:image/png;base64,{base64.b64encode(pngs[b[1]]).decode()}" style="width:100%">')
        elif md and b.startswith("|") and md[-1].rstrip().endswith("|"):
            md[-1] += "\n" + b               # a table row joins its table (one markdown block)
            plain[-1] += "\n" + b
        else:
            md.append(b)
            plain.append(b)
    title = f"Cattle options: project model {res['years'][0]}-{res['years'][-1]}"
    path = None
    try:
        from skills import documents
        path = documents._make_pdf_chromium(title, "\n\n".join(md), "letter", out_path)
    except Exception as e:
        print(f"⚠️ project_model chromium pdf failed ({e}); fpdf fallback")
    if not path or image_count(path) < len(pngs):
        path = _fpdf(title, blocks, pngs, out_path)
    return path, title, "\n\n".join(plain), len(pngs)


def _fpdf(title, blocks, pngs, out_path):
    from fpdf import FPDF
    pdf = FPDF(format="letter")
    pdf.set_auto_page_break(True, 15)
    pdf.add_page()
    font = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    fam = "Helvetica"
    if os.path.exists(font):
        pdf.add_font("DejaVu", "", font)
        fam = "DejaVu"
    pdf.set_font(fam, size=13)
    pdf.multi_cell(0, 7, title)
    pdf.set_font(fam, size=8)
    for b in blocks:
        if isinstance(b, tuple):
            pdf.image(io.BytesIO(pngs[b[1]]), w=pdf.epw)
        else:
            t = b if fam == "DejaVu" else b.encode("latin-1", "replace").decode("latin-1")
            pdf.multi_cell(0, 4, t.replace("|---", "").replace("## ", ""))
        pdf.ln(2)
    pdf.output(out_path)
    return out_path


def image_count(path):
    from pypdf import PdfReader
    return sum(len(p.images) for p in PdfReader(path).pages)


def gather(cfg):
    animals, gaps = read_herd(cfg)
    info = read_books(cfg, animals)
    info["animals"] = animals
    info["gaps"] = gaps + info["gaps"]
    return info


def run(overrides=None, out_dir=None, pdf=True):
    """The whole run: config, real data, model, tornado, stats, PDF. Returns a dict."""
    t0 = time.time()
    cfg = load_config(overrides)
    ctx = gather(cfg)
    res = model = run_model(cfg, ctx)
    res["target"] = cfg["target"]
    tor = tornado(cfg, ctx, list(model["options"]))
    st = stats(res)
    out = {"cfg": cfg, "ctx": ctx, "res": res, "stats": st, "tornado": tor, "path": None}
    if pdf:
        if out_dir is None:
            from skills import documents
            out_dir = documents.DOC_DIR
        os.makedirs(out_dir, exist_ok=True)
        p = os.path.join(out_dir, f"{datetime.now():%Y%m%d_%H%M%S}_cattle-options-project-model.pdf")
        out["path"], out["title"], out["text"], out["images"] = render_pdf(cfg, ctx, res, st, tor, p)
    out["seconds"] = round(time.time() - t0, 1)
    return out


def summary(out):
    st, res = out["stats"], out["res"]
    lines = [f"{res['n']:,} runs, seed {res['seed']}, {res['years'][0]}-{res['years'][-1]}, {out['seconds']}s."]
    for k in res["options"]:
        s = st[k]
        lines.append(f"{res['options'][k]['label']}: NPV P50 {_m(s['p50'])} (P10 {_m(s['p10'])}, P90 {_m(s['p90'])}), "
                     f"P(loss) {s['p_neg']:.0%}, after-tax P50 {_m(s['tax_p50'])}, whole-ranch payback "
                     f"{s['whole_payback']['median'] or 'not by ' + str(res['years'][-1])}.")
    assumed = sum(1 for e in out["ctx"]["equipment"].values() if e["source"] != "register")
    lines.append(f"Equipment items ASSUMED (not booked yet): {assumed}; note terms ASSUMED. Gaps: {len(out['ctx']['gaps'])}.")
    return "\n".join(lines)


# ─── Chip's tool ─────────────────────────────────────────────────────────────

CHIP_TOOLS = [{
    "name": "run_project_model",
    "description": (
        "Monte Carlo project-finance model of the ranch's cattle options " + PM_TXT["options_text"] + ". Reads the live books (asset register, loans, P&L), the herd book and the "
        "equipment package read-only; missing figures use stated ranges marked ASSUMED. Gives incremental "
        "NPV pre- and after-tax, P10/P50/P90, P(loss), IRR, payback, the whole-ranch cash and profit against "
        "the operating plan's target, and a PDF with charts (fan, NPV distributions, tornadoes, head-to-head, "
        "whole-ranch cash) and an inputs table with sources. deliver pdf (default) sends the PDF; text gives "
        "the summary only. overrides changes any setting for this run, e.g. {\"iterations\": 5000, \"seed\": 7, "
        "\"inputs\": {\"sell_through\": [0.5, 0.8, 0.95]}, \"options\": {\"D\": {\"feeders\": true}}, "
        "\"animals\": {\"<tag>\": \"market\"}}. Standing changes go in data/project_model/inputs.yaml."),
    "input_schema": {"type": "object", "properties": {
        "overrides": {"type": "object", "description": "settings for this run only (see the description)"},
        "deliver": {"type": "string", "enum": ["pdf", "text"]}}},
}]


def chip_available():
    try:
        import matplotlib  # noqa: F401
        return True
    except Exception:
        return False


async def chip_tool(name, tool_input, *, sender, tier, session):
    if name != "run_project_model":
        return f"Unknown tool {name}."
    a = tool_input or {}
    want_pdf = (a.get("deliver") or "pdf") == "pdf"
    ov = a.get("overrides") if isinstance(a.get("overrides"), dict) else None
    out = await asyncio.to_thread(run, ov, None, want_pdf)
    text = summary(out)
    if not want_pdf:
        return text + "\nSay the figures briefly; offer the PDF."
    send = SEND_FILE
    if send is None:
        from coordinator import send_signal_file as send
    sent = await send(session, out["path"], f"[Chip] {out['title']}", sender)
    ingest = INGEST
    if ingest is None:
        from skills.documents import ingest_produced as ingest
    indexed = await asyncio.to_thread(ingest, out["path"], out["title"], out["text"], "ranch")
    saved = f"Saved to data/documents/{os.path.basename(out['path'])}; {'indexed' if indexed else 'NOT indexed'}."
    if sent is True:
        return f"Sent the PDF ({out['images']} charts). {saved}\n{text}\nGive the headline in two or three lines."
    return (f"The PDF was built but {'Signal gave no answer' if sent is None else 'Signal refused it'}: delivery not "
            f"confirmed. {saved}\n{text}")
