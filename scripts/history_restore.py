#!/usr/bin/env python3
"""Put back the conversation turns the old history prune deleted (21 Dec 2026).

Until 21 Dec skills/history.prune kept only the newest 2,000 turns per person, so the
oldest turns were deleted nightly (one person's earliest turns). The dream cycle's
nightly buffer archives still hold them: data/memory/archive/
buffer_<user>_YYYYMMDD_HHMMSS.txt.gz[.enc], gzip, Fernet-encrypted with the .env key
(the dream cycle's own scheme). One line per turn: "[HH:MM] <Name>: text" or
"[HH:MM] Chip: text", newlines written as " \\n ".

  venv/bin/python3 scripts/history_restore.py --dry-run   counts per person and day, writes nothing
  venv/bin/python3 scripts/history_restore.py --run       backs up chip_history.db, then inserts
  ... --backup <chip_history.db copy | chip_backup_*.tar.gz>
      first puts back the exact rows (original id, time and text) an older copy of the
      table still has; the archives then fill in anything older than that.

Rules:
- only turns older than the person's oldest turn still in the table;
- no duplicates: a turn in the oldest turn's minute is skipped when the same person,
  role and text is already there, and a repeated user line (a deferred answer writes
  the question twice) is restored once;
- each restored turn takes a free id BELOW the person's oldest id, in time order. The
  history window and search_history read by id, so a restored turn with a new high id
  would be taken for the newest. If there are not enough free ids, the oldest turns
  that don't fit are left out, and the output says how many;
- a line's date comes from the archive before it (the buffer is wiped when each
  archive is made); the clock going backwards means midnight passed;
- the key is read from the environment / .env and never printed.
"""
import argparse
import gzip
import os
import re
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_DEFAULT = os.path.join(ROOT, "data", "memory", "chip_history.db")
ARCHIVE_DEFAULT = os.path.join(ROOT, "data", "memory", "archive")
NAME_RE = re.compile(r"^buffer_([a-z0-9]+)_(\d{8}_\d{6})\.txt\.gz(\.enc)?$")
LINE_RE = re.compile(r"^\[(\d\d):(\d\d)\] ([^:]{1,40}): (.*)$")
TAG_RE = re.compile(r"^\[[^\]]+\]\s*")       # log_to_buffer strips Chip's tag the same way


def _fernet():
    key = os.environ.get("DREAM_ENCRYPT_KEY")
    if not key:
        try:
            from dotenv import load_dotenv
            load_dotenv(os.path.join(ROOT, ".env"))
            key = os.environ.get("DREAM_ENCRYPT_KEY")
        except ImportError:
            pass
    if not key:
        return None
    from cryptography.fernet import Fernet
    return Fernet(key.encode())


def read_archive(path, fernet):
    raw = open(path, "rb").read()
    if path.endswith(".enc"):
        if fernet is None:
            raise RuntimeError("encrypted archive and no DREAM_ENCRYPT_KEY")
        raw = fernet.decrypt(raw)
    return gzip.decompress(raw).decode("utf-8", "replace")


def archives(archive_dir):
    """{user: [(made_at, path), ...]} oldest first."""
    out = defaultdict(list)
    for name in os.listdir(archive_dir):
        m = NAME_RE.match(name)
        if m:
            out[m.group(1)].append((datetime.strptime(m.group(2), "%Y%m%d_%H%M%S"),
                                    os.path.join(archive_dir, name)))
    for v in out.values():
        v.sort()
    return out


