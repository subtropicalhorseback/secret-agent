"""
skills/chile/syllabus.py — the course as data (spec 7.3, I10)
==============================================================
config/chile/syllabus.yaml (gitignored; config/chile/syllabus.example.yaml
is the committed shape). Lesson number, date, phase, topic and Spanish strand
come from here through code, never from a model. The loader refuses a file
that doesn't cover the computed calendar exactly.
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from skills.chile import calendar as cal  # noqa: E402

ROMAN = {1: "I", 2: "II", 3: "III", 4: "IV", 5: "V", 6: "VI", 7: "VII", 8: "VIII"}


class SyllabusError(ValueError):
    pass


def validate(data):
    """Raise SyllabusError unless the file covers the calendar exactly."""
    if not isinstance(data, dict) or not {"course", "phases", "lessons"} <= set(data):
        raise SyllabusError("needs course, phases and lessons")
    total = len(cal.lesson_days(data["course"]))
    seen = {}
    for row in data["lessons"]:
        n = row.get("n")
        if not isinstance(n, int):
            raise SyllabusError(f"lesson without a number: {row}")
        if n in seen:
            raise SyllabusError(f"lesson {n} appears twice")
        if not 1 <= n <= total:
            raise SyllabusError(f"lesson {n} is outside the calendar's 1–{total}")
        if not row.get("topic"):
            raise SyllabusError(f"lesson {n} has no topic")
        if len(row.get("anchors") or []) < 3:
            raise SyllabusError(f"lesson {n} needs at least 3 anchors")
        seen[n] = row
    missing = [n for n in range(1, total + 1) if n not in seen]
    if missing:
        raise SyllabusError(f"lessons missing: {missing[:10]}{'…' if len(missing) > 10 else ''}")
    covered = []
    for ph in data["phases"]:
        a, b = ph["lessons"]
        covered.extend(range(a, b + 1))
    if sorted(covered) != list(range(1, total + 1)):
        raise SyllabusError("phase ranges must cover every lesson exactly once")
    return True


def load(data=None):
    if data is None:
        import chip_config
        data = chip_config.load_yaml_config("chile/syllabus")
        if data is None:
            raise SyllabusError("no config/chile/syllabus(.example).yaml")
    validate(data)
    return data


def phase_of(n, data):
    for ph in data["phases"]:
        a, b = ph["lessons"]
        if a <= n <= b:
            return ph
    raise SyllabusError(f"no phase for lesson {n}")


def lesson(n, data=None):
    """Everything code knows about lesson n: number, date, phase, topic, strand."""
    data = data or load()
    row = next(r for r in data["lessons"] if r["n"] == n)
    ph = phase_of(n, data)
    d = cal.date_for(n, data["course"])
    return {"n": n, "date": d, "topic": row["topic"], "dated": bool(row.get("dated")),
            "anchors": list(row.get("anchors") or []), "sources": list(row.get("sources") or []),
            "phase": ph["n"], "phase_roman": ROMAN.get(ph["n"], str(ph["n"])),
            "phase_title": ph["title"], "strand": ph["strand"], "round": ph.get("round", 2),
            "live_practice": bool(ph.get("live_practice")), "fx": bool(row.get("fx")),
            "drive": n >= int(data["course"].get("drive_from_lesson", 1))}


def header_line(info):
    """Chile Curriculum — Lesson {n} · {weekday, d Month yyyy} · Phase {roman}: {title}"""
    d = info["date"]
    return (f"Chile Curriculum — Lesson {info['n']} · {d.strftime('%A')}, {d.day} "
            f"{d.strftime('%B %Y')} · Phase {info['phase_roman']}: {info['phase_title']}")


def lesson_today(today, data=None):
    data = data or load()
    n = cal.lesson_for(today, data["course"])
    return lesson(n, data) if n else None
