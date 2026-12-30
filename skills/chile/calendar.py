"""
skills/chile/calendar.py — which lesson is on which day (spec 7.3, I10)
========================================================================
Computed from the syllabus `course` block: weekdays from start to end,
minus the skip ranges. The dates printed in Lesson 00 are never parsed.
"""
from datetime import date, timedelta


def _d(x):
    return x if isinstance(x, date) else date.fromisoformat(str(x))


def lesson_days(course):
    """Every lesson date, in order (index 0 is lesson 1)."""
    start, end = _d(course["start"]), _d(course["end"])
    skips = [(_d(a), _d(b)) for a, b in course.get("skip", [])]
    out, d = [], start
    while d <= end:
        if d.weekday() < 5 and not any(a <= d <= b for a, b in skips):
            out.append(d)
        d += timedelta(days=1)
    return out


def lesson_for(day, course):
    """Lesson number on `day`, or None if it isn't a lesson day."""
    days = lesson_days(course)
    try:
        return days.index(_d(day)) + 1
    except ValueError:
        return None


def date_for(n, course):
    days = lesson_days(course)
    if not 1 <= int(n) <= len(days):
        raise ValueError(f"no lesson {n}: the course has {len(days)}")
    return days[int(n) - 1]


def next_lesson_day(after, course):
    """(n, date) of the first lesson day strictly after `after`, or None."""
    after = _d(after)
    for i, d in enumerate(lesson_days(course), 1):
        if d > after:
            return i, d
    return None
