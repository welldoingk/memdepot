"""Dates in a question: periods, dates without a year, relative dates."""
import datetime as dt

import pytest

from memdepot.queryparse import find_periods

NOW = dt.date(2026, 12, 11)   # a Friday


def spans(query, now=NOW):
    return [(p.start.isoformat(), p.end.isoformat(), p.kind) for p in find_periods(query, now)]


def day(iso):
    return [(iso, iso, "day")]


@pytest.mark.parametrize("query,expected", [
    ("12월 2일에 팀이 결정한 게 뭐였지?", day("2026-12-02")),
    ("2026-12-02에 뺀 계정이 뭐야?", day("2026-12-02")),
    ("2026.12.2 회의 결론", day("2026-12-02")),
    ("2025년 3월 1일 기록 찾아줘", day("2025-03-01")),
    ("12/2 배포에서 바뀐 것", day("2026-12-02")),
    ("11/28에 리드가 지시한 게 뭐였어?", day("2026-11-28")),
    ("11월에 본 GitHub 트렌딩 1위", [("2026-11-01", "2026-11-30", "month")]),
    ("12월 정리해줘", [("2026-12-01", "2026-12-31", "month")]),
    ("2026-11 회고", [("2026-11-01", "2026-11-30", "month")]),
    ("2025년 11월 지출", [("2025-11-01", "2025-11-30", "month")]),
    ("어제 팀이 뭐라고 했지?", day("2026-12-10")),
    ("오늘 한 일", day("2026-12-11")),
    ("그저께 장애 원인", day("2026-12-09")),
    ("3일 전 로그", day("2026-12-08")),
    ("지난주에 조사한 결론", [("2026-11-30", "2026-12-06", "week")]),
    ("이번 주 일정", [("2026-12-07", "2026-12-13", "week")]),
    ("지난달 전기요금", [("2026-11-01", "2026-11-30", "month")]),
    ("what did we decide yesterday?", day("2026-12-10")),
    ("summary of last week", [("2026-11-30", "2026-12-06", "week")]),
    ("12월 2일과 12월 5일 결정 비교", day("2026-12-02") + day("2026-12-05")),
])
def test_periods(query, expected):
    assert spans(query) == expected


def test_a_date_without_a_year_is_the_most_recent_one_not_after_now():
    assert spans("12월 25일 계획") == day("2025-12-25")              # this year's is still ahead
    assert spans("12월 2일 결정", dt.date(2026, 12, 1)) == day("2025-12-02")
    assert spans("12월 2일 결정", dt.date(2026, 12, 2)) == day("2026-12-02")
    assert spans("1월 회고") == [("2026-01-01", "2026-01-31", "month")]
    assert spans("12월 회고", dt.date(2026, 11, 30)) == [("2025-12-01", "2025-12-31", "month")]
    assert spans("2월 29일 기록") == day("2024-02-29")
    assert spans("지난달", dt.date(2026, 1, 15)) == [("2025-12-01", "2025-12-31", "month")]


@pytest.mark.parametrize("query", [
    "cli가 4.2.17에서 몇 버전으로 올라갔어?",      # dotted version
    "10-20명 정도 온다",                            # range
    "3개월 뒤에 갱신",                              # duration, not a month
    "24/7 운영",                                    # no 24th month
    "198.51.100.10/24 대역",                        # address
    "2월 30일",                                     # no such day, and not "2월" either
    "그제야 알았다",
    "메인 PC 그래픽카드가 뭐야?",
])
def test_not_a_date(query):
    assert spans(query) == []
