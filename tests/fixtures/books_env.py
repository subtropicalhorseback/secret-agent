"""The books tests run on the invented config/books.example.yaml. Import this before anything from skills/.

Where the real one-time import map (config/books_import_map.py, gitignored) exists, the tests keep its
chart and sheet keys but its enterprise names and workbook prefix are swapped for the example's, role for role, through a
temporary wrapper file; no name from either file is written here."""
import atexit
import os
import tempfile

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXAMPLE = os.path.join(ROOT, "config", "books.example.yaml")
os.environ["CHIP_BOOKS_CONFIG"] = EXAMPLE


def _roles(cfg):
    """Enterprise names in a role order that lines up across two books configs."""
    part = cfg.get("part_enterprise") or {}
    named = [part.get(1200), part.get(1500), cfg.get("schedule_c_enterprise"),
             *(cfg.get("closed_enterprises") or []), *(cfg.get("reported_apart") or [])]
    rest = [e for e in cfg["enterprises"] if e not in named]
    return named, rest


# The owner's real map also raises what the import found as D-items; the same kinds, invented.
_FINDINGS = """
_items_only = seed_decisions


def seed_decisions(c, wbd, herd_diffs, matched, today):
    from skills import books as B
    _items_only(c, wbd, herd_diffs, matched, today)
    add = lambda sid, topic, question, **k: B.add_decision(c, topic=topic, question=question, book=2026,
                                                           source=k.pop("source", "import"), source_id=sid, **k)
    add("finding1", "Example finding", "Is the example belt sale the ranch's?", proposal="Keep it apart.")
    add("finding2", "Example finding", "Keep the example rate?", proposal="Keep it as the workbook has it.", plan={})
    for tag, text in herd_diffs:
        add(f"herd:{tag}", f"Herd register {tag}", text)
    if any(m[6] == "no entry" for m in matched):
        add("unmatched-pdfs", "Receipt files with no entry", "What are these files?")
    add("record", "The record", "Where are the books kept?", status="answered", answer="Chip's record")
"""


def _example_map():
    """The example map plus the account and category names the tests' invented export uses."""
    src = os.path.join(ROOT, "config", "books_import_map.example.py")
    fd, path = tempfile.mkstemp(prefix="books_map_", suffix=".py")
    with os.fdopen(fd, "w") as f:
        f.write(f"exec(compile(open({src!r}).read(), {src!r}, 'exec'))\n"
                "AMB_ACCOUNT = {**AMB_ACCOUNT, 'Cash on Hand': 3010, 'Owner Equity': 3010}\n"
                "AMB_CATEGORY = {**AMB_CATEGORY, 'Hay': 5010, 'Farm Supplies': 5040, 'Product Sales': 4900,\n"
                "                'Equity Transfer': 1990, 'Asset Transfer': 1990}\n"
                "NEW_ACCOUNTS = NEW_ACCOUNTS + [(1990, 'Transfers clearing', 'Asset', ''),\n"
                "                               (4900, 'Example side sales', 'Revenue', '')]\n"
                "AMB_ENTERPRISE = {**AMB_ENTERPRISE, 'Pigs': 'Pigs', 'Woodworking': 'Woodworking'}\n"
                "VENDOR_ALIASES = {**VENDOR_ALIASES, 'acmefuel': 'acmefuel', 'acmehardware': 'acmehardware'}\n"
                "SALE_WORD = 'sheep'\n"
                "WB_NAME, WB_KEPT, SRC_WB = (v.replace('2030', '2026') for v in (WB_NAME, WB_KEPT, SRC_WB))\n"
                + _FINDINGS)
    os.environ["CHIP_BOOKS_IMPORT_MAP"] = path
    atexit.register(os.remove, path)


def _import_map():
    real = os.path.join(ROOT, "config", "books.yaml")
    live = os.path.join(ROOT, "config", "books_import_map.py")
    if os.environ.get("CHIP_EXAMPLE_CONFIG") == "1" or not (os.path.exists(real) and os.path.exists(live)):
        return _example_map()          # scripts/run_suite.py (the household's files stay closed), or a public checkout
    with open(real) as a, open(EXAMPLE) as b:
        c1, c2 = yaml.safe_load(a), yaml.safe_load(b)
    (n1, r1), (n2, r2) = _roles(c1), _roles(c2)
    old, new = c1["workbook_prefix"], c2["workbook_prefix"]      # books.py knows its imported chart by the name
    names = dict(zip(r1, r2))
    names.update(zip(n1, n2))
    fd, path = tempfile.mkstemp(prefix="books_map_", suffix=".py")
    with os.fdopen(fd, "w") as f:
        f.write(f"exec(compile(open({live!r}).read(), {live!r}, 'exec'))\n"
                f"_N = {names!r}\n"
                "ACCT_ENTERPRISE = {k: _N.get(v, v) for k, v in ACCT_ENTERPRISE.items()}\n"
                "AMB_ENTERPRISE = {k: _N.get(v, v) for k, v in AMB_ENTERPRISE.items()}\n"
                + "".join(f"{v} = {v}.replace({old!r}, {new!r})\n" for v in ("WB_NAME", "WB_KEPT", "SRC_WB")) +
                # the tests' invented vendors, aliased as the real map aliases real ones
                "VENDOR_ALIASES = {**VENDOR_ALIASES, 'acmefuel': 'acmefuel', 'acmehardware': 'acmehardware'}\n"
                "SALE_WORD, SALE_ENTERPRISE = 'sheep', _N.get(SALE_ENTERPRISE, SALE_ENTERPRISE)\n")
    os.environ["CHIP_BOOKS_IMPORT_MAP"] = path
    atexit.register(os.remove, path)          # it holds real enterprise names: gone with the run


_import_map()
