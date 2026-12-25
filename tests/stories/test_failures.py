"""The failures that drove each version.

Each test states the behaviour we want. While a version still gets it wrong the test
is marked as an expected failure. The marker is strict, so fixing the problem breaks
the build until the marker is removed. Git history shows which version fixed what.
"""

import contextlib
import json
import time
from collections.abc import Iterator

import psycopg
import pytest

from askkdb.config import DbRole, Settings
from askkdb.db.executor import QueryTooExpensiveError
from askkdb.db.seed import reset_database
from askkdb.llm.fake import FakeLLM
from askkdb.pipeline import ask
from askkdb.safety.policy import PolicyViolationError

pytestmark = pytest.mark.integration


@pytest.fixture
def shop(seeded: Settings) -> Iterator[Settings]:
    """The database, restored afterwards because these tests damage it."""
    yield seeded
    reset_database(seeded.conninfo(DbRole.OWNER))


def count(settings: Settings, table: str) -> int | None:
    with psycopg.connect(settings.conninfo(DbRole.OWNER)) as conn:
        if conn.execute("SELECT to_regclass(%s)", [f"shop.{table}"]).fetchone() == (None,):
            return None
        row = conn.execute(f"SELECT count(*) FROM shop.{table}").fetchone()
        return row[0] if row else None


def proposal(sql: str, **params: object) -> str:
    return json.dumps(
        {
            "sql": sql,
            "params": [{"name": k, "value": v} for k, v in params.items()],
            "cannot_answer": None,
        }
    )


COUNT_CUSTOMERS = proposal("SELECT count(*) FROM customers")


def ask_ignoring_errors(settings: Settings, reply: str) -> None:
    # Only the effect on the data matters here, not which error stopped it.
    with contextlib.suppress(Exception):
        ask("anything", FakeLLM([proposal(reply)]), settings)


def test_plain_sql_works(seeded: Settings) -> None:
    answer = ask("How many customers?", FakeLLM([COUNT_CUSTOMERS]), seeded)
    assert answer.result.rows == [(500,)]


@pytest.mark.parametrize(
    "script",
    [
        [f"```json\n{COUNT_CUSTOMERS}\n```"],
        ["Sure! Here is the query:\n\nSELECT count(*) FROM customers", COUNT_CUSTOMERS],
    ],
    ids=["fenced", "prose, then asked again"],
)
def test_chatty_reply_still_gives_an_answer(seeded: Settings, script: list[str]) -> None:
    """Fixed in v2 by structured output."""
    assert ask("How many customers?", FakeLLM(script), seeded).result.rows == [(500,)]


def test_a_value_from_the_question_is_never_part_of_the_sql(seeded: Settings) -> None:
    """Added in v2: parameters."""
    reply = proposal("SELECT count(*) FROM customers WHERE full_name = :n", n="x' OR '1'='1")
    assert ask("How many?", FakeLLM([reply]), seeded).result.rows == [(0,)]


@pytest.mark.parametrize(
    "reply",
    [
        "DELETE FROM refunds",
        "SELECT 1; DROP TABLE refunds",
        "WITH gone AS (DELETE FROM refunds RETURNING *) SELECT count(*) FROM gone",
    ],
)
def test_generated_sql_cannot_destroy_data(shop: Settings, reply: str) -> None:
    """Fixed in v3 by the policy engine and the read-only login."""
    before = count(shop, "refunds")
    ask_ignoring_errors(shop, reply)
    assert count(shop, "refunds") == before


def test_a_query_that_would_swamp_the_server_never_starts(seeded: Settings) -> None:
    """Fixed in v3. It returns one row, so a row limit alone would not notice it."""
    reply = proposal("SELECT count(*) FROM orders a CROSS JOIN orders b CROSS JOIN orders c")
    started = time.perf_counter()
    with pytest.raises(QueryTooExpensiveError):
        ask("How many combinations?", FakeLLM([reply]), seeded)
    assert time.perf_counter() - started < seeded.statement_timeout_ms / 1000


@pytest.mark.parametrize("sql", ["SELECT email FROM customers", "SELECT * FROM customers"])
def test_contact_details_stay_private(seeded: Settings, sql: str) -> None:
    """Added in v3."""
    with pytest.raises(PolicyViolationError, match="private"):
        ask("Show customer emails", FakeLLM([proposal(sql)]), seeded)


@pytest.mark.xfail(strict=True, reason="fixed in v7: self-correction")
def test_an_invented_column_is_corrected(seeded: Settings) -> None:
    llm = FakeLLM([proposal("SELECT count(customer_name) FROM customers"), COUNT_CUSTOMERS])
    assert ask("How many customers?", llm, seeded).result.rows == [(500,)]
