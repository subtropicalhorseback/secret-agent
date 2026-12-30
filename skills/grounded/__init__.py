"""Grounded documents — the shared core (spec section 5). Code owns control
flow, I/O, storage, retention, delivery and permissions; every model call is a
pure function with typed input, constrained output, a code validator after it,
and no tools. Nothing in this package imports skills.brief or skills.chile
(tests/test_grounded_core.py checks with ast)."""
