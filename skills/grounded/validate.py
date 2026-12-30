"""
skills/grounded/validate.py — every composed block checked by code (5.5)
=======================================================================
  C1  every text block with >=4 word characters has >=1 citation      enforce
  C2  every citation's document index and block range are valid        enforce
  C3  every number in the block appears in the cited span of a cited
      claim (across languages too)                                      enforce
  C4  case-sensitive whole-word scan for every canonical name and alias
      of entities in this run's claim set; each one found must belong
      to a claim the block cites. Amendment A4: a match in first position
      is skipped unless that token also appears capitalised mid-sentence
      somewhere in the same run ("Total output rose" is not TotalEnergies).
                                                                         log_only through shadow
  C4m model tagging of entities in the block, compared with the cited
      claims' entities (catches names outside the run)                  log_only
  C5  section word count within its budget                              enforce
  C6  a paragraph never opens mid-sentence (its first word all lower
      case: "in his second stint…"; "iPhone" and "eBay" are fine)       enforce
An enforced violation: retry once with the violation list; a second one:
drop the offending blocks — and any later sentence of the same paragraph
that leans on what was dropped ("That law…", "…," he said, or one that
opens mid-sentence — kept, capitalised, when the dropped block ended in a
colon); a paragraph's
opening survives as the next kept sentence. A section left empty records a
validation_emptied gap. Every outcome goes to validator_log.
"""
import json
import re

from skills.grounded import entities, store, verify

ENFORCED = ("C1", "C2", "C3", "C5", "C6")
C5_SLACK = 0.15    # a section may run 15% over its word budget before C5 fails (29 Nov 2026)


def _log(conn, run_id, rule, mode, outcome, detail="", draft_id=None):
    conn.execute("INSERT INTO validator_log (run_id, draft_id, rule, mode, outcome, detail, at) "
                 "VALUES (?,?,?,?,?,?,?)", (run_id, draft_id, rule, mode, outcome, str(detail)[:500], store.now()))


# A sentence that leans on one before it for its subject: a pronoun or a
# "that law" / "the company" opener, or a quote put to "he" or "she".
_DANGLING = re.compile(
    r"^(?:(?:That|This|These|Those|Such)\s+[a-z]\w*|It|It's|He|She|They|His|Her|Its|Their|There"
    r"|The (?:move|law|deal|plan|measure|decision|change|shift|bill|agreement|company|firm|group|ministry"
    r"|government|report|statement|announcement|reinstatement|island|country|president|minister|official"
    r"|officials|source|sources|project|policy|program|programme|case|incident|attack)\b)\b"
    r"|\b(?:it|he|she|they) (?:cites|cited|said|says|added|adds|told|noted|wrote|argued)\b")


def dangling(text):
    """True when a sentence can't stand alone (its subject is in a sentence
    the reader may not see)."""
    return bool(_DANGLING.search(str(text or "").lstrip(" \"'\u201c\u2018(")))


def opens_mid_sentence(text):
    """True when text starts like the back half of a sentence: its first word
    is all lower-case letters (29 Nov 2026: "is believed by US intelligence…",
    the subject lost upstream). "iPhone", "eBay", "¿Qué" and numbers pass."""
    m = re.match(r"[\s\"'\u201c\u2018(]*([^\W\d_]+)\b", str(text or ""))
    return bool(m) and m.group(1).islower() and m.group(1) == m.group(1).lower() \
        and not re.match(r"[\s\"'\u201c\u2018(]*[^\W\d_]+[A-Z]", str(text or ""))


def _words(t):
    """Words as a reader counts them: whitespace-separated, with a letter or
    digit in them ("12.5" and "U.S." are one word each)."""
    return sum(1 for tok in str(t).split() if re.search(r"\w", tok))


