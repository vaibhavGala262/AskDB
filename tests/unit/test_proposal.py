import pytest
from pydantic import ValidationError

from askkdb.proposal import Param, SQLProposal, bind


def propose(sql: str | None, cannot: str | None = None, **params: object) -> SQLProposal:
    return SQLProposal.model_validate(
        {
            "sql": sql,
            "params": [{"name": k, "value": v} for k, v in params.items()],
            "cannot_answer": cannot,
        }
    )


@pytest.mark.parametrize(
    ("sql", "bound", "used"),
    [
        ("SELECT 1", "SELECT 1", None),
        ("SELECT 10 % 3", "SELECT 10 % 3", None),
        ("SELECT :a", "SELECT %(a)s", {"a": 1}),
        ("SELECT :a + :a", "SELECT %(a)s + %(a)s", {"a": 1}),
        ("SELECT :a WHERE x LIKE 'z%'", "SELECT %(a)s WHERE x LIKE 'z%%'", {"a": 1}),
        ("SELECT x::text, ':a'", "SELECT x::text, ':a'", None),
        ("SELECT :a::int", "SELECT %(a)s::int", {"a": 1}),
        ("SELECT 1 -- :a", "SELECT 1 -- :a", None),
    ],
)
def test_bind(sql: str, bound: str, used: dict | None) -> None:
    assert bind(sql, [Param(name="a", value=1)]) == (bound, used)


@pytest.mark.parametrize(
    "bad",
    [
        {"sql": None},
        {"sql": "  "},
        {"sql": "SELECT 1", "cannot": "no such data"},
        {"sql": "SELECT :missing"},
        {"sql": "SELECT 'unterminated"},
    ],
)
def test_inconsistent_proposals_are_rejected(bad: dict) -> None:
    with pytest.raises(ValidationError):
        propose(**bad)


def test_a_reply_cannot_both_ask_and_answer() -> None:
    unclear = {"question": "Which?", "options": ["a", "b"]}
    fields = {"params": [], "cannot_answer": None, "unclear": unclear}
    assert SQLProposal.model_validate({"sql": None, **fields}).unclear is not None
    with pytest.raises(ValidationError, match="exactly one"):
        SQLProposal.model_validate({"sql": "SELECT 1", **fields})


def test_duplicate_parameter_is_rejected() -> None:
    with pytest.raises(ValidationError, match="defined twice"):
        SQLProposal(
            sql="SELECT :a",
            params=[Param(name="a", value=1), Param(name="a", value=2)],
            cannot_answer=None,
        )


def test_value_types_survive() -> None:
    proposal = propose("SELECT :a, :b, :c", a="1", b=1, c=True)
    assert [p.value for p in proposal.params] == ["1", 1, True]
