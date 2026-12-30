"""
config/routing_constants.example.py — generic router vocabulary (exemplar)
==========================================================================
quick_route() in coordinator.py uses these constants to route short and
keyword-obvious messages without an LLM call. This file ships with the repo as
a neutral starting point; copy it to config/routing_constants.py (gitignored)
and replace the vocabulary with the language your own household actually uses.
If config/routing_constants.py exists it is loaded instead of this file.

Every name below is read by the coordinator. Keep them all defined.
"""

# Messages at or under this word count skip the router and RAG entirely.
FAST_PATH_WORDS = 7

# Exact short replies that skip everything (acks, greetings, filler).
FAST_PATH_EXACT = {
    "yeah", "yep", "nope", "ok", "okay", "k", "noted", "thanks", "ty",
    "got it", "sounds good", "makes sense", "sure", "fine", "no", "yes",
    "correct", "exactly", "right", "agreed", "confirmed", "hmm",
    "interesting", "fair", "understood", "one sec", "never mind",
    "lol", "nice", "good", "great", "perfect", "done",
}

# Any message containing one of these phrases routes to a vault search.
VAULT_PHRASES = [
    "search my files", "look in my documents", "what do my notes say",
    "find the document", "check the vault", "pull up the file",
]

# domain -> keywords. A keyword hit tags the message with that domain so the
# right context sections and RAG filters are applied. Domain names should
# match the domains your vault and config/context/*.md files use.
DOMAIN_KEYWORDS = {
    "home": [
        "garden", "lawn", "garage", "repair", "plumbing", "appliance",
        "pantry", "recipe", "groceries", "maintenance schedule",
    ],
    "health": [
        "doctor", "appointment", "prescription", "symptom", "dentist",
        "checkup", "vaccine", "allergy", "medication",
    ],
    "learning": [
        "homework", "syllabus", "lecture", "assignment", "exam", "study",
        "reading list", "course", "professor",
    ],
    "research": [
        "investigate", "sources", "citation", "literature", "dataset",
        "methodology", "primary source", "background on",
    ],
    "personal": [
        "birthday", "anniversary", "vacation", "gift", "family", "weekend",
    ],
    "professional": [
        "resume", "interview", "career", "meeting", "deadline", "project plan",
        "quarterly", "stakeholder",
    ],
}

# Openers that signal a conversational pivot rather than a lookup.
CONVERSATIONAL_STARTS = [
    "btw", "fyi", "also", "one more thing", "quick question",
    "while we're here", "for context", "actually", "wait,", "hold on",
    "i meant", "i mean", "correction:", "scratch that",
]

# Phrases that signal the message wants real analysis (heavier model).
ANALYTICAL_TRIGGERS = [
    "analyze", "compare", "synthesize", "evaluate", "assess",
    "difference between", "pros and cons", "implications", "break down",
    "walk me through", "explain why", "explain how",
]

# Per-household vocabulary hooks. ADMIN_VOCABULARY holds shorthand that should
# bias routing toward the admin's domains; PARTNER_TOPICS holds topics that
# belong to another user and must be EXCLUDED from the admin's domain signals.
ADMIN_VOCABULARY = set()
PARTNER_TOPICS = set()

# ── Browse run timing and handoff (FIX-0006, 20 Nov 2026) ─────────────────────
# Read through skills/browse_capture.conf(), which falls back to the same
# defaults if this file is missing or unreadable.
#
# The delay bounds are per-request cosmetic hygiene applied before each
# discrete interaction (click, form field entry, submit). They are explicitly
# NOT a volume control and must not be repurposed as one.
BROWSE_ACTION_DELAY_MIN  = 0.3     # seconds, uniform random, lower bound
BROWSE_ACTION_DELAY_MAX  = 1.3     # seconds, uniform random, upper bound

# Ranked candidate readings the vision oracle returns, and therefore the
# retry budget a caller may burn through before giving up on a capture.
BROWSE_VISION_CANDIDATES = 3

# How long a browse worker blocks waiting for the coordinator to reply DOWN
# before taking its defined default (finalise, record the timeout, emit a
# terminus to the user). Blocking forever is prohibited.
BROWSE_REPLY_DEADLINE_S  = 90

# Heartbeat age at which a run counts as stalled and the staleness check
# synthesises a stall notice. Must exceed the slowest legitimate single step.
BROWSE_STALL_AFTER_S     = 180

# Thread notes (skills/threads.py): "on" replaces the rolling summary with one dated
# note per topic for every person who has thread state (scripts/threads_backfill.py).
THREADS_MODE = "off"

# Tool search (21 Dec 2026): "owner" = the admin's own Claude turns load only
# tool_calling.CORE_TOOLS and find the rest with Anthropic's server-side tool search (deferred
# tools stay out of the cached prefix); "off" = every tool loaded. Restart Chip after changing it.
TOOL_SEARCH = "off"

# Fact retrieval (skills/memory_recall.py): "fts" = keywords only, "hybrid" = keywords plus
# meaning, "pages" = hybrid plus consolidated topic pages. Env CHIP_MEMORY_RETRIEVAL overrides.
MEMORY_RETRIEVAL = "fts"

# Outbound send gate (skills/send_gate.py): "enforce" refuses a send that breaks the one-reply rule;
# "observe" only logs it. A missing or invalid value falls back to observe and sends one alert.
SEND_GATE_MODE = "enforce"