class RunNames:
    """Names (canonical + aliases) of the entities in a run's claim set, and
    which tokens appear capitalised mid-sentence anywhere in the run."""

    def __init__(self, conn, claim_ids, run_texts=()):
        eids = {r[0] for r in conn.execute(
            f"SELECT entity_id FROM claim_entities WHERE claim_id IN ({','.join('?' * len(claim_ids)) or 'NULL'})",
            list(claim_ids))}
        self.names = entities.names_for(conn, eids)            # {eid: [names]}
        self.claim_entities = {}
        for cid in claim_ids:
            self.claim_entities[cid] = {r[0] for r in conn.execute(
                "SELECT entity_id FROM claim_entities WHERE claim_id=?", (cid,))}
        self.mid_caps = set()
        for t in run_texts:
            for s in re.split(r"(?<=[.!?])\s+", t):
                toks = s.split()
                for tok in toks[1:]:
                    w = tok.strip(".,;:!?\"'()[]“”‘’")
                    if w[:1].isupper():
                        self.mid_caps.add(w)


def c4_hits(block, cited_ids, rn):
    """Names in the block not linked to a cited claim: [(name, entity_id)]."""
    allowed = set()
    for cid in cited_ids:
        allowed |= rn.claim_entities.get(cid, set())
    text = block["text"]
    first = re.match(r"^[\W_]*(\w[\w'’-]*)", text)
    first_tok = first.group(1) if first else ""
    hits = []
    for eid, names in rn.names.items():
        if eid in allowed:
            continue
        for n in names:
            for m in re.finditer(rf"(?<!\w){re.escape(n)}(?!\w)", text):
                initial = m.start() == (first.start(1) if first else -1)
                if initial and n.split()[0] == first_tok and first_tok not in rn.mid_caps:
                    continue                                    # A4: sentence-initial, never seen mid-sentence
                hits.append((n, eid))
                break
    return hits


def check_section(conn, run_id, blocks, claims, word_budget, rn, c4_mode="log_only", c4m=None,
                  draft_id=None):
    """Returns (violations, per_block_flags). violations: enforced problems
    as text lines for the retry note. per_block_flags[i]: set of enforced
    rules block i broke."""
    by_id = {c["claim_id"]: c for c in claims}
    problems, flags = [], []
    for i, b in enumerate(blocks):
        f = set()
        if len(re.findall(r"\w", b["text"])) >= 4 and not b["citations"]:
            f.add("C1"); problems.append(f"Block {i + 1} has no citation: {b['text'][:80]!r}")
        if (i == 0 or b.get("para_start")) and opens_mid_sentence(b["text"]):
            f.add("C6"); problems.append(f"Block {i + 1} starts a paragraph mid-sentence (no subject): "
                                         f"{b['text'][:60]!r}")
        for di, a, e in b["citations"]:
            if di != 0 or a is None or not (0 <= a < e <= len(claims)):
                f.add("C2"); problems.append(f"Block {i + 1} cites an invalid block range.")
                break
        spans = set()
        for cid in b["claim_ids"]:
            spans |= verify.numbers_in(by_id[cid]["cited_text"]) if cid in by_id else set()
        missing = verify.numbers_in(b["text"]) - spans
        if missing:
            f.add("C3"); problems.append(f"Block {i + 1} has numbers not in its cited claims: {sorted(missing)}")
        hits = c4_hits(b, b["claim_ids"], rn)
        if hits:
            _log(conn, run_id, "C4", c4_mode, "hit", f"block {i + 1}: {hits}", draft_id)
            if c4_mode == "enforce":
                f.add("C4"); problems.append(f"Block {i + 1} names {[h[0] for h in hits]} without citing them.")
        else:
            _log(conn, run_id, "C4", c4_mode, "pass", f"block {i + 1}", draft_id)
        if c4m is not None:
            try:
                extra = c4m(b, [by_id[c] for c in b["claim_ids"] if c in by_id])
                _log(conn, run_id, "C4m", "log_only", "hit" if extra else "pass", f"block {i + 1}: {extra}",
                     draft_id)
            except Exception as e:
                _log(conn, run_id, "C4m", "log_only", "error", str(e), draft_id)
        for rule in ENFORCED[:3]:
            _log(conn, run_id, rule, "enforce", "fail" if rule in f else "pass", f"block {i + 1}", draft_id)
        if "C6" in f:
            _log(conn, run_id, "C6", "enforce", "fail", f"block {i + 1}", draft_id)
        flags.append(f)
    words = sum(_words(b["text"]) for b in blocks)
    over = bool(word_budget) and words > word_budget * (1 + C5_SLACK)
    if over:
        problems.append(f"The section has {words} words; the limit is {word_budget}.")
    _log(conn, run_id, "C5", "enforce", "fail" if over else "pass", f"{words}/{word_budget}", draft_id)
    conn.commit()
    return problems, flags


