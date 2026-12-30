"""
vault_flags.py — which vault documents are sensitive, and when Chip may search them
====================================================================================
29 Dec 2026 (security triage, F-06). Two parts:

1. THE FLAG. One rule for every path that puts a document in the vault (Signal uploads, Chip's own documents, the
   PDF watcher, the re-readers, the nightly classifier). Until now only the watcher's folder list and the nightly
   classifier set chunks.sensitive, so uploads and produced documents filed as personal were never flagged and could
   be put into a chat prompt automatically. flag_for() decides:
     - a flag the caller already knows (a folder's, the old copy's) is never lowered;
     - a domain in ALWAYS_SENSITIVE (config/domains.py) is flagged. "finance" there means a person's own finances;
       a household business's money papers belong to that business's domain;
     - documents code writes itself (briefs, lessons, research, media reviews) are not keyword-matched;
     - everything else: the text patterns, on the document's first SAMPLE_CHUNKS chunks. Every caller uses the same
       sample, so the nightly pass can't undo what the ingest decided.

2. HIS PERMISSION. A flagged document never comes up on its own, and Chip's search leaves it out. When the open files
   hold nothing useful, code adds one question to the reply ("search the N sensitive documents that match?") and the
   admin's next message answers it in his own words. His words can also ask outright ("look in my personal files").
   Only the admin's own Signal message counts, never a scheduled turn and never one that read outside content; the
   permission covers that one turn.
"""
import re
import time

import chip_config

# ─── the flag ───────────────────────────────────────────────────────────────────────────────────────────────

SENSITIVITY_PATTERNS = [
    r'\b\d{3}-\d{2}-\d{4}\b',
    r'\b(?:paystub|payslip|pay stub|pay slip)\b',
    r'\b(?:W-2|W2|1099|1040|tax return)\b',
    r'\b(?:verification of employment|employment verification)\b',
    r'\b(?:offer letter|onboarding)\b',
    r'\b(?:transcript|academic record)\b',
    r'\b(?:lease agreement|rental agreement)\b',
    r'\b(?:settlement|attorney.client)\b',
    r'\b(?:medical record|diagnosis|prescription)\b',
    r'\b(?:bank statement|account statement|routing number)\b',
    r'\b(?:salary|compensation|annual pay|base pay)\b',
    r'\b(?:background check|background report|profile report)\b',
] + chip_config.EXTRA_SENSITIVITY_PATTERNS

SAMPLE_CHUNKS = 3
CODE_WRITTEN_SOURCES = {"analyze", "research", "crosscheck", "media_review"}
CODE_WRITTEN_DOMAINS = {"briefs", "chile"}


def normal_domain(domain):
    """The household's own name for a domain. The upload tagger makes up near-synonyms ("banking" for "finance");
    DOMAIN_ALIASES in config/domains.py folds them, so the ALWAYS_SENSITIVE list can't be missed by a synonym."""
    d = str(domain or "").strip().lower()
    return chip_config.DOMAIN_ALIASES.get(d, d)


def is_sensitive(domain, sample_text):
    if domain in chip_config.ALWAYS_SENSITIVE:
        return True
    if domain in chip_config.SENSITIVITY_IMMUNE:
        return False
    return any(re.search(p, sample_text or "", re.IGNORECASE) for p in SENSITIVITY_PATTERNS)


def flag_for(domain, chunks, source_type="", known=0):
    """1 or 0 for a whole document. chunks: its text pieces in order. known: a flag already decided elsewhere."""
    if known:
        return 1
    domain = normal_domain(domain)
    if domain not in chip_config.ALWAYS_SENSITIVE and (
            source_type in CODE_WRITTEN_SOURCES or domain in CODE_WRITTEN_DOMAINS):
        return 0
    return 1 if is_sensitive(domain, "\n".join(c or "" for c in list(chunks)[:SAMPLE_CHUNKS])) else 0


# ─── his permission to search them ──────────────────────────────────────────────────────────────────────────

