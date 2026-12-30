#!/usr/bin/env python3
"""Flag the vault documents that were filed as sensitive but never marked (security triage F-06, 29 Dec 2026).

  venv/bin/python3 scripts/vault_flags.py --dry-run            work out the proposal and send the ADMIN the list
  venv/bin/python3 scripts/vault_flags.py --dry-run --no-send  the same, nothing sent
  venv/bin/python3 scripts/vault_flags.py --run                apply the saved proposal (backs up the vault first)
      --leave 12,15       leave these as they are
      --business 21,22    file these under the business's domain
      --finance 23        file these as personal finance, flagged
      --open 24           file these as proposed but don't flag them

This prints counts and document numbers only. What the documents are goes to the admin's phone: a short message with
one line per finance document, and the full list as a text file. The proposal is saved (0600) and --run applies the latest
file, so what runs is what was shown; a document that changed since is skipped.

A model reads every candidate and says what it is; the label it was filed under is only how it became one, since a
stored label can be wrong. Candidates:
  filed under an always-sensitive domain and never flagged -> filed where it belongs; flagged only if that is sensitive
  any other domain, opening text matches the patterns      -> flagged if it really holds someone's private details
"""
import argparse
import concurrent.futures as cf
import glob
import json
import os
import sqlite3
import sys
from datetime import datetime

os.umask(0o077)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import chip_config  # noqa: E402
from skills import vault_flags as F  # noqa: E402

VAULT_DB = os.environ.get("CHIP_VAULT_DB") or f"{chip_config.WORKSPACE}/data/memory/chip_vault.db"
OUT_DIR = os.environ.get("CHIP_VAULT_FLAGS_DIR") or f"{chip_config.WORKSPACE}/data/audit"
KINDS = {"media_auto": "photo", "media_save": "photo", "produced_doc": "made by Chip", "signal": "upload", "pdf": "PDF"}


def one_line(text, n=110):
    """A document's own opening words, without the "[Image: name]" / "[Produced document: title]" wrapper."""
    t = " ".join((text or "").split())
    if t.startswith("[Image:") and "]" in t:
        t = t.split("]", 1)[1].strip()
    elif t.startswith("[Produced document:"):
        t = t[len("[Produced document:"):].strip()
    return t[:n].rstrip() + ("…" if len(t) > n else "")


def domains():
    """{name: what goes there}: the household's own list, plus the ones uploads use and finance."""
    out = {d.strip(): "" for d in chip_config.TAXONOMY_EXAMPLES.split(",") if d.strip()}
    out.update(chip_config.VAULT_DOMAINS)
    out["finance"] = "a person's own bank, card, pay, tax, insurance or benefits paper"
    return out


def read(text, filed, ask=None):
    """{"line", "domain", "private"} from one model reading, or None when it failed."""
    if ask is None:
        def ask(p):
            from skills import llm
            return llm.gemini_sync(p, model=llm.GHELIUM, json_mode=True, thinking=llm.G_REASON, timeout=90)
    doms = domains()
    try:
        d = json.loads(ask(
            "A household keeps this document's text in its files. Say what it is and where it belongs. Return JSON only: "
            '{"line": "what it is, at most 12 words", "domain": "one name from the list", "private": true or false}\n'
            "Domains:\n" + "".join(f"  {k}{': ' + v if v else ''}\n" for k, v in doms.items())
            + "personal is only for a person's own papers: identity, health, legal, family, employment records. Coursework, "
            "lecture slides, case studies, articles, recipes and photos of things are never personal, whoever took them. "
            f"The household's business is {chip_config.BUSINESS_DOMAIN}: its receipts, loans and equipment go there, not in "
            "finance.\nprivate = it holds a real person's private details (ID or account numbers, health, pay, legal "
            "matters, home life), not just a word like salary or settlement in general text.\n"
            f"It is filed under {filed} now; that label is often wrong.\n\nTEXT:\n{(text or '')[:3000]}"))
        dom = F.normal_domain(d.get("domain"))
        if dom not in doms:
            raise ValueError("a domain that isn't on the list")
        return {"line": " ".join(str(d.get("line", "")).split())[:120], "domain": dom, "private": d.get("private") is True}
    except Exception as e:
        print(f"  a reading failed ({type(e).__name__})")
        return None