def trim_to_budget(blocks, word_budget):
    """Fit a section to its budget (with C5_SLACK) by dropping whole paragraphs
    from the end; only a single remaining paragraph loses trailing sentences."""
    if not word_budget or not blocks:
        return list(blocks)
    limit = word_budget * (1 + C5_SLACK)
    paras = []
    for b in blocks:
        if not paras or b.get("para_start"):
            paras.append([])
        paras[-1].append(b)
    total = lambda ps: sum(_words(b["text"]) for p in ps for b in p)  # noqa: E731
    while len(paras) > 1 and total(paras) > limit:
        paras.pop()
    flat = [b for p in paras for b in p]
    while len(flat) > 1 and sum(_words(b["text"]) for b in flat) > limit:
        flat.pop()
    return flat


def compose_validated(conn, run_id, section_id, claims, prompt, title, word_budget, compose,
                      c4_mode="log_only", c4m=None, run_texts=(), gap=True):
    """compose → check → (retry once) → drop offending blocks → trim to budget.
    `compose(retry_note)` returns blocks. Returns the kept blocks; an emptied
    section records a validation_emptied gap."""
    rn = RunNames(conn, [c["claim_id"] for c in claims], list(run_texts) + [c["text"] for c in claims])
    blocks = compose(None)
    problems, flags = check_section(conn, run_id, blocks, claims, word_budget, rn, c4_mode, c4m)
    if problems and not any(flags):
        # Only too long (29 Nov 2026: C5 failed every day, and each failure paid
        # for a full rewrite that was then cut from the end mid-story anyway).
        # Stories come most consequential first: drop whole ones from the end.
        kept = trim_to_budget(blocks, word_budget)
        _log(conn, run_id, "drop", "enforce", f"kept {len(kept)} of {len(blocks)} (length only)", section_id)
        blocks, problems = kept, []
    if problems:
        blocks = compose("\n".join(f"- {p}" for p in problems))
        problems, flags = check_section(conn, run_id, blocks, claims, word_budget, rn, c4_mode, c4m)
        if problems:
            kept, lost, opening, colon = [], False, False, False
            for b, f in zip(blocks, flags):
                if b.get("para_start"):
                    lost, opening, colon = False, True, False
                if not f and colon and opens_mid_sentence(b["text"]):
                    # After a dropped lead-in that ended in a colon ("On Saturday:"),
                    # the rest is a whole clause: keep it, capitalised (29 Nov 2026:
                    # otherwise the top story lost "the Tribunal decided…").
                    b = dict(b, text=b["text"][:1].upper() + b["text"][1:])
                    lost = colon = False
                if f or (lost and (dangling(b["text"]) or opens_mid_sentence(b["text"]))):
                    lost = True                       # what follows may lean on it ("…," he said;
                    colon = bool(f) and b["text"].rstrip().endswith(":")    # "in his second stint…")
                    continue
                colon = False
                if opening and not b.get("para_start"):
                    b = dict(b, para_start=True)      # the paragraph's opener was dropped
                opening = False
                kept.append(b)
            kept = trim_to_budget(kept, word_budget)           # C5: whole stories from the end
            _log(conn, run_id, "drop", "enforce", f"kept {len(kept)} of {len(blocks)}", section_id)
            blocks = kept
    if not blocks and gap:
        conn.execute("INSERT INTO gaps VALUES (?,?,?,?)", (run_id, section_id, "validation_emptied",
                                                            "every block failed validation"))
    conn.commit()
    return blocks
