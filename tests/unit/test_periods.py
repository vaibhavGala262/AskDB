from datetime import date
from zoneinfo import ZoneInfo

import pytest

from askkdb.periods import check_periods, find_periods

UTC = ZoneInfo("UTC")
WEDNESDAY = date(2026, 7, 1)


@pytest.mark.parametrize(
    ("text", "today", "start", "end"),
    [
        ("sales last month", WEDNESDAY, "2026-06-01", "2026-07-01"),
        ("sales LAST  month", date(2026, 1, 15), "2025-12-01", "2026-01-01"),
        ("past 3 months", WEDNESDAY, "2026-04-01", "2026-07-01"),
        ("last week", WEDNESDAY, "2026-06-22", "2026-06-29"),
        ("this week", WEDNESDAY, "2026-06-29", "2026-07-06"),
        ("last quarter", WEDNESDAY, "2026-04-01", "2026-07-01"),
        ("last quarter", date(2026, 2, 10), "2025-10-01", "2026-01-01"),
        ("last year", WEDNESDAY, "2025-01-01", "2026-01-01"),
        ("last month", date(2024, 3, 31), "2024-02-01", "2024-03-01"),
        ("in the last 30 days", WEDNESDAY, "2026-06-01", "2026-07-01"),
        ("yesterday", date(2026, 3, 1), "2026-02-28", "2026-03-01"),
        ("today", WEDNESDAY, "2026-07-01", "2026-07-02"),
    ],
)
def test_phrases_become_exact_dates(text: str, today: date, start: str, end: str) -> None:
    [period] = find_periods(text, today, UTC)
    assert (period.start.date().isoformat(), period.end.date().isoformat()) == (start, end)


@pytest.mark.parametrize(
    "text",
    [
        "the last 2 customers",
        "last day of June",
        "the last month of 2025",
        "last 0 days",
        "last name",
        "in June 2026",
        "thisweek",
    ],
)
def test_other_wording_is_left_alone(text: str) -> None:
    assert find_periods(text, WEDNESDAY, UTC) == []


def test_days_start_at_midnight_in_the_business_timezone() -> None:
    # The offset differs between the two ends because clocks changed in between.
    [period] = find_periods("last month", date(2026, 4, 5), ZoneInfo("Europe/London"))
    assert period.start.isoformat() == "2026-03-01T00:00:00+00:00"
    assert period.end.isoformat() == "2026-04-01T00:00:00+01:00"


JUNE = find_periods("last month", WEDNESDAY, UTC)


@pytest.mark.parametrize(
    ("sql", "values"),
    [
        ("... >= :a AND ... < :b", ["2026-06-01", "2026-07-01T00:00:00+00:00"]),
        ("... >= '2026-06-01' AND ... < '2026-07-01'", []),
        ("... >= :a AND ... < :b", ["2026-06-01T02:00:00+02:00", "2026-07-01T00:00:00Z"]),
    ],
)
def test_matching_dates_are_stated(sql: str, values: list[object]) -> None:
    assert check_periods(JUNE, sql, values) == ["Last month: 2026-06-01 to 2026-06-30 (UTC)"]


@pytest.mark.parametrize(
    "values",
    [
        ["2026-06-01", "2026-06-30"],  # loses almost all of the last day
        ["2026-05-01", "2026-06-01"],
        [6, 2026, "June"],
        [],
    ],
)
def test_other_dates_are_flagged(values: list[object]) -> None:
    [note] = check_periods(JUNE, "SELECT 1", values)
    assert note.startswith("Check this: last month means 2026-06-01 to 2026-06-30")


def test_a_period_still_running_needs_no_end() -> None:
    periods = find_periods("this month", WEDNESDAY, UTC)
    assert check_periods(periods, "", ["2026-07-01"])[0].startswith("This month: 2026-07-01")
