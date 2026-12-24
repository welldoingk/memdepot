"""Dates and periods in a question, found with fixed rules (no model call).

"2026-12-02", "2026년 12월 2일", "12월 2일", "12/2", "11월", "2026-11", "어제", "지난주", "3일 전", "yesterday",
"last week" ... A date without a year is the most recent such date that is not after `now`.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

@dataclass(frozen=True)
class Period:
    text: str            # the words of the question that gave this period
    start: dt.date
    end: dt.date         # inclusive
    kind: str            # day | week | month


# --------------------------------------------------------------------------- date arithmetic
def _date(y: int, m: int, d: int) -> dt.date | None:
    try:
        return dt.date(y, m, d)
    except ValueError:
        return None


def _month(y: int, m: int) -> tuple[dt.date, dt.date] | None:
    if not 1 <= m <= 12:
        return None
    nxt = dt.date(y + (m == 12), m % 12 + 1, 1)
    return dt.date(y, m, 1), nxt - dt.timedelta(days=1)


def _recent_day(m: int, d: int, now: dt.date) -> dt.date | None:
    """Most recent month/day that is not after `now` (looks back far enough for 2월 29일)."""
    for y in range(now.year, now.year - 9, -1):
        day = _date(y, m, d)
        if day and day <= now:
            return day
    return None


def _recent_month(m: int, now: dt.date) -> tuple[dt.date, dt.date] | None:
    span = _month(now.year, m)
    if span and span[0] > now:
        span = _month(now.year - 1, m)
    return span


def _week(day: dt.date) -> tuple[dt.date, dt.date]:
    monday = day - dt.timedelta(days=day.weekday())
    return monday, monday + dt.timedelta(days=6)


def _shift_month(day: dt.date, back: int) -> tuple[dt.date, dt.date]:
    idx = day.year * 12 + (day.month - 1) - back
    return _month(idx // 12, idx % 12 + 1)


# --------------------------------------------------------------------------- period rules
# Tried in this order; a rule never reads characters an earlier rule has used, so "2026년 12월 2일"
# is one day and not also "12월". A dotted or dashed number without a year ("5.1.92", "10-20") is
# never a date; "M/D" needs a real month and day and no digit, slash or dot next to it.
_SEP = r"[-./]"
_RULES: list[tuple[str, re.Pattern]] = [
    ("ymd", re.compile(rf"(?<![\d./-])(20\d{{2}}){_SEP}(\d{{1,2}}){_SEP}(\d{{1,2}})(?![\d/-]|\.\d)")),
    ("ymd", re.compile(r"(?<!\d)(20\d{2})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일")),
    ("ym", re.compile(r"(?<!\d)(20\d{2})\s*년\s*(\d{1,2})\s*월")),
    ("ym", re.compile(r"(?<![\d./-])(20\d{2})-(0[1-9]|1[0-2])(?![\d/-]|\.\d)")),
    ("md", re.compile(r"(?<!\d)(\d{1,2})\s*월\s*(\d{1,2})\s*일")),
    ("md", re.compile(r"(?<![\d./-])(\d{1,2})/(\d{1,2})(?![\d/-]|\.\d)")),
    ("m", re.compile(r"(?<!\d)(\d{1,2})\s*월(?!\s*요일)")),
    ("days_ago", re.compile(r"(?<!\d)(\d{1,3})\s*일\s*전")),
    ("days_ago", re.compile(r"(?<![A-Za-z0-9])(\d{1,3})\s+days?\s+ago(?![A-Za-z0-9])", re.IGNORECASE)),
    ("day-2", re.compile(r"그저께|그제(?!야|서야)")),
    ("day-1", re.compile(r"어제|(?<![A-Za-z0-9])yesterday(?![A-Za-z0-9])", re.IGNORECASE)),
    ("day-0", re.compile(r"오늘|(?<![A-Za-z0-9])today(?![A-Za-z0-9])", re.IGNORECASE)),
    ("week-1", re.compile(r"지난\s*주|저번\s*주|(?<![A-Za-z0-9])last\s+week(?![A-Za-z0-9])", re.IGNORECASE)),
    ("week-0", re.compile(r"이번\s*주|(?<![A-Za-z0-9])this\s+week(?![A-Za-z0-9])", re.IGNORECASE)),
    ("month-1", re.compile(r"지난\s*달|저번\s*달|(?<![A-Za-z0-9])last\s+month(?![A-Za-z0-9])", re.IGNORECASE)),
    ("month-0", re.compile(r"이번\s*달|이달|(?<![A-Za-z0-9])this\s+month(?![A-Za-z0-9])", re.IGNORECASE)),
]


def _resolve(rule: str, m: re.Match, now: dt.date) -> tuple[dt.date, dt.date, str] | None:
    if rule == "ymd":
        day = _date(int(m[1]), int(m[2]), int(m[3]))
        return (day, day, "day") if day else None
    if rule == "ym":
        span = _month(int(m[1]), int(m[2]))
        return (*span, "month") if span else None
    if rule == "md":
        day = _recent_day(int(m[1]), int(m[2]), now)
        return (day, day, "day") if day else None
    if rule == "m":
        span = _recent_month(int(m[1]), now)
        return (*span, "month") if span else None
    if rule == "days_ago":
        n = int(m[1])
        if not 1 <= n <= 366:
            return None
        day = now - dt.timedelta(days=n)
        return day, day, "day"
    unit, _, back = rule.partition("-")
    back = int(back)
    if unit == "day":
        day = now - dt.timedelta(days=back)
        return day, day, "day"
    if unit == "week":
        return (*_week(now - dt.timedelta(days=7 * back)), "week")
    return (*_shift_month(now, back), "month")


def find_periods(query: str, now: dt.date) -> list[Period]:
    used = [False] * len(query)
    found: list[tuple[int, Period]] = []
    for rule, pattern in _RULES:
        for m in pattern.finditer(query):
            if any(used[m.start():m.end()]):
                continue
            span = _resolve(rule, m, now)
            used[m.start():m.end()] = [True] * (m.end() - m.start())   # "2월 30일" is no date, and not "2월" either
            if span is not None:
                found.append((m.start(), Period(m.group(0), *span)))
    out: list[Period] = []
    for _, p in sorted(found, key=lambda x: x[0]):
        if not any((p.start, p.end) == (o.start, o.end) for o in out):
            out.append(p)
    return out
