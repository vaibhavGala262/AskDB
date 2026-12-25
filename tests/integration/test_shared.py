"""What has to stay correct with more than one server."""

from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from fastapi.testclient import TestClient

from askkdb.agent.service import open_agent
from askkdb.agent.state import Status
from askkdb.api import create_app
from askkdb.config import DbRole, Settings
from askkdb.db.connection import connect
from askkdb.db.migrate import migrate
from askkdb.identity import Role, UserStore
from askkdb.limits import Limits, SharedWindow
from askkdb.llm.demo import QUESTIONS, DemoLLM
from tests.conftest import owner_sql

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _empty(seeded: Settings) -> None:
    with psycopg.connect(seeded.conninfo(DbRole.CONTROL)) as conn:
        conn.execute("TRUNCATE rate_events, users CASCADE")


def test_servers_share_one_limit(seeded: Settings) -> None:
    # A separate object each time stands for a separate server.
    def take(_: int) -> float:
        return SharedWindow(seeded, "llm:test", Limits(5)).take()[0]

    with ThreadPoolExecutor(8) as pool:
        waits = list(pool.map(take, range(20)))
    assert waits.count(0.0) == 5
    assert all(50 < wait <= 60 for wait in waits if wait)


def test_real_token_use_replaces_the_estimate(seeded: Settings) -> None:
    window = SharedWindow(seeded, "llm:test", Limits(100, tokens_per_minute=1000))
    _, ticket = window.take(900)
    assert window.take(200)[0] > 0
    window.settle(ticket, 100)
    assert window.take(200)[0] == 0


def test_one_user_cannot_use_up_everybodys_limit(seeded: Settings) -> None:
    settings = seeded.model_copy(update={"user_rpm": 2})
    store = UserStore(seeded)
    ana, ben = (
        {"Authorization": f"Bearer {store.add(name, Role.ANALYST)}"} for name in ("ana", "ben")
    )
    body = {"question": "How many customers do we have?"}
    with TestClient(create_app(settings, DemoLLM())) as client:
        codes = [client.post("/v1/questions", json=body, headers=ana) for _ in range(3)]
        assert [c.status_code for c in codes] == [200, 200, 429]
        assert 0 < int(codes[-1].headers["Retry-After"]) <= 60
        assert client.post("/v1/questions", json=body, headers=ben).status_code == 200
        metrics = client.get("/metrics").text
    assert 'askkdb_turns_total{outcome="answered"}' in metrics
    # Names as labels would leak them and create a series for each person.
    assert "ana" not in metrics.replace("analyst", "")


def test_servers_starting_together_migrate_once(seeded: Settings) -> None:
    with psycopg.connect(seeded.conninfo(DbRole.CONTROL)) as conn:
        conn.execute("DROP TABLE rate_events")
        conn.execute("DELETE FROM schema_migrations WHERE name LIKE '0002%'")
    with ThreadPoolExecutor(4) as pool:
        applied = list(pool.map(lambda _: migrate(seeded), range(4)))
    assert sorted(applied, key=len) == [[], [], [], ["0002_rate_events.sql"]]


def test_a_returned_connection_keeps_no_settings(seeded: Settings) -> None:
    show = "SHOW transaction_isolation"
    with connect(seeded, DbRole.WRITER) as conn:
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        first = conn.info.backend_pid
        assert conn.execute(show).fetchone() == ("repeatable read",)
    with connect(seeded, DbRole.WRITER) as conn:
        assert conn.info.backend_pid == first
        assert conn.execute(show).fetchone() == ("read committed",)


def test_an_error_does_not_leak_a_connection(seeded: Settings) -> None:
    for _ in range(10):  # more than the pool holds
        with pytest.raises(ZeroDivisionError), connect(seeded, DbRole.WRITER):
            raise ZeroDivisionError


def test_pooled_connections_survive_a_schema_change(shop: Settings) -> None:
    def ask() -> Status:
        with open_agent(shop, DemoLLM()) as agent:
            return agent.ask("How many customers do we have?", actor="t").status

    for _ in range(6):  # enough for the driver to start preparing statements
        assert ask() is Status.ANSWERED
    owner_sql(shop, "ALTER TABLE shop.customers ADD COLUMN vip boolean")
    assert ask() is Status.ANSWERED


@pytest.mark.parametrize("question", QUESTIONS)
def test_the_demo_model_works_end_to_end(seeded: Settings, question: str) -> None:
    with open_agent(seeded, DemoLLM()) as agent:
        after = None
        if question.startswith("And "):  # A follow-up means nothing by itself.
            assert agent.ask(question, actor="t").status is Status.CANNOT_ANSWER
            after = agent.ask("What was our revenue last month?", actor="t").run_id
        outcome = agent.ask(question, actor="t", after=after)
        if outcome.status is Status.AWAITING_ANSWER:
            outcome = agent.answer(outcome.run_id, "1")
        assert outcome.status in (Status.ANSWERED, Status.AWAITING_APPROVAL), outcome.message
        assert agent.ask("Something else?", actor="t").status is Status.CANNOT_ANSWER