def propose(conn, ask=None):
    """The candidates with where each belongs ("to") and whether it's flagged there. A failed reading keeps the
    label and the flag: closed is the safe side."""
    items, texts = [], []
    for did, name, dom, src in conn.execute(
            "SELECT id, filename, domain, source_type FROM documents WHERE IFNULL(sensitive, 0) = 0 ORDER BY id"):
        chunks = [r[0] or "" for r in conn.execute(
            "SELECT chunk_text FROM chunks WHERE document_id=? ORDER BY chunk_index LIMIT ?", (did, F.SAMPLE_CHUNKS))]
        filed = F.normal_domain(dom)
        if not chunks or not F.flag_for(dom, chunks, src):
            continue
        items.append({"id": did, "name": name, "domain": dom, "source": src, "line": one_line(chunks[0]),
                      "group": "label" if filed in chip_config.ALWAYS_SENSITIVE else "pattern", "to": dom, "flag": 1})
        texts.append("\n".join(chunks))
    with cf.ThreadPoolExecutor(10) as ex:
        reads = list(ex.map(lambda it_t: read(it_t[1], it_t[0]["domain"], ask), zip(items, texts)))
    for it, r in zip(items, reads):
        it["read"] = r is not None
        if r is None:
            continue
        it["line"] = r["line"] or it["line"]
        if it["group"] == "label":
            it["to"] = r["domain"]
            it["flag"] = int(r["domain"] in chip_config.ALWAYS_SENSITIVE or r["private"])
        else:
            it["flag"] = int(r["private"])
    return items


def groups(items):
    """[(heading, rows)]: what changes, then what doesn't."""
    g = lambda f: [i for i in items if f(i)]  # noqa: E731
    return [("mark sensitive", g(lambda i: i["flag"])),
            ("not personal after all: file where they belong, stay open", g(lambda i: not i["flag"] and i["to"] != i["domain"])),
            ("no change", g(lambda i: not i["flag"] and i["to"] == i["domain"]))]


def message(items):
    out = ["Vault check, sorted by what each document is. Nothing has changed yet."]
    for head, rows in groups(items):
        if rows:
            by = {}
            for i in rows:
                by[i["to"]] = by.get(i["to"], 0) + 1
            out.append(f"\n{len(rows)} {head} (" + ", ".join(f"{n} {d}" for d, n in sorted(by.items(), key=lambda x: -x[1])) + ")")
    out.append("\nThe attached list has every one with its number. Tell Claude Code OK, or the numbers that are wrong.")
    return "\n".join(out)


def listing(items):
    out = ["Vault check: what each document is, and what would change", ""]
    for head, rows in groups(items):
        if rows:
            out += [f"{head.upper()} ({len(rows)})"]
            for i in sorted(rows, key=lambda i: (i["to"], i["id"])):
                move = f"{i['domain']} -> {i['to']}" if i["to"] != i["domain"] else i["domain"]
                out.append(f"{i['id']:>6}  {i['line']}\n        [{move}, {KINDS.get(i['source'], i['source'])}]"
                           + ("" if i["read"] else "  (couldn't be read: kept closed)"))
            out.append("")
    return "\n".join(out)


def ids(s):
    return {int(x) for x in (s or "").replace(" ", "").split(",") if x}


