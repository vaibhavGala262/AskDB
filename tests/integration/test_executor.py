import pytest

from askkdb.config import DbRole, Settings
from askkdb.db.connection import connect
from askkdb.db.executor import QueryError, QueryResult, execute
from askkdb.db.introspect import read_schema

pytestmark = pytest.mark.integration


def run(settings: Settings, sql: str, max_rows: int = 10) -> QueryResult:
    with connect(settings, DbRole.READER) as conn:
        return execute(conn, sql, max_rows=max_rows)


def test_rows_are_capped_and_flagged(seeded: Settings) -> None:
    capped = run(seeded, "SELECT order_id FROM orders", max_rows=5)
    assert (len(capped.rows), capped.truncated) == (5, True)
    exact = run(seeded, "SELECT 1", max_rows=1)
    assert (len(exact.rows), exact.truncated) == (1, False)


def test_slow_query_is_cancelled(seeded: Settings) -> None:
    hurried = seeded.model_copy(update={"statement_timeout_ms": 100})
    with pytest.raises(QueryError, match="too long"):
        run(hurried, "SELECT pg_sleep(5)")


def test_database_errors_are_readable(seeded: Settings) -> None:
    with pytest.raises(QueryError, match='column "nope" does not exist'):
        run(seeded, "SELECT nope FROM orders")


def test_schema_has_what_a_join_needs(seeded: Settings) -> None:
    with connect(seeded, DbRole.READER) as conn:
        tables = read_schema(conn)
    assert set(tables) == {
        "customers", "products", "subscriptions", "orders", "order_items", "refunds"
    }  # fmt: skip
    assert {fk.ref_table for fk in tables["order_items"].foreign_keys} == {"orders", "products"}
    assert tables["orders"].primary_key == ("order_id",)
    assert "customer_id integer -> customers.customer_id" in tables["orders"].render()
