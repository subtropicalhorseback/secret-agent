"""The books' household records, read from config (never from code).

config/books.yaml (gitignored) holds the owner's own values: the enterprises, the workbook name, the tax
preparer, the one-time import's wording, the project model's inputs. config/books.example.yaml (tracked)
has the same shape with invented values. CHIP_BOOKS_CONFIG points elsewhere (the tests use the example).

On a box with real books (the receipts database exists) a missing config/books.yaml is an error: the
real books never run on invented enterprises. Without real books (a fresh clone) the example is used,
with a warning on stderr.
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLE = os.path.join(_ROOT, "config", "books.example.yaml")
_CACHE = {}


def config_path():
    return os.environ.get("CHIP_BOOKS_CONFIG") or os.path.join(_ROOT, "config", "books.yaml")


def _real_books_here():
    if os.environ.get("CHIP_RECEIPTS_DB"):
        return False
    main = os.path.abspath(getattr(sys.modules.get("__main__"), "__file__", "") or "")
    if main.startswith(os.path.join(_ROOT, "tests") + os.sep):
        return False
    return os.path.exists(os.path.join(_ROOT, "data", "memory", "chip_receipts.db"))


def load():
    p = config_path()
    if p in _CACHE:
        return _CACHE[p]
    import yaml
    use = p
    if not os.path.exists(p):
        if _real_books_here():
            raise RuntimeError(f"books config missing: {p} (the real books need it; the shape is in "
                               f"{os.path.basename(EXAMPLE)})")
        print(f"books: {p} not found; using the invented example {EXAMPLE}", file=sys.stderr)
        use = EXAMPLE
    with open(use) as f:
        cfg = yaml.safe_load(f) or {}
    _CACHE[p] = cfg
    return cfg