OFFER_TTL = 1800
SEARCH_TOP = 10     # flagged documents counted per search
USEFUL = 0.58       # an open result scoring under this isn't useful (= coordinator.RAG_THRESHOLD, calibrated 21 Dec):
                    # the open search always returns its nearest few, however far off
_OFFERS = {}    # admin phone -> {"query", "n", "turn", "at"}: the question is out, his next message answers it
_GRANTS = {}    # admin phone -> (turn id, query): this turn may search the flagged documents

_PLAIN_YES = (r"(?:yes|yep|yeah|yup|sure(?: thing)?|ok(?:ay)?|please(?: do)?|go ahead|go for it|do it|do that|approved?|"
              r"i approve|granted|absolutely|of course|that'?s? (?:is )?(?:fine|ok(?:ay)?)|fine|you can|you may|"
              r"(?:search|check|look in|look through|go through|open) (?:them|those|these|it|the sensitive "
              r"(?:ones|files|documents|docs)))")
_YES_ONLY = re.compile(rf"^{_PLAIN_YES}(?:[\s,.!]+(?:and )?{_PLAIN_YES})*$", re.I)
_NO_ONLY = re.compile(r"^(?:no|nope|nah|no thanks?|no thank you|not now|don'?t|do not|never ?mind|skip it|cancel|stop|"
                      r"leave (?:it|them))$", re.I)
_ASKS = re.compile(r"\b(?:search|look|check|find|dig|go through|open|pull|read|see)\b.{0,80}?"
                   r"\b(?:sensitive|flagged|private|personal|confidential)\s+(?:\w+\s+)?"
                   r"(?:files?|docs?|documents?|records?|papers?|paperwork|folders?|vault)\b", re.I | re.S)
_NEGATED = re.compile(r"\b(?:don'?t|do not|not|never|without|except|excluding|leave out|skip|stay out)\b", re.I)


def _turn():
    """The open turn, when it began with the admin's own Signal message and has read nothing from outside."""
    from skills import provenance, send_gate
    t = send_gate.current()
    if t is None or t.sender != chip_config.ADMIN_PHONE or not provenance.memory_edit_allowed():
        return None
    return t


def question(n):
    docs = ("the 1 sensitive document that matches" if n == 1 else "the sensitive documents that match (10 or more)"
            if n >= SEARCH_TOP else f"the {n} sensitive documents that match")
    return f"I found nothing useful in the open files. OK to search {docs}?"


def offer(query, n):
    """Put the question on this turn's reply. '' when it went on, else why not."""
    from skills import confirmations, school_mail, send_gate
    t = _turn()
    if t is None:
        return "this turn can't ask"
    if confirmations.pending(t.sender) is not None or school_mail.offer_open(t.sender):
        return "another question is already waiting for his yes"
    if _OFFERS.get(t.sender, {}).get("turn") != t.id:       # one question a turn, however often the tool is called
        send_gate.add_note(question(n))
    _OFFERS[t.sender] = {"query": query, "n": n, "turn": t.id, "at": time.time()}
    return ""


def waiting(owner):
    """True while the question is out (a mail reminder offer must not take his 'yes')."""
    o = _OFFERS.get(owner)
    return bool(o and time.time() - o["at"] < OFFER_TTL)


def approves(text, n=2, ask_model=None):
    """Does this message say yes to the question? Plain yes and no are code; anything else is one yes/no from
    Gemini Helium. No answer, or a failed call, is a no: he gets asked again."""
    s = re.sub(r"\s+", " ", text or "").strip().rstrip(".!")
    if not s:
        return False
    if _YES_ONLY.match(s):
        return True
    if _NO_ONLY.match(s):
        return False
    if ask_model is None:
        def ask_model(p):
            from skills import llm
            return llm.gemini_sync(p, model=llm.GHELIUM, thinking=llm.G_YESNO, timeout=30)
    try:
        out = ask_model(
            "An assistant asked its owner this question:\n"
            f"\"{question(n)}\"\n\nThe owner's next message:\n\"\"\"\n{s[:600]}\n\"\"\"\n\n"
            "Does that message give permission to search the sensitive documents? A message about something else, "
            "a question back, or a condition is a no. Answer with one word: yes or no.")
        return str(out or "").strip().lower().startswith("yes")
    except Exception as e:
        print(f"⚠️ sensitive-search yes/no: {type(e).__name__}")
        return False


