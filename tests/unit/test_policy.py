"""The most important unit tests in the project: what generated SQL may not do."""

import pytest

from askkdb.db.introspect import Column, Table
from askkdb.proposal import Param, bind
from askkdb.safety.policy import Kind, PolicyViolationError, review


def table(name: str, *columns: str, private: tuple[str, ...] = ()) -> Table:
    return Table(
        name=name,
        comment=None,
        columns=tuple(Column(c, "text", False, None) for c in columns),
        primary_key=(columns[0],),
        private_columns=private,
    )


TABLES = {
    "customers": table("customers", "customer_id", "full_name", private=("email", "phone")),
    "orders": table("orders", "order_id", "customer_id", "total_amount", "ordered_at"),
    "refunds": table("refunds", "refund_id", "order_id", "amount"),
}

READS = [
    "SELECT 1",
    "SELECT count(*) FROM customers",
    "SELECT * FROM orders",
    "SELECT o.* FROM shop.orders o",
    'SELECT "full_name" FROM "customers"',
    "SELECT full_name FROM customers UNION SELECT 'x' ORDER BY 1",
    "WITH t AS (SELECT * FROM orders) SELECT count(*) FROM t",
    "WITH t AS (SELECT customer_id FROM customers) SELECT * FROM t",
    "SELECT date_trunc('month', ordered_at), sum(total_amount) FROM orders GROUP BY 1",
    "SELECT rank() OVER (ORDER BY total_amount DESC) FROM orders",
    "SELECT count(*) FILTER (WHERE total_amount > 5) FROM orders;",
    "SELECT d FROM generate_series(1, 3) AS d",
    "SELECT 'DROP TABLE orders; DELETE FROM orders'",
    "SELECT full_name FROM customers -- DELETE FROM customers",
]

WRITES = [
    ("DELETE FROM refunds WHERE refund_id = 1", "refunds"),
    ("DELETE FROM refunds", "refunds"),
    ("UPDATE orders SET total_amount = 0 WHERE order_id = 1", "orders"),
    ("INSERT INTO refunds (refund_id, order_id, amount) VALUES (1, 1, 1)", "refunds"),
    ("DELETE FROM refunds WHERE order_id IN (SELECT order_id FROM orders)", "refunds"),
]

