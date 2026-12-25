"""Work out phrases like "last month" in code.

Models are unreliable at calendar arithmetic, and a period that is one day short looks
perfectly normal in the result. So the app does the arithmetic, tells the model the
answer, and then checks that the query used it.
"""

import re
from datetime import date, datetime, timedelta, tzinfo
from typing import NamedTuple

_PHRASE = re.compile(
    r"\b(?:(?P<exact>today|yesterday)"
    r"|(?P<this>this)\s+(?P<this_unit>week|month|quarter|year)"
    r"|(?:last|past|previous)\s+(?:(?P<count>\d{1,3})\s+(?P<units>day|week|month|quarter|year)s?"
    # "last day" and "last month of 2025" are about something else.
    r"|(?P<unit>week|month|quarter|year)))\b(?!\s+of\b)",
    re.IGNORECASE,
)
_MONTHS = {"month": 1, "quarter": 3, "year": 12}
_DATE_LITERAL = re.compile(r"'(\d{4}-\d{2}-\d{2}[^']*)'")


class Period(NamedTuple):
    phrase: str
    start: datetime
    end: datetime  # not included
    is_over: bool

    def describe(self) -> str:
        last_day = self.end - timedelta(days=1)
        return f"{self.start:%Y-%m-%d} to {last_day:%Y-%m-%d} ({self.start.tzname()})"


def _shift_months(first: date, months: int) -> date:
    index = first.year * 12 + first.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def _containing(unit: str, today: date) -> date:
    """The first day of the calendar unit that today is in. Weeks start on Monday."""
    if unit == "day":
        return today
    if unit == "week":
        return today - timedelta(days=today.weekday())
    size = _MONTHS[unit]
    return date(today.year, (today.month - 1) // size * size + 1, 1)


def _step(unit: str, start: date, count: int) -> date:
    if unit in _MONTHS:
        return _shift_months(start, _MONTHS[unit] * count)
    return start + timedelta(days=count * (7 if unit == "week" else 1))


def find_periods(text: str, today: date, zone: tzinfo) -> list[Period]:
    """Every relative period named in the text. "Last" always means complete units."""
    found: dict[str, Period] = {}
    for match in _PHRASE.finditer(text):
        exact = (match["exact"] or "").lower()
        unit = (match["this_unit"] or match["units"] or match["unit"] or "day").lower()
        current = _containing(unit, today)
        if match["this"] or exact == "today":
            start, end = current, _step(unit, current, 1)
        else:
            start, end = _step(unit, current, -int(match["count"] or 1)), current
        phrase = " ".join(match[0].lower().split())
        if start < end:
            bounds = [datetime(d.year, d.month, d.day, tzinfo=zone) for d in (start, end)]
            found[phrase] = Period(phrase, bounds[0], bounds[1], is_over=end <= today)
    return list(found.values())


def _moment(value: object, zone: tzinfo | None) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    # A date without a zone means midnight in the zone we work in.
    return moment if moment.tzinfo else moment.replace(tzinfo=zone)


def uses(value: object, moment: datetime) -> bool:
    """True if a parameter value means exactly this moment."""
    return _moment(value, moment.tzinfo) == moment


def check_periods(periods: list[Period], sql: str, values: list[object]) -> list[str]:
    """Say which dates each phrase meant, and warn if the query used others."""
    if not periods:
        return []
    zone = periods[0].start.tzinfo
    used = {_moment(value, zone) for value in [*values, *_DATE_LITERAL.findall(sql)]}
    notes = []
    for period in periods:
        # A period still running needs no upper bound.
        expected = {period.start, period.end} if period.is_over else {period.start}
        if expected <= used:
            notes.append(f"{period.phrase.capitalize()}: {period.describe()}")
        else:
            notes.append(
                f"Check this: {period.phrase} means {period.describe()}, but the query "
                "uses different dates."
            )
    return notes