def parse(text, start, made_at, user):
    """The turns in one buffer, dated. start = when the buffer was last wiped."""
    turns, unparsed, cur, prev_m = [], 0, start.date(), start.hour * 60 + start.minute
    seq = Counter()
    for line in text.splitlines():
        if not line.strip():
            continue
        m = LINE_RE.match(line)
        if not m:
            unparsed += 1
            continue
        hh, mm, who, body = int(m.group(1)), int(m.group(2)), m.group(3), m.group(4)
        minute = hh * 60 + mm
        if minute < prev_m:
            cur += timedelta(days=1)
        prev_m = minute
        when = datetime.combine(cur, datetime.min.time()).replace(hour=hh, minute=mm)
        if when > made_at:          # can't be later than the archive itself
            when = made_at.replace(second=0, microsecond=0)
        if who == "Chip":
            role, body = "assistant", TAG_RE.sub("", body)
        elif who.lower() == user:
            role = "user"
        else:
            unparsed += 1
            continue
        body = body.replace(" \\n ", "\n")
        key = when.strftime("%Y-%m-%dT%H:%M")
        seq[key] += 1
        turns.append({"role": role, "content": body, "minute": key,
                      "ts": f"{key}:00.{seq[key]:06d}"})
    return turns, unparsed


def plan(db, archive_dir, fernet):
    c = sqlite3.connect(db)
    used = {r[0] for r in c.execute("SELECT id FROM turns")}
    report = {}
    for user, files in sorted(archives(archive_dir).items()):
        oldest = c.execute("SELECT id, ts FROM turns WHERE user=? ORDER BY id LIMIT 1",
                           (user,)).fetchone()
        if not oldest:
            report[user] = {"skip": "no turns in the table for this person"}
            continue
        oldest_id, oldest_ts = oldest
        oldest_min = oldest_ts[:16]
        existing_edge = {(r[0], r[1]) for r in c.execute(
            "SELECT role, content FROM turns WHERE user=? AND substr(ts,1,16)=?", (user, oldest_min))}
        cands, unparsed, dupes, prev_made = [], 0, 0, None
        for made_at, path in files:
            start = prev_made or (made_at - timedelta(days=1))
            prev_made = made_at
            if start.strftime("%Y-%m-%dT%H:%M") > oldest_min:
                continue                      # this buffer is wholly newer than the table's oldest
            turns, bad = parse(read_archive(path, fernet), start, made_at, user)
            unparsed += bad
            last_user = None
            for t in turns:
                if t["minute"] > oldest_min:
                    break
                if t["minute"] == oldest_min and (t["role"], t["content"]) in existing_edge:
                    dupes += 1
                    continue
                if t["role"] == "user":
                    if t["content"] == last_user:
                        dupes += 1
                        continue
                    last_user = t["content"]
                cands.append(t)
        free = [i for i in range(1, oldest_id) if i not in used]
        left_out = max(0, len(cands) - len(free))
        keep = cands[left_out:]
        ids = free[:len(keep)]
        report[user] = {"oldest_id": oldest_id, "oldest_ts": oldest_ts, "found": len(cands),
                        "free_ids": len(free), "left_out": left_out, "dupes": dupes,
                        "unparsed": unparsed, "rows": list(zip(ids, keep)),
                        "by_day": Counter(t["minute"][:10] for t in keep)}
    c.close()
    return report


def show(report):
    for user, r in report.items():
        if "skip" in r:
            print(f"{user}: {r['skip']}")
            continue
        print(f"{user}: oldest in the table #{r['oldest_id']} {r['oldest_ts'][:16]}; "
              f"{r['found']} older turns in the archives; {len(r['rows'])} to restore "
              f"(free ids below #{r['oldest_id']}: {r['free_ids']})")
        for day, n in sorted(r["by_day"].items()):
            print(f"    {day}: {n}")
        extra = []
        if r["left_out"]:
            extra.append(f"{r['left_out']} oldest left out (no free id)")
        if r["dupes"]:
            extra.append(f"{r['dupes']} duplicates skipped")
        if r["unparsed"]:
            extra.append(f"{r['unparsed']} lines not read")
        if extra:
            print("    " + "; ".join(extra))
        if r["rows"]:
            print(f"    ids #{r['rows'][0][0]}..#{r['rows'][-1][0]}, "
                  f"{r['rows'][0][1]['ts'][:16]} to {r['rows'][-1][1]['ts'][:16]}")


