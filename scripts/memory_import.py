#!/usr/bin/env python3
"""Apply the admin's response to a memory review.

    venv/bin/python3 scripts/memory_import.py format          # the line format to give the admin
    venv/bin/python3 scripts/memory_import.py propose FILE    # PDF/DOCX/TXT/MD -> proposal (nothing changes)
    venv/bin/python3 scripts/memory_import.py show PID
    venv/bin/python3 scripts/memory_import.py apply PID       # only after the admin's yes
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from skills import documents, memory_import  # noqa: E402


def main(argv):
    if len(argv) < 2 or argv[1] not in ("format", "propose", "show", "apply"):
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "format":
        print(memory_import.RESPONSE_FORMAT)
    elif cmd == "propose":
        text, note = documents.read_any(argv[2], None)
        prop = memory_import.propose(text, source=os.path.basename(argv[2]))
        print(memory_import.summary(prop, limit=200))
    elif cmd == "show":
        print(memory_import.summary(memory_import.load(argv[2]), limit=500))
    elif cmd == "apply":
        print(memory_import.apply(argv[2]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
