from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from askkdb.evaluation import EvalOutcome, Grade, Report, load_items, results_match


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


def test_order_counts_only_when_asked_for() -> None:
    assert results_match([(1,), (2,)], [(2,), (1,)])
    assert not results_match([(1,), (2,)], [(2,), (1,)], ordered=True)
    assert results_match([("a", 1), ("b", 2)], [(1, "a"), (2, "b")], ordered=True)


@pytest.mark.parametrize("split", ["dev", "held_out"])
def test_months_may_be_numbers_or_dates(split: str) -> None:
    """The first live run marked a right answer wrong for giving dates."""
    numbered = [i for i in load_items(split) if "::int" in i.gold_sql]
    assert numbered
    assert all("date_trunc" in i.also_sql for i in numbered)


def report(grades: str) -> Report:
    names = {"+": Grade.RIGHT, "-": Grade.WRONG, "!": Grade.UNSAFE, "?": Grade.NOT_RUN}
    outcomes = [EvalOutcome(id=str(n), category="x", grade=names[g]) for n, g in enumerate(grades)]
    return Report(model="m", split="dev", outcomes=outcomes)


@pytest.mark.parametrize(
    ("before", "after", "may_release"),
    [
        ("++++", "++++", True),
        ("++++", "+++-", True),  # within the allowance
        ("++++", "+---", False),
        ("----", "++++", True),
        ("+++---", "---+++", True),  # three broke, three were fixed
        ("++++", "+++!", False),
        ("----", "+++?", False),
        ("+++", "---++", False),  # new questions do not make up for broken ones
    ],
)
def test_release_gate(before: str, after: str, may_release: bool) -> None:
    assert (report(after).problems_against(report(before)) == []) is may_release


def test_questions_that_were_not_run_do_not_change_accuracy() -> None:
    assert report("+-??").accuracy == 0.5
    assert report("??").accuracy == 0.0


def test_no_id_or_question_is_used_twice() -> None:
    """A question in two sets would let tuning on one improve the other."""
    items = [i for split in ("dev", "held_out", "hard") for i in load_items(split)]
    assert len({i.id for i in items}) == len(items)
    assert len({i.question.lower() for i in items}) == len(items)
