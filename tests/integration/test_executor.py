import pytest

from askkdb.config import DbRole, Settings
from askkdb.db.connection import connect
from askkdb.db.executor import (
    QueryError,
    QueryResult,
    QueryTooExpensiveError,
    check_cost,
    run_query,
)
from askkdb.db.introspect import read_schema

pytestmark = pytest.mark.integration


def run(settings: Settings, sql: str, **limits: int) -> QueryResult:
    settings = settings.model_copy(update=limits)
    with connect(settings, DbRole.READER) as conn:
        return run_query(conn, sql, None, settings)


def test_rows_are_capped_and_flagged(seeded: Settings) -> None:
    capped = run(seeded, "SELECT order_id FROM orders", max_rows=5)
    assert (len(capped.rows), capped.truncated) == (5, True)
    exact = run(seeded, "SELECT 1", max_rows=1)
    assert (len(exact.rows), exact.truncated) == (1, False)


def test_empty_result_keeps_its_columns(seeded: Settings) -> None:
    result = run(seeded, "SELECT order_id FROM orders WHERE false")
    assert (result.columns, result.rows) == (["order_id"], [])


def test_result_size_is_capped(seeded: Settings) -> None:
    result = run(seeded, "SELECT repeat('x', 1000) FROM orders", max_result_bytes=10_000)
    assert (len(result.rows), result.truncated) == (10, True)


def test_slow_query_is_cancelled(seeded: Settings) -> None:
    with pytest.raises(QueryError, match="too long"):
        run(seeded, "SELECT pg_sleep(5)", statement_timeout_ms=100)


def test_expensive_query_is_stopped_before_it_runs(seeded: Settings) -> None:
    with connect(seeded, DbRole.READER) as conn:
        with pytest.raises(QueryTooExpensiveError):
            check_cost(conn, "SELECT count(*) FROM orders a, orders b, orders c", None, 100_000)
        cheap = "SELECT count(*) FROM orders WHERE ordered_at > CAST(%(d)s AS timestamptz)"
        assert check_cost(conn, cheap, {"d": "2026-01-01"}, 100_000) < 1_000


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


def test_private_columns_are_known_but_never_shown(seeded: Settings) -> None:
    with connect(seeded, DbRole.READER) as conn:
        customers = read_schema(conn)["customers"]
    assert customers.private_columns == ("email", "phone")
    assert "email" not in customers.render()