def backup_source(path, workdir):
    """A readable chip_history.db from a copy of it or from a nightly backup tarball
    (only that one member is read, streamed to a temp file)."""
    if not path.endswith((".tar.gz", ".tgz")):
        return path
    with tarfile.open(path, "r:gz") as t:
        for m in t:
            if m.isfile() and m.name.endswith("data/memory/chip_history.db"):
                out = os.path.join(workdir, "backup_history.db")
                with t.extractfile(m) as src, open(out, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                return out
    raise RuntimeError(f"no data/memory/chip_history.db in {path}")


def plan_backup(db, source):
    """{user: [row, ...]}: rows of the older copy whose id is free in the live table and
    which are older than that person's oldest live turn — the turns the prune deleted,
    exactly as they were."""
    live = sqlite3.connect(db)
    used = {r[0] for r in live.execute("SELECT id FROM turns")}
    oldest = {u: (i, t) for u, i, t in live.execute(
        "SELECT t.user, t.id, t.ts FROM turns t "
        "JOIN (SELECT user, MIN(id) AS mid FROM turns GROUP BY user) m ON t.id = m.mid")}
    live.close()
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    out = defaultdict(list)
    for row in src.execute("SELECT id, user, role, content, ts FROM turns ORDER BY id"):
        i, user, _role, _content, ts = row
        if i in used or user not in oldest:
            continue
        if i < oldest[user][0] and ts < oldest[user][1]:
            out[user].append(row)
    src.close()
    return out


def show_backup(rows):
    if not rows:
        print("backup: nothing the live table is missing")
        return
    for user, rs in sorted(rows.items()):
        days = Counter(r[4][:10] for r in rs)
        print(f"{user}: {len(rs)} turns back from the backup, ids #{rs[0][0]}..#{rs[-1][0]}, "
              f"{rs[0][4][:16]} to {rs[-1][4][:16]}")
        for day, n in sorted(days.items()):
            print(f"    {day}: {n}")


def apply_backup(db, rows):
    flat = [r for rs in rows.values() for r in rs]
    if flat:
        c = sqlite3.connect(db)
        with c:
            c.executemany("INSERT INTO turns (id, user, role, content, ts) VALUES (?,?,?,?,?)", flat)
        c.close()
    return len(flat)


def backup(db):
    dest = f"{db}.bak_{datetime.now():%Y%m%d_%H%M%S}"
    src, dst = sqlite3.connect(db), sqlite3.connect(dest)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    return dest


def apply(db, report):
    rows = [(i, user, t["role"], t["content"], t["ts"])
            for user, r in report.items() if "rows" in r for i, t in r["rows"]]
    if not rows:
        return 0
    c = sqlite3.connect(db)
    with c:
        c.executemany("INSERT INTO turns (id, user, role, content, ts) VALUES (?,?,?,?,?)", rows)
    c.close()
    return len(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--run", action="store_true")
    ap.add_argument("--db", default=DB_DEFAULT)
    ap.add_argument("--archive-dir", default=ARCHIVE_DEFAULT)
    ap.add_argument("--backup", help="an older chip_history.db, or a chip_backup_*.tar.gz")
    a = ap.parse_args(argv)
    work = tempfile.mkdtemp(prefix="history_restore_")
    try:
        target = a.db
        if a.dry_run:                       # every step runs on a temp copy
            target = os.path.join(work, "dry_run.db")
            src, dst = sqlite3.connect(a.db), sqlite3.connect(target)
            with dst:
                src.backup(dst)
            src.close()
            dst.close()
        else:
            print(f"Backed up to {backup(a.db)}")
        from_backup = 0
        if a.backup:
            rows = plan_backup(target, backup_source(a.backup, work))
            show_backup(rows)
            from_backup = apply_backup(target, rows)
        report = plan(target, a.archive_dir, _fernet())
        show(report)
        from_archives = apply(target, report)
        if a.dry_run:
            print(f"\nDry run: would restore {from_backup} from the backup and {from_archives} "
                  f"from the archives; nothing written.")
        else:
            print(f"\nRestored {from_backup} turns from the backup and {from_archives} from the archives.")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
