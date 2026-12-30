#!/usr/bin/env python3
"""Seed the herd book from the herd memory page — a proposal the admin approves.

    venv/bin/python3 scripts/herd_seed.py --propose [--user NAME]   # one model call; nothing is loaded
    venv/bin/python3 scripts/herd_seed.py --show                    # the saved proposal, readable
    venv/bin/python3 scripts/herd_seed.py --apply [PATH]            # ONLY after the admin's yes

The proposal is data/herd/seed_proposal.json (readable copy: seed_proposal.txt).
It can be edited by hand before --apply; every item is checked again then.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from skills.herd import seed  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--propose", action="store_true")
    g.add_argument("--show", action="store_true")
    g.add_argument("--apply", nargs="?", const="", metavar="PATH")
    ap.add_argument("--user", default=None)
    args = ap.parse_args(argv)
    try:
        if args.propose:
            prop = seed.propose(args.user)
            print(seed.summary(prop))
            print(f"\nSaved: {seed.proposal_path()}")
        elif args.show:
            print(seed.summary(seed.load()))
        else:
            print(seed.apply(args.apply or None))
    except (ValueError, FileNotFoundError) as e:
        print(f"herd_seed: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