def on_message(turn, ask_model=None):
    """The admin's next message decides the open question, whatever it says: a yes grants that one turn, anything
    else closes it. Call before the model runs. Returns True when permission was given."""
    if turn is None or turn.internal or turn.origin != "signal" or turn.sender != chip_config.ADMIN_PHONE:
        return False
    o = _OFFERS.pop(turn.sender, None)
    if not o or time.time() - o["at"] >= OFFER_TTL:
        return False
    if not approves(turn.text, o["n"], ask_model):
        return False
    _GRANTS[turn.sender] = (turn.id, o["query"])
    _audit(o["query"], "allowed: his yes to the question")
    return True


def allowed():
    """True when this turn may search flagged documents: his yes to the question, or his own words asked for it."""
    t = _turn()
    if t is None:
        return False
    if _GRANTS.get(t.sender, (None, None))[0] == t.id:
        return True
    return bool(_ASKS.search(t.text or "") and not _NEGATED.search(t.text or ""))


def context_line(sender):
    """For the per-message context: he just said yes, and to what."""
    t = _turn()
    g = _GRANTS.get(sender)
    if t is None or not g or t.sender != sender or g[0] != t.id:
        return ""
    return (f"SENSITIVE DOCUMENTS: he has just agreed to a search of them for \"{g[1][:200]}\". Call search_vault with "
            "that query now and answer what he asked before.")


def _audit(query, outcome):
    try:
        from skills import provenance
        provenance.audit("search_vault", f"sensitive documents; query={query[:80]}", outcome)
    except Exception:
        pass


def search(query, ask_sensitive, rag):
    """The search_vault tool. rag = coordinator.retrieve_rag: open documents by default, sensitive="only" for the
    flagged ones that match closely."""
    ctx, score, names = rag(query)
    source = f" (source: {', '.join(names[:3])})" if names else ""
    turn = _turn()
    if turn is None:
        return f"{ctx[:3000]}{source}" if ctx else "No relevant results found in vault."
    s_ctx, _s, s_names = rag(query, sensitive="only", top_k=SEARCH_TOP)
    n = len(s_names)
    if allowed():
        _audit(query, f"searched: {n} matched")
        if not s_ctx:
            return ("None of the sensitive documents match that closely."
                    + (f"\n\nFrom the open documents:\n{ctx[:3000]}{source}" if ctx else ""))
        out = f"From documents marked sensitive (he allowed this search):\n{s_ctx[:6000]} (source: {', '.join(s_names[:5])})"
        return out + (f"\n\nFrom the open documents:\n{ctx[:1500]}{source}" if ctx else "")
    if not n:
        return f"{ctx[:3000]}{source}" if ctx else "No relevant results found in vault."
    useful = bool(ctx) and score >= USEFUL
    head = f"{ctx[:3000]}{source}" if useful else "Nothing useful in the open files."
    if useful and not ask_sensitive:
        return (f"{head}\n\n[{n} document{'s' if n != 1 else ''} marked sensitive also match{'es' if n == 1 else ''}. "
                "If the text above doesn't answer him, call search_vault again with ask_sensitive true: code then adds "
                "one question to your reply asking whether to search them.]")
    why = offer(query, n)
    if why:
        return f"{head}\n\n[{n} sensitive document(s) also match, but {why}. Say so if he needs them.]"
    return (f"{head}\n\n[Code added this question to your reply: \"{question(n)}\" Don't ask it again in your own words "
            "and don't guess what those documents say. His next message decides.]")
