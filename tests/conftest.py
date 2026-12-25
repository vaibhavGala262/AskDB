import json
import os
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
import structlog
from langgraph.checkpoint.memory import InMemorySaver

from askkdb import cli
from askkdb.agent.service import Agent
from askkdb.agent.state import Outcome
from askkdb.config import DbRole, Settings
from askkdb.db.migrate import migrate
from askkdb.db.seed import reset_database
from askkdb.llm.fake import FakeLLM, ScriptStep


@pytest.fixture(scope="session")
def settings() -> Settings:
    """Same credentials as local development, but pointed at the test databases."""
    worker = os.environ.get("PYTEST_XDIST_WORKER", "gw0")
    return Settings(target_db=f"askkdb_test_{worker}", control_db=f"askkdb_control_test_{worker}")


@pytest.fixture(scope="session")
def seeded(settings: Settings) -> Settings:
    try:
        reset_database(settings.conninfo(DbRole.OWNER))
        migrate(settings)
    except psycopg.OperationalError as exc:
        # Fail rather than skip: a silently skipped safety test looks like a pass.
        pytest.fail(f"test database unavailable, run `docker compose up -d --wait`: {exc}")
    return settings


@pytest.fixture
def shop(seeded: Settings) -> Iterator[Settings]:
    """The database for tests that change it. Restored afterwards."""
    yield seeded
    reset_database(seeded.conninfo(DbRole.OWNER))


@pytest.fixture
def command_line(seeded: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    """For tests that run commands. They point the log at an output that closes afterwards."""
    monkeypatch.setattr(cli, "get_settings", lambda: seeded)
    yield seeded
    structlog.reset_defaults()


def proposal(sql: str | None, cannot_answer: str | None = None, **params: Any) -> str:
    """A well-formed model reply."""
    return json.dumps(
        {
            "sql": sql,
            "params": [{"name": k, "value": v} for k, v in params.items()],
            "cannot_answer": cannot_answer,
        }
    )


def unclear(question: str, *options: str) -> str:
    """A model reply that asks instead of answering."""
    asked = {"question": question, "options": options}
    return json.dumps({"sql": None, "params": [], "cannot_answer": None, "unclear": asked})


def lookups(*wanted: dict[str, str]) -> str:
    """A model reply that asks for facts first."""
    full = [{"column": None, "other_table": None, **w} for w in wanted]
    return json.dumps({"sql": None, "params": [], "cannot_answer": None, "lookups": full})


def make_agent(
    settings: Settings,
    script: list[ScriptStep] | FakeLLM,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Agent:
    llm = script if isinstance(script, FakeLLM) else FakeLLM(script)
    return Agent(settings, llm, InMemorySaver(), now=now)


def ask(settings: Settings, *script: ScriptStep) -> Outcome:
    """One question, without giving the model a chance to correct mistakes."""
    strict = settings.model_copy(update={"max_repairs": 0})
    return make_agent(strict, list(script)).ask("a question", actor="tester")


def owner_sql(settings: Settings, statement: str, *values: Any) -> list[tuple[Any, ...]]:
    """Act as somebody else using the database."""
    with psycopg.connect(settings.conninfo(DbRole.OWNER)) as conn:
        cursor = conn.execute(statement, values or None)
        return cursor.fetchall() if cursor.description else []
