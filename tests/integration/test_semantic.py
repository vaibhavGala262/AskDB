import pytest

from askkdb.agent.state import Status
from askkdb.config import DbRole, Settings
from askkdb.db.connection import connect
from askkdb.db.executor import run_query
from askkdb.db.introspect import read_schema
from askkdb.safety.policy import PolicyViolationError, review
from askkdb.semantic.layer import (
    Definitions,
    SemanticLayer,
    SemanticLayerError,
    load_definitions,
)
from tests.conftest import ask, make_agent, owner_sql, proposal

pytestmark = pytest.mark.integration

JUNE = "completed_at >= '2026-06-01' AND completed_at < '2026-07-01'"


@pytest.fixture(scope="module")
def layer(seeded: Settings) -> SemanticLayer:
    with connect(seeded, DbRole.READER) as conn:
        return SemanticLayer.bind(load_definitions(), read_schema(conn), conn)


def test_revenue_survives_orders_with_several_refunds(seeded: Settings) -> None:
    """v5's story: the obvious join is valid SQL, runs fine, and is wrong."""
    naive = f"""SELECT sum(o.total_amount) - sum(coalesce(r.amount, 0)) FROM orders o
                LEFT JOIN refunds r ON r.order_id = o.order_id
                WHERE o.status = 'completed' AND {JUNE}"""
    # Worked out separately, one order at a time, without any join.
    truth = owner_sql(
        seeded,
        f"""SELECT sum(total_amount - coalesce((SELECT sum(amount) FROM shop.refunds r
              WHERE r.order_id = o.order_id), 0))
            FROM shop.orders o WHERE status = 'completed' AND {JUNE}""",
    )[0][0]
    with connect(seeded, DbRole.READER) as conn:
        wrong = run_query(conn, naive, None, seeded).rows[0][0]
    assert wrong - truth > 30_000  # one planted order is counted twice

    query = f"SELECT sum(net_amount) FROM completed_order_values WHERE {JUNE}"
    outcome = make_agent(seeded, [proposal(query)]).ask("What was our revenue?", actor="t")
    assert outcome.result is not None
    assert outcome.result.rows == [(truth,)]
    assert outcome.interpretation[0].startswith("Net revenue: Value of completed orders minus")


def test_ignoring_a_definition_is_pointed_out(seeded: Settings) -> None:
    agent = make_agent(seeded, [proposal("SELECT sum(total_amount) FROM orders")])
    outcome = agent.ask("What was our revenue?", actor="t")
    assert outcome.interpretation[0].startswith("Check this")


def test_dataset_combines_with_the_statements_own_with(layer: SemanticLayer) -> None:
    sql = """WITH best AS (SELECT customer_id, sum(net_amount) AS n FROM completed_order_values
             WHERE completed_at >= :a GROUP BY 1) SELECT * FROM best"""
    verdict = review(sql, layer.queryable)
    expanded = layer.expand(verdict.sql, verdict.tables)
    assert expanded.startswith("WITH completed_order_values AS (")
    assert ", best AS (" in expanded
    assert ":a" in expanded


@pytest.mark.parametrize("name", ["completed_order_values", "orders"])
def test_a_query_cannot_redefine_a_name(layer: SemanticLayer, name: str) -> None:
    with pytest.raises(PolicyViolationError, match="may not reuse"):
        review(f"WITH {name} AS (SELECT 1 AS net_amount) SELECT * FROM {name}", layer.queryable)


def test_a_dataset_cannot_be_changed(seeded: Settings) -> None:
    outcome = ask(seeded, proposal("DELETE FROM completed_order_values"))
    assert outcome.status is Status.REFUSED


@pytest.mark.parametrize(
    ("part", "key", "change"),
    [
        ("metrics", "net_revenue", {"expression": "SUM(renamed_column)"}),
        ("metrics", "net_revenue", {"time_column": "renamed_column"}),
        ("metrics", "net_revenue", {"source": "missing_table"}),
        ("metrics", "net_revenue", {"expression": "pg_sleep(1)"}),
        ("datasets", "completed_order_values", {"sql": "SELECT renamed_column FROM orders"}),
        ("datasets", "completed_order_values", {"sql": "SELECT email FROM customers"}),
        ("datasets", "completed_order_values", {"sql": "DELETE FROM orders"}),
    ],
)
def test_a_definition_that_does_not_fit_fails_at_startup(
    seeded: Settings, part: str, key: str, change: dict[str, str]
) -> None:
    raw = load_definitions().model_dump()
    raw[part][key] |= change
    with connect(seeded, DbRole.READER) as conn, pytest.raises(SemanticLayerError):
        SemanticLayer.bind(Definitions.model_validate(raw), read_schema(conn), conn)
