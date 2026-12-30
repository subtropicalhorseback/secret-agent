"""config/brief.yaml (gitignored; config/brief.example.yaml is the shape)."""
import copy

DEFAULTS = {"shadow": True, "recipient": "admin", "max_articles": 60, "max_selected_claims": 18,
            "max_claims_per_doc": 10,
            "schedule": {"start": "05:45", "vpn_wait_until": "06:00", "hard_stop": "06:25", "deliver_by": "06:30"},
            "recurrence": {"window_days": 7, "threshold": 3, "max_lines": 3}, "grouping": {"cos_min": 0.80},
            "novelty": {"repeat_cos": 0.90, "window_days": 7, "repeat_factor": 0.3},
            "validate": {"c4_mode": "log_only"}, "compose": {"effort": "medium"},
            "interests": [], "sources": [], "instruments": {}, "location": {},
            # layout: sections (one section per interest, capped) | news (one "Morning news" section,
            # stories by importance; 6 Dec 2026). news.words is the whole section's word budget.
            "layout": "sections", "news": {"id": "news", "title": "Morning news", "words": 2000}}


def load(data=None):
    if data is None:
        import chip_config
        data = chip_config.load_yaml_config("brief") or {}
    out = copy.deepcopy(DEFAULTS)
    for k, v in data.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        else:
            out[k] = v
    for it in out["interests"]:
        it.setdefault("why", it.get("label", it["id"]))
        it.setdefault("keywords", []); it.setdefault("exclude_keywords", []); it.setdefault("words", 100)
    return out


def interest(cfg, iid):
    return next((i for i in cfg["interests"] if i["id"] == iid), None)
