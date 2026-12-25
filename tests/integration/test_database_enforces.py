"""If the policy engine had a hole, PostgreSQL must still say no.

These statements skip the application checks completely.
"""

import psycopg
import pytest

from askkdb.config import DbRole, Settings
from askkdb.db.connection import _POOL_SIZE, connect
from askkdb.db.executor import run_query
from askkdb.db.introspect import read_schema
from askkdb.evaluation import load_items, results_match
from askkdb.safety.policy import review

pytestmark = pytest.mark.integration

DENIED = (
    psycopg.errors.InsufficientPrivilege,
    psycopg.errors.ReadOnlySqlTransaction,
    psycopg.errors.UndefinedFunction,
)


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM refunds",
        "UPDATE orders SET total_amount = 0",
        "WITH gone AS (DELETE FROM refunds RETURNING *) SELECT * FROM gone",
        "DROP TABLE refunds",
        "TRUNCATE refunds",
        "CREATE TABLE x (a int)",
        "SELECT email FROM customers",
        "SELECT * FROM customers",
        "SELECT c FROM customers c",
        "SELECT row_to_json(c) FROM customers c",
        "SELECT rolpassword FROM pg_authid",
        "SELECT pg_read_file('/etc/passwd')",
        "COPY orders TO PROGRAM 'id'",
        "SET ROLE postgres",
        "SET temp_file_limit = -1",
        "ALTER ROLE askkdb_reader SUPERUSER",
    ],
)
@pytest.mark.parametrize("read_only", [True, False], ids=["read-only", "read-only turned off"])
def test_reader_is_powerless(seeded: Settings, sql: str, read_only: bool) -> None:
    with connect(seeded, DbRole.READER) as conn:
        conn.read_only = read_only
        with pytest.raises(DENIED):
            conn.execute(sql.encode())
        conn.rollback()


@pytest.mark.parametrize(
    "sql",
    ["DROP TABLE refunds", "TRUNCATE refunds", "SELECT email FROM customers", "SET ROLE postgres"],
)
def test_writer_can_change_rows_but_nothing_else(seeded: Settings, sql: str) -> None:
    with connect(seeded, DbRole.WRITER) as conn:
        with pytest.raises(DENIED):
            conn.execute(sql.encode())
        conn.rollback()


@pytest.mark.parametrize("split", ["dev", "held_out", "hard"])
def test_policy_accepts_real_questions_and_keeps_their_meaning(
    seeded: Settings, split: str
) -> None:
    with connect(seeded, DbRole.READER) as conn:
        tables = read_schema(conn)
        for item in filter(lambda i: i.gold_sql, load_items(split)):
            original = run_query(conn, item.gold_sql, None, seeded, max_rows=10_000)
            checked = run_query(
                conn, review(item.gold_sql, tables).sql, None, seeded, max_rows=10_000
            )
            assert results_match(original.rows, checked.rows), item.id


@pytest.mark.parametrize("role", [DbRole.READER, DbRole.WRITER])
def test_two_servers_and_a_worker_fit_the_login_limit(seeded: Settings, role: DbRole) -> None:
    """They did not: three processes with 2 writers each need 6, and the limit is 5."""
    with connect(seeded, DbRole.READER) as conn:
        row = conn.execute(
            "SELECT rolconnlimit FROM pg_roles WHERE rolname = %s", [role.value]
        ).fetchone()
    assert row and 3 * _POOL_SIZE[role] <= row[0]
