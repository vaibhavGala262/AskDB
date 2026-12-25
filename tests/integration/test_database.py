"""The demo data has the properties the project's story depends on."""

from pathlib import Path

import psycopg
import pytest
import yaml

from askkdb.config import DbRole, Settings
from askkdb.db.seed import UnsafeResetError, reset_database

pytestmark = pytest.mark.integration

EVALS = Path(__file__).parents[2] / "evals"
QUESTIONS = [
    q for f in ("dev.yaml", "held_out.yaml") for q in yaml.safe_load((EVALS / f).read_text("utf-8"))
]
JUNE = "completed_at >= '2026-06-01T00:00Z' AND completed_at < '2026-07-01T00:00Z'"


def query(settings: Settings, statement: str, role: DbRole = DbRole.READER) -> list[tuple]:
    with psycopg.connect(settings.conninfo(role)) as conn:
        return conn.execute(statement).fetchall()


def test_reset_gives_identical_data(seeded: Settings) -> None:
    fingerprint = "SELECT md5(string_agg(o::text, '' ORDER BY order_id)) FROM shop.orders o"
    before = query(seeded, fingerprint)
    reset_database(seeded.conninfo(DbRole.OWNER))
    assert query(seeded, fingerprint) == before


def test_reset_refuses_an_unknown_database(settings: Settings) -> None:
    with pytest.raises(UnsafeResetError):
        reset_database(settings.conninfo(DbRole.CONTROL))


def test_order_totals_match_their_items(seeded: Settings) -> None:
    assert query(
        seeded,
        """SELECT count(*) FROM shop.orders o WHERE total_amount <>
           (SELECT sum(quantity * unit_price) FROM shop.order_items i
            WHERE i.order_id = o.order_id)""",
    ) == [(0,)]


def test_best_customer_depends_on_what_best_means(seeded: Settings) -> None:
    gross = f"""SELECT customer_id FROM shop.orders WHERE {JUNE}
                GROUP BY 1 ORDER BY sum(total_amount) DESC LIMIT 1"""
    count = f"""SELECT customer_id FROM shop.orders WHERE {JUNE}
                GROUP BY 1 ORDER BY count(*) DESC LIMIT 1"""
    net = f"""SELECT customer_id FROM shop.orders o LEFT JOIN
                (SELECT order_id, sum(amount) refunded FROM shop.refunds GROUP BY 1) r
                USING (order_id) WHERE {JUNE}
              GROUP BY 1 ORDER BY sum(total_amount - coalesce(refunded, 0)) DESC LIMIT 1"""
    subs = """SELECT customer_id FROM shop.subscriptions WHERE status = 'active'
              GROUP BY 1 ORDER BY count(*) DESC LIMIT 1"""
    winners = [query(seeded, q)[0][0] for q in (gross, count, net, subs)]
    assert winners == [1, 2, 3, 4]


@pytest.mark.parametrize("item", QUESTIONS, ids=lambda q: q["id"])
def test_gold_sql_runs_and_has_an_answer(seeded: Settings, item: dict[str, str]) -> None:
    rows = query(seeded, item["gold_sql"])
    assert rows
    assert rows[0][0] is not None


def test_question_ids_are_unique() -> None:
    ids = [q["id"] for q in QUESTIONS]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("role", [DbRole.READER, DbRole.WRITER])
def test_query_roles_cannot_connect_to_the_control_database(
    settings: Settings, role: DbRole
) -> None:
    conninfo = psycopg.conninfo.make_conninfo(settings.conninfo(role), dbname="askkdb_control_test")
    with pytest.raises(psycopg.OperationalError, match="permission denied"):
        psycopg.connect(conninfo)


def test_reader_cannot_write(seeded: Settings) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        query(seeded, "DELETE FROM shop.refunds RETURNING 1")