def apply(conn, items, leave=(), business=(), finance=(), opened=()):
    """Change exactly the planned documents that are still as planned. Returns (flagged, moved, skipped) id lists."""
    flagged, moved, skipped = [], [], []
    with conn:
        for i in items:
            did, to, flag = i["id"], i["to"], i["flag"]
            if did in leave:
                continue
            if did in business:
                to, flag = chip_config.BUSINESS_DOMAIN, 0
            elif did in finance:
                to, flag = "finance", 1
            elif did in opened:
                flag = 0
            if to in chip_config.ALWAYS_SENSITIVE and did not in opened:
                flag = 1
            if to == i["domain"] and not flag:
                continue
            row = conn.execute("SELECT domain, IFNULL(sensitive, 0) FROM documents WHERE id=?", (did,)).fetchone()
            if row is None or row[0] != i["domain"] or row[1]:
                skipped.append(did)
                continue
            conn.execute("UPDATE documents SET domain=?, sensitive=? WHERE id=?", (to, flag, did))
            if to != row[0]:
                conn.execute("UPDATE chunks SET domain=?, sensitive=? WHERE document_id=?", (to, flag, did))
                moved.append(did)
            else:
                conn.execute("UPDATE chunks SET sensitive=? WHERE document_id=?", (flag, did))
            if flag:
                flagged.append(did)
    return flagged, moved, skipped


def main(argv=None):
    ap = argparse.ArgumentParser(description="Flag sensitive vault documents that were never marked.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--run", action="store_true")
    ap.add_argument("--no-send", action="store_true")
    for o in ("--leave", "--business", "--finance", "--open"):
        ap.add_argument(o, default="")
    a = ap.parse_args(argv)
    if not (chip_config.ALWAYS_SENSITIVE >= {"personal", "finance"} and chip_config.BUSINESS_DOMAIN):
        print("config/domains.py first: ALWAYS_SENSITIVE needs personal and finance, and BUSINESS_DOMAIN a name")
        return 2
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if a.dry_run:
        conn = sqlite3.connect(f"file:{VAULT_DB}?mode=ro", uri=True)
        items = propose(conn)
        os.makedirs(OUT_DIR, exist_ok=True)
        base = os.path.join(OUT_DIR, f"vault_flags_{stamp}")
        with open(base + ".json", "w") as f:
            json.dump(items, f)
        with open(base + ".txt", "w") as f:
            f.write(listing(items))
        for head, rows in groups(items):
            by = {}
            for i in rows:
                by.setdefault(f"{i['domain']} -> {i['to']}" if i["to"] != i["domain"] else i["domain"], []).append(i["id"])
            print(f"{head}: {len(rows)}", by)
        if a.no_send:
            print("not sent")
        else:
            from skills import outbox
            ok = outbox.direct_send(message(items), attachments=[base + ".txt"])
            print("list sent to the admin" if ok else "SENDING FAILED: the admin has not seen the list")
            return 0 if ok else 1
        return 0
    plans = sorted(glob.glob(os.path.join(OUT_DIR, "vault_flags_*.json")))
    if not plans:
        print("no saved proposal: --dry-run first")
        return 2
    items = json.load(open(plans[-1]))
    known = {i["id"] for i in items}
    leave, business, finance, opened = ids(a.leave), ids(a.business), ids(a.finance), ids(a.open)
    if (leave | business | finance | opened) - known:
        print("not in the proposal:", sorted((leave | business | finance | opened) - known))
        return 2
    conn = sqlite3.connect(VAULT_DB, timeout=60)
    bak = f"{VAULT_DB}.bak_{stamp}"
    with sqlite3.connect(bak) as dst:
        conn.backup(dst)
    print("vault backed up")
    flagged, moved, skipped = apply(conn, items, leave, business, finance, opened)
    print(f"flagged {len(flagged)}, filed elsewhere {len(moved)}, left {len(leave)}, "
          f"skipped (changed since) {len(skipped)} {skipped}")
    left = conn.execute("SELECT COUNT(*) FROM chunks c JOIN documents d ON d.id = c.document_id WHERE "
                        f"d.domain IN ({','.join('?' * len(chip_config.ALWAYS_SENSITIVE))}) AND IFNULL(c.sensitive, 0) = 0",
                        sorted(chip_config.ALWAYS_SENSITIVE)).fetchone()[0]
    print("chunks in always-sensitive domains still unflagged:", left)
    return 0


if __name__ == "__main__":
    sys.exit(main())
