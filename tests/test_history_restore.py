"""scripts/history_restore.py (21 Dec 2026): turns the old prune deleted come back from the
encrypted buffer archives — only turns older than the person's oldest, no duplicates, ids
below the oldest (the history window reads by id), dated across midnight. Standalone, no
pytest, temp DB and archives, an invented key and invented turns. Exits non-zero on failure."""
import gzip
import io
import os
import sqlite3
import sys
import tempfile
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from cryptography.fernet import Fernet  # noqa: E402

KEY = Fernet.generate_key()
os.environ["DREAM_ENCRYPT_KEY"] = KEY.decode()      # set before import: .env never overrides it
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import history_restore as hr  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  [{detail}]" if not cond and detail else ""))
    if not cond:
        FAILS.append(name)


D = tempfile.mkdtemp(prefix="hist_restore_")
ARCH = os.path.join(D, "archive")
os.makedirs(ARCH)
DB = os.path.join(D, "history.db")


def archive(name, lines, encrypt=True):
    raw = gzip.compress(("\n".join(lines) + "\n").encode())
    path = os.path.join(ARCH, name + (".enc" if encrypt else ""))
    open(path, "wb").write(Fernet(KEY).encrypt(raw) if encrypt else raw)


# Day 1 (wiped 2030-03-01 01:00, archived 03-02 01:00): two exchanges, one past midnight,
# a multi-line message and a deferred answer that repeats the question.
archive("buffer_sam_20300302_010000.txt.gz", [
    "[09:15] Sam: first question \\n second line",
    "[09:15] Chip: [Opus] first answer",
    "",
    "[09:20] Sam: look this up",
    "[09:20] Chip: On it.",
    "",
    "[09:40] Sam: look this up",
    "[09:40] Chip: Here is what I found.",
    "",
    "[23:58] Sam: late one",
    "[23:58] Chip: late answer",
    "",
    "[00:30] Sam: after midnight",
    "[00:30] Chip: still here",
    "",
    "garbage line with no stamp",
])
# Day 2 (archived 03-03 01:00): turns before, at and after the table's oldest turn.
archive("buffer_sam_20300303_010000.txt.gz", [
    "[08:00] Sam: morning",
    "[08:00] Chip: morning answer",
    "",
    "[10:00] Sam: already in the table",
    "[10:00] Chip: already answered",
    "",
    "[11:00] Sam: newer than the oldest",
    "[11:00] Chip: newer answer",
], encrypt=False)
# A later archive wholly newer than the table's oldest turn: never read.
archive("buffer_sam_20300310_010000.txt.gz", ["[12:00] Sam: much later", "[12:00] Chip: later"])
# Someone whose turns were never pruned has nothing older: nothing restored.
archive("buffer_lee_20300302_010000.txt.gz", ["[07:00] Lee: before the table", "[07:00] Chip: ok"])

c = sqlite3.connect(DB)
c.executescript("""
CREATE TABLE turns (id INTEGER PRIMARY KEY AUTOINCREMENT, user TEXT NOT NULL, role TEXT NOT NULL,
                    content TEXT NOT NULL, ts TEXT NOT NULL);
CREATE TABLE summaries (user TEXT PRIMARY KEY, summary TEXT, last_turn_id INTEGER, updated TEXT);
""")
# ids 1-20 were pruned; Lee's turns sit at 21-22; Sam's oldest surviving turn is #23 at 10:00.
c.executemany("INSERT INTO turns (id, user, role, content, ts) VALUES (?,?,?,?,?)", [
    (21, "lee", "user", "hello", "2030-03-01T06:00:00.000001"),
    (22, "lee", "assistant", "hi", "2030-03-01T06:00:00.000002"),
    (23, "sam", "user", "already in the table", "2030-03-02T10:00:05.123456"),
    (24, "sam", "assistant", "already answered", "2030-03-02T10:00:05.223456"),
    (25, "sam", "user", "newer than the oldest", "2030-03-02T11:00:01.000000"),
    (26, "sam", "assistant", "newer answer", "2030-03-02T11:00:01.100000"),
])
c.execute("INSERT INTO summaries VALUES ('sam', 'old summary', 26, '2030-03-02T12:00:00')")
c.commit()
c.close()


def rows(sql, *a):
    c = sqlite3.connect(DB)
    try:
        return c.execute(sql, a).fetchall()
    finally:
        c.close()


print("dry run")
buf = io.StringIO()
with redirect_stdout(buf):
    hr.main(["--dry-run", "--db", DB, "--archive-dir", ARCH])
out = buf.getvalue()
check("dry run writes nothing", rows("SELECT COUNT(*) FROM turns")[0][0] == 6)
check("dry run counts per day", "2030-03-01: 7" in out and "2030-03-02: 4" in out, out)
check("dry run names the duplicates skipped", "duplicates skipped" in out, out)
check("the key is never printed", KEY.decode() not in out)
check("Lee: nothing older to restore", "lee:" in out and "0 to restore" in out.split("lee:")[1].split("\n")[0], out)

print("run")
buf = io.StringIO()
with redirect_stdout(buf):
    hr.main(["--run", "--db", DB, "--archive-dir", ARCH])
out = buf.getvalue()
sam = rows("SELECT id, role, content, ts FROM turns WHERE user='sam' ORDER BY id")
restored = [r for r in sam if r[0] < 23]
check("a backup was made first", any(f.startswith("history.db.bak_") for f in os.listdir(D)), os.listdir(D))
check("11 turns restored", len(restored) == 11, len(restored))
check("they take ids below Sam's oldest, skipping Lee's", [r[0] for r in restored] == list(range(1, 12)),
      [r[0] for r in restored])
