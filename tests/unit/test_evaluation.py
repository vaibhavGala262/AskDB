from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from askkdb.evaluation import results_match


@pytest.mark.parametrize(
    ("expected", "actual"),
    [
        ([(3,)], [(3.0,)]),
        ([(Decimal("1.333333"),)], [(1.33,)]),
        ([("a", 1), ("b", 2)], [("b", 2), ("a", 1)]),
        ([("a", 1)], [(1, "a")]),
        ([("a", 1)], [(99, "a", 1)]),
        ([(datetime(2026, 4, 1, tzinfo=UTC), 1)], [(date(2026, 4, 1), 1)]),
        ([(None,)], [(None,)]),
        ([], []),
    ],
)
def test_equivalent_results(expected: list, actual: list) -> None:
    assert results_match(expected, actual)


@pytest.mark.parametrize(
    ("expected", "actual"),
    [
        ([(3,)], [(4,)]),
        ([(1,)], [(1,), (1,)]),
        ([(None,)], [(0,)]),
        ([(1,)], []),
        # Every column matches on its own, but the pairs differ.
        ([("a", 1), ("b", 2)], [("a", 2), ("b", 1)]),
        # One result column cannot stand in for two expected ones.
        ([(5, 5)], [(5,)]),
    ],
)
def test_different_results(expected: list, actual: list) -> None:
    assert not results_match(expected, actual)
