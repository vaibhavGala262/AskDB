from datetime import UTC, date
from zoneinfo import ZoneInfo

import pytest

from askkdb.periods import find_later_periods, find_periods

TODAY = date(2026, 7, 1)


def later(text: str, earlier: str = "last month") -> list[tuple[str, str]]:
    before = find_periods(earlier, TODAY, UTC)
    found = find_later_periods(text, TODAY, UTC, before)
    return [(f"{p.start:%Y-%m-%d}", f"{p.end:%Y-%m-%d}") for p in found]


@pytest.mark.parametrize(
    ("earlier", "text", "start", "end"),
    [
        ("last month", "and the month before?", "2026-05-01", "2026-06-01"),
        ("last month", "And the month before that?", "2026-05-01", "2026-06-01"),
        ("last month", "what about the previous month", "2026-05-01", "2026-06-01"),
        ("last month", "the prior month please", "2026-05-01", "2026-06-01"),
        ("last month", "the month before for Germany", "2026-05-01", "2026-06-01"),
        ("last month", "and the 3 months before that?", "2026-03-01", "2026-06-01"),
        ("last 3 months", "the 3 months before", "2026-01-01", "2026-04-01"),
        ("last quarter", "the previous quarter", "2026-01-01", "2026-04-01"),
        ("last year", "the year before", "2024-01-01", "2025-01-01"),
        ("last week", "and the week before?", "2026-06-15", "2026-06-22"),
        ("yesterday", "and the day before?", "2026-06-29", "2026-06-30"),
        ("this month", "and the month before?", "2026-06-01", "2026-07-01"),
        # These still count from today.
        ("last month", "and last quarter?", "2026-04-01", "2026-07-01"),
        ("last quarter", "and last month?", "2026-06-01", "2026-07-01"),
    ],
)
def test_later_periods(earlier: str, text: str, start: str, end: str) -> None:
    assert later(text, earlier) == [(start, end)]


@pytest.mark.parametrize(
    ("earlier", "text"),
    [
        ("last month", "and the year before?"),  # June of last year, or all of it?
        ("last month", "the month before June"),
        ("last month", "and for Germany?"),
        ("in May 2026", "and the month before?"),  # Only the model knows what that was.
        ("in May 2026", "and the previous month?"),  # Not June, which is what today suggests.
        ("last month or last year", "and the month before?"),
        ("last week", "and the month before?"),
        ("last 10 days", "and the month before?"),
        ("last month", "the previous 0 months"),
    ],
)
def test_left_to_the_model(earlier: str, text: str) -> None:
    assert later(text, earlier) == []


def test_saved_periods_keep_their_zone() -> None:
    zone = ZoneInfo("Europe/Berlin")  # Winter time begins between these two months.
    before = find_periods("last month", date(2026, 12, 1), zone)
    saved = [p._replace(start=p.start.astimezone(UTC), end=p.end.astimezone(UTC)) for p in before]
    [found] = find_later_periods("the month before", date(2026, 12, 1), zone, saved)
    assert found.start.isoformat() == "2026-10-01T00:00:00+02:00"
    assert found.end.isoformat() == "2026-11-01T00:00:00+01:00"
