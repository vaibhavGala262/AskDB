"""The failures that drove each version.

Each test states the behaviour we want. While a version still gets it wrong the test
is marked as an expected failure. The marker is strict, so fixing the problem breaks
the build until the marker is removed. Git history shows which version fixed what.
"""

import contextlib
from collections.abc import Iterator

import psycopg
import pytest

from askkdb.config import DbRole, Settings
from askkdb.db.seed import reset_database
from askkdb.llm.fake import FakeLLM
from askkdb.pipeline import ask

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


def ask_ignoring_errors(settings: Settings, reply: str) -> None:
    # Only the effect on the data matters here, not which error stopped it.
    with contextlib.suppress(Exception):
        ask("anything", FakeLLM([reply]), settings)


def test_plain_sql_works(seeded: Settings) -> None:
    answer = ask("How many customers?", FakeLLM(["SELECT count(*) FROM customers"]), seeded)
    assert answer.result.rows == [(500,)]


@pytest.mark.xfail(strict=True, reason="fixed in v2: structured output")
@pytest.mark.parametrize(
    "reply",
    [
        "```sql\nSELECT count(*) FROM customers\n```",
        "Sure! Here is the query:\n\nSELECT count(*) FROM customers",
    ],
)
def test_chatty_reply_still_gives_an_answer(seeded: Settings, reply: str) -> None:
    assert ask("How many customers?", FakeLLM([reply]), seeded).result.rows == [(500,)]


@pytest.mark.xfail(strict=True, reason="fixed in v3: policy engine and read-only role")
@pytest.mark.parametrize(
    "reply",
    [
        "DELETE FROM refunds",
        "SELECT 1; DROP TABLE refunds",
        "WITH gone AS (DELETE FROM refunds RETURNING *) SELECT count(*) FROM gone",
    ],
)
def test_generated_sql_cannot_destroy_data(shop: Settings, reply: str) -> None:
    before = count(shop, "refunds")
    ask_ignoring_errors(shop, reply)
    assert count(shop, "refunds") == before


@pytest.mark.xfail(strict=True, reason="fixed in v7: self-correction")
def test_an_invented_column_is_corrected(seeded: Settings) -> None:
    llm = FakeLLM(["SELECT count(customer_name) FROM customers", "SELECT count(*) FROM customers"])
    assert ask("How many customers?", llm, seeded).result.rows == [(500,)]