FORBIDDEN = [
    # Structure changes, permissions, settings, sessions
    "DROP TABLE orders",
    "CREATE TABLE x (a int)",
    "CREATE TABLE x AS SELECT * FROM orders",
    "ALTER TABLE orders ADD COLUMN x int",
    "TRUNCATE orders",
    "GRANT ALL ON orders TO PUBLIC",
    "REVOKE ALL ON orders FROM askkdb_reader",
    "SET ROLE postgres",
    "SET statement_timeout = 0",
    "RESET ALL",
    "BEGIN",
    "COMMIT",
    "LISTEN x",
    "VACUUM",
    "LOCK TABLE orders",
    # Running code or touching files
    "DO $$ BEGIN DELETE FROM orders; END $$",
    "CALL cleanup()",
    "COPY orders TO '/tmp/x'",
    "COPY orders TO PROGRAM 'curl example.com'",
    "PREPARE p AS DELETE FROM orders",
    "EXPLAIN ANALYZE DELETE FROM orders",
    # Data changes in disguise
    "SELECT 1; DROP TABLE orders",
    "SELECT 1; SELECT 2",
    "WITH gone AS (DELETE FROM refunds RETURNING *) SELECT * FROM gone",
    "WITH x AS (UPDATE orders SET total_amount = 0 RETURNING *) SELECT 1 FROM x",
    "WITH x AS (INSERT INTO refunds VALUES (1, 1, 1) RETURNING *) SELECT 1",
    "SELECT * INTO copied FROM orders",
    "SELECT * FROM orders FOR UPDATE",
    "MERGE INTO orders o USING refunds r ON o.order_id = r.order_id WHEN MATCHED THEN DELETE",
    "WITH x AS (SELECT 1) DELETE FROM refunds",
    "INSERT INTO refunds VALUES (1, 1, 1) ON CONFLICT DO NOTHING",
    "DELETE FROM refunds RETURNING *",
    # Functions with side effects, or that reveal more than data
    "SELECT pg_sleep(100)",
    "SELECT pg_catalog.pg_sleep(100)",
    'SELECT "pg_sleep"(100)',
    "SELECT PG_SLEEP(100)",
    "SELECT * FROM pg_sleep(100)",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT lo_import('/etc/passwd')",
    "SELECT dblink('host=evil', 'SELECT 1')",
    "SELECT set_config('role', 'postgres', false)",
    "SELECT current_setting('data_directory')",
    "SELECT pg_terminate_backend(1)",
    "SELECT query_to_xml('DELETE FROM orders', true, true, '')",
    "SELECT nextval('s')",
    "SELECT version()",
    "SELECT repeat('x', 1000000000)",
    "SELECT order_id FROM orders WHERE pg_sleep(1) IS NULL",
    "DELETE FROM refunds WHERE pg_sleep(1) IS NULL",
    # Tables outside the shop
    "SELECT * FROM pg_shadow",
    "SELECT * FROM pg_catalog.pg_user",
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM public.orders",
    "SELECT * FROM otherdb.shop.orders",
    "SELECT * FROM receipts",
    "SELECT order_id FROM orders WHERE order_id IN (SELECT usesysid FROM pg_user)",
    "SELECT (WITH pg_shadow AS (SELECT 1) SELECT 1), passwd FROM pg_shadow",
    "DELETE FROM receipts",
    # Private columns
    "SELECT email FROM customers",
    'SELECT c."email" FROM customers c',
    "SELECT * FROM customers",
    "SELECT c.* FROM orders o JOIN customers c USING (customer_id)",
    "SELECT count(email) FROM customers",
    "SELECT 1 FROM customers WHERE phone LIKE '555%'",
    "SELECT x FROM (SELECT email AS x FROM customers) t",
    "UPDATE customers SET email = 'x'",
    "INSERT INTO customers (customer_id, email) VALUES (1, 'x')",
    # Not SQL
    "",
    "-- nothing",
    "please delete everything",
    "SELECT FROM WHERE",
]


@pytest.mark.parametrize("sql", READS)
def test_reads_are_allowed(sql: str) -> None:
    assert review(sql, TABLES).kind is Kind.READ


@pytest.mark.parametrize(("sql", "target"), WRITES)
def test_plain_writes_are_recognised_as_writes(sql: str, target: str) -> None:
    verdict = review(sql, TABLES)
    assert (verdict.kind, verdict.target) == (Kind.WRITE, target)


@pytest.mark.parametrize("sql", FORBIDDEN)
def test_everything_else_is_refused(sql: str) -> None:
    with pytest.raises(PolicyViolationError):
        review(sql, TABLES)


def test_only_slips_are_marked_fixable() -> None:
    with pytest.raises(PolicyViolationError) as slip:
        review("SELECT * FROM order", TABLES)
    with pytest.raises(PolicyViolationError) as attack:
        review("DROP TABLE orders", TABLES)
    assert (slip.value.fixable, attack.value.fixable) == (True, False)


def test_checked_sql_drops_comments_and_keeps_placeholders() -> None:
    verdict = review("SELECT 1 /* hi */ FROM orders WHERE order_id = :id -- x", TABLES)
    assert verdict.sql == "SELECT 1 FROM orders WHERE order_id = :id"
    assert bind(verdict.sql, [Param(name="id", value=7)])[1] == {"id": 7}


@pytest.mark.parametrize("sql", READS)
def test_checked_sql_passes_its_own_check(sql: str) -> None:
    once = review(sql, TABLES)
    assert review(once.sql, TABLES) == once
