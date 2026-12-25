import pytest

from askkdb.agent.state import Status
from askkdb.config import DbRole, Settings
from askkdb.db.connection import connect
from askkdb.db.introspect import read_schema
from askkdb.filters import find_unmatched
from askkdb.llm.fake import FakeLLM
from askkdb.proposal import Param
from tests.conftest import make_agent, proposal

pytestmark = pytest.mark.integration

BY_COUNTRY = "SELECT count(*) FROM customers WHERE country = :c"


@pytest.mark.parametrize(
    ("where", "value", "missing"),
    [
        ("c.country = :v", "UK", True),
        ("c.country = :v", "United Kingdom", False),
        ("c.country = :v", "united kingdom", True),
        ("lower(c.country) = lower(:v)", "united KINGDOM", False),
        ("c.country <> :v", "USA", True),
        ("c.country IN ('Japan', :v)", "UK", True),
        ("c.country = ANY(ARRAY['Japan', :v])", "UK", True),
        ("c.country NOT IN ('Japan', :v)", "Germany", False),
        ("c.country ILIKE :v", "%kingdom", False),
        ("c.country LIKE :v", "%kingdom", True),
        ("country = :v", "UK", True),
        ("c.country = CAST(:v AS text)", "UK", True),
        ("c.full_name = :v", "Nobody At All", False),  # too many values to list
        ("c.country = c.full_name OR c.country = :v", "Japan", False),
        ("c.country = concat('U', :v)", "K", False),  # computed, so not judged
        ("EXISTS (SELECT 1 FROM orders o WHERE o.status = :v)", "shipped", True),
        ("c.customer_id = 1 OR :v = 'x'", "x", False),
    ],
)
def test_words_missing_from_the_data_are_found(
    seeded: Settings, where: str, value: str, missing: bool
) -> None:
    with connect(seeded, DbRole.READER) as conn:
        tables = read_schema(conn)
    sql = f"SELECT count(*) FROM customers AS c WHERE {where}"
    assert bool(find_unmatched(sql, [Param(name="v", value=value)], seeded, tables)) is missing


def test_the_model_gets_the_stored_values_and_corrects_itself(seeded: Settings) -> None:
    llm = FakeLLM([proposal(BY_COUNTRY, c="UK"), proposal(BY_COUNTRY, c="United Kingdom")])
    outcome = make_agent(seeded, llm).ask("UK customers count?", actor="t")
    assert outcome.result and outcome.result.rows == [(64,)]
    assert "United Kingdom" in llm.requests[1].messages[1].content
    assert not [note for note in outcome.interpretation if "Check this" in note]
    # Problems are saved with the run, so they may not hold values from the database.
    assert "United Kingdom" not in outcome.attempts[0].problem


def test_something_that_is_really_not_there_is_answered_with_a_note(seeded: Settings) -> None:
    same = proposal(BY_COUNTRY, c="France")
    outcome = make_agent(seeded, [same, same]).ask("Customers in France?", actor="t")
    assert outcome.status is Status.ANSWERED
    assert outcome.result and outcome.result.rows == [(0,)]
    assert "Check this: no customers.country is 'France'." in outcome.interpretation


def test_the_check_never_turns_an_answer_into_a_failure(seeded: Settings) -> None:
    strict = seeded.model_copy(update={"max_repairs": 0})
    outcome = make_agent(strict, [proposal(BY_COUNTRY, c="UK")]).ask("UK?", actor="t")
    assert outcome.status is Status.ANSWERED
    assert "Check this" in outcome.interpretation[0]


def test_a_change_is_checked_by_its_filter_and_not_by_its_new_value(seeded: Settings) -> None:
    sql = "UPDATE products SET category = 'Garden' WHERE category = :c AND product_id = 5"
    llm = FakeLLM([proposal(sql, c="books"), proposal(sql, c="Beauty")])
    outcome = make_agent(seeded, llm).ask("Move product 5 to Garden", actor="t")
    assert "'books'" in outcome.attempts[0].problem
    assert "Garden" not in outcome.attempts[0].problem