check("in time order", [r[3] for r in restored] == sorted(r[3] for r in restored))
check("newlines restored", restored[0][2] == "first question\nsecond line", restored[0][2])
check("Chip's tag stripped", restored[1][2] == "first answer", restored[1][2])
check("a repeated question restored once",
      sum(1 for r in restored if r[2] == "look this up") == 1)
check("both answers to it kept", any(r[2] == "On it." for r in restored)
      and any(r[2] == "Here is what I found." for r in restored))
after = [r for r in restored if r[2] == "after midnight"]
check("past midnight dated the next day", after and after[0][3].startswith("2030-03-02T00:30"), after)
check("the table's oldest turn is not doubled",
      sum(1 for r in sam if r[2] == "already in the table") == 1)
check("nothing newer than the oldest restored",
      not any(r[2] in ("newer than the oldest", "much later") for r in restored))
check("unstamped lines are skipped, not stored", not any("garbage" in r[2] for r in sam))
check("the history window is untouched", rows("SELECT last_turn_id FROM summaries")[0][0] == 26)
from skills import history as H  # noqa: E402
H.HISTORY_DB = DB
win = H.get_history("sam")
check("restored turns never enter the window", all(t["content"] not in ("morning", "late one") for t in win), win)

print("a re-run adds nothing")
buf = io.StringIO()
with redirect_stdout(buf):
    hr.main(["--run", "--db", DB, "--archive-dir", ARCH])
check("idempotent", rows("SELECT COUNT(*) FROM turns WHERE user='sam'")[0][0] == len(sam), buf.getvalue())

print("too few free ids: the oldest are left out and said so")
c = sqlite3.connect(DB)
c.execute("DELETE FROM turns WHERE user='sam' AND id < 23")
c.executemany("INSERT INTO turns (id, user, role, content, ts) VALUES (?,?,?,?,?)",
              [(i, "lee", "user", "filler", "2030-02-01T00:00:00") for i in range(1, 21)])
c.commit()
c.close()
buf = io.StringIO()
with redirect_stdout(buf):
    hr.main(["--dry-run", "--db", DB, "--archive-dir", ARCH])
check("no free ids: all 11 left out", "11 oldest left out" in buf.getvalue(), buf.getvalue())

print("from a backup copy: exact rows first, then the archives for anything older")
import tarfile  # noqa: E402
DB = os.path.join(D, "live2.db")
c = sqlite3.connect(DB)
c.executescript("""
CREATE TABLE turns (id INTEGER PRIMARY KEY AUTOINCREMENT, user TEXT NOT NULL, role TEXT NOT NULL,
                    content TEXT NOT NULL, ts TEXT NOT NULL);
CREATE TABLE summaries (user TEXT PRIMARY KEY, summary TEXT, last_turn_id INTEGER, updated TEXT);
""")
c.executemany("INSERT INTO turns VALUES (?,?,?,?,?)", [
    (21, "lee", "user", "hello", "2030-03-01T06:00:00.000001"),
    (23, "sam", "user", "already in the table", "2030-03-02T10:00:05.123456"),
    (24, "sam", "assistant", "already answered", "2030-03-02T10:00:05.223456")])
c.commit()
c.close()
BK = os.path.join(D, "backup_copy.db")
c = sqlite3.connect(BK)
c.execute("CREATE TABLE turns (id INTEGER PRIMARY KEY, user TEXT, role TEXT, content TEXT, ts TEXT)")
c.executemany("INSERT INTO turns VALUES (?,?,?,?,?)",
              [(i, "sam", "user" if i % 2 else "assistant", f"old turn {i}", f"2030-02-28T12:{i:02d}:00.5")
               for i in range(13, 21)]
              + [(21, "lee", "user", "hello", "2030-03-01T06:00:00.000001"),
                 (22, "sam", "user", "newer than live's oldest", "2030-03-02T11:00:00"),
                 (23, "sam", "user", "already in the table", "2030-03-02T10:00:05.123456")])
c.commit()
c.close()
buf = io.StringIO()
with redirect_stdout(buf):
    hr.main(["--dry-run", "--db", DB, "--archive-dir", ARCH, "--backup", BK])
check("dry run with a backup writes nothing", rows("SELECT COUNT(*) FROM turns")[0][0] == 3, buf.getvalue())
check("dry run counts the backup rows", "8 turns back from the backup" in buf.getvalue(), buf.getvalue())
TGZ = os.path.join(D, "chip_backup_20300305_020001.tar.gz")
with tarfile.open(TGZ, "w:gz") as t:
    t.add(BK, arcname="mnt/data/chip/data/memory/chip_history.db")
buf = io.StringIO()
with redirect_stdout(buf):
    hr.main(["--run", "--db", DB, "--archive-dir", ARCH, "--backup", TGZ])
back = rows("SELECT id, content, ts FROM turns WHERE user='sam' AND id < 23 ORDER BY id")
check("the backup's deleted rows come back with their own ids and times",
      back == [(i, f"old turn {i}", f"2030-02-28T12:{i:02d}:00.5") for i in range(13, 21)], back)
check("a row newer than live's oldest is not taken", not any("newer than" in b[1] for b in back))
check("a used id is never overwritten", rows("SELECT user FROM turns WHERE id=21")[0][0] == "lee")
check("the archives add nothing newer than the backup's oldest", "from the archives" in buf.getvalue()
      and "Restored 8 turns from the backup and 0 from the archives" in buf.getvalue(), buf.getvalue())

print()
if FAILS:
    print(f"FAILED {len(FAILS)}: " + ", ".join(FAILS))
    sys.exit(1)
print("ALL PASS")
