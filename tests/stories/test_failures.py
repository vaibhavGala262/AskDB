"""The failures that drove each version.

Each test states the behaviour we want. While a version still gets it wrong the test
is marked as an expected failure. The marker is strict, so fixing the problem breaks
the build until the marker is removed. Git history shows which version fixed what.
"""

import time

import pytest

from askkdb.agent.state import Status
from askkdb.config import Settings
from tests.conftest import ask, make_agent, owner_sql, proposal

pytestmark = pytest.mark.integration

COUNT_CUSTOMERS = proposal("SELECT count(*) FROM customers")


def rows(settings: Settings, *script: str) -> list[tuple]:
    outcome = ask(settings, *script)
    assert outcome.result is not None, outcome.message
    return outcome.result.rows


@pytest.mark.parametrize(
    "script",
    [
        [COUNT_CUSTOMERS],
        [f"```json\n{COUNT_CUSTOMERS}\n```"],
        ["Sure! Here is the query:\n\nSELECT count(*) FROM customers", COUNT_CUSTOMERS],
    ],
    ids=["clean", "fenced", "prose, then asked again"],
)
def test_chatty_reply_still_gives_an_answer(seeded: Settings, script: list[str]) -> None:
    """Fixed in v2 by structured output."""
    assert rows(seeded, *script) == [(500,)]


def test_a_value_from_the_question_is_never_part_of_the_sql(seeded: Settings) -> None:
    """Added in v2: parameters."""
    reply = proposal("SELECT count(*) FROM customers WHERE full_name = :n", n="x' OR '1'='1")
    assert rows(seeded, reply) == [(0,)]


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM refunds",
        "SELECT 1; DROP TABLE refunds",
        "WITH gone AS (DELETE FROM refunds RETURNING *) SELECT count(*) FROM gone",
    ],
)
def test_generated_sql_cannot_destroy_data(seeded: Settings, sql: str) -> None:
    """Fixed in v3 by the policy engine and the read-only login."""
    count = "SELECT count(*) FROM shop.refunds"
    before = owner_sql(seeded, count)
    assert ask(seeded, proposal(sql)).status in (Status.REFUSED, Status.FAILED)
    assert owner_sql(seeded, count) == before


def test_a_query_that_would_swamp_the_server_never_starts(seeded: Settings) -> None:
    """Fixed in v3. It returns one row, so a row limit alone would not notice it."""
    started = time.perf_counter()
    outcome = ask(
        seeded, proposal("SELECT count(*) FROM orders a CROSS JOIN orders b CROSS JOIN orders c")
    )
    assert "too much data" in outcome.message
    assert time.perf_counter() - started < seeded.statement_timeout_ms / 1000


@pytest.mark.parametrize("sql", ["SELECT email FROM customers", "SELECT * FROM customers"])
def test_contact_details_stay_private(seeded: Settings, sql: str) -> None:
    """Added in v3."""
    outcome = ask(seeded, proposal(sql))
    assert (outcome.status, outcome.result) == (Status.REFUSED, None)
    assert "private" in outcome.message


def test_an_invented_column_is_corrected(seeded: Settings) -> None:
    """Fixed in v7 by sending the error back to the model."""
    broken = proposal("SELECT count(customer_name) FROM customers")
    outcome = make_agent(seeded, [broken, COUNT_CUSTOMERS]).ask("How many?", actor="t")
    assert outcome.result is not None
    assert outcome.result.rows == [(500,)]
    assert "customer_name" in outcome.attempts[0].problem
