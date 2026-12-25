from collections.abc import Iterator

import psycopg
import pytest

from askkdb.agent.state import Status
from askkdb.config import DbRole, Settings
from askkdb.llm.base import LLMResponse, LLMUnavailableError, Usage
from askkdb.llm.fake import FakeLLM
from askkdb.llm.usage import DailyLimitedLLM, DailyLimitError, read_usage
from askkdb.tracing import without_values
from tests.conftest import make_agent, proposal
from tests.unit.test_resilient import REQUEST

pytestmark = pytest.mark.integration


@pytest.fixture
def no_usage(seeded: Settings) -> Iterator[Settings]:
    with psycopg.connect(seeded.conninfo(DbRole.CONTROL)) as conn:
        conn.execute("DELETE FROM llm_usage")
    yield seeded


def test_a_trace_explains_a_run_without_leaking_values(seeded: Settings) -> None:
    secret = "Zanzibar"
    broken = proposal(f"SELECT nope FROM customers WHERE country = '{secret}'")
    good = proposal(f"SELECT count(*) FROM customers WHERE country IN ('{secret}', :c)", c=secret)
    # Sent back for the unknown word, then for the unknown column, then answered.
    agent = make_agent(seeded, [broken, broken, good])
    outcome = agent.ask(f"How many in {secret}?", actor="t")
    assert outcome.status is Status.ANSWERED
    events = agent.traces.read(outcome.run_id)
    steps = [step for _, step, _ in events if step not in ("prompt", "llm_call")]
    attempt = ["propose", "check", "run_read"]
    assert steps == ["understand", *attempt[:2], *attempt, *attempt, "turn_ended"]
    assert secret not in str(events)
    assert "country" in str(events)
    calls = [data for _, step, data in events if step == "llm_call"]
    assert sum(c["tokens"] for c in calls) == outcome.spent.tokens


def test_a_failed_run_still_leaves_a_trace(seeded: Settings) -> None:
    agent = make_agent(seeded, [LLMUnavailableError("down")])
    with pytest.raises(LLMUnavailableError):
        agent.ask("anything", actor="t")
    with psycopg.connect(seeded.conninfo(DbRole.CONTROL)) as conn:
        row = conn.execute(
            "SELECT data->>'error' FROM trace_events WHERE step = 'turn_ended' ORDER BY id DESC"
        ).fetchone()
    assert row == ("LLMUnavailableError",)


def test_an_answer_does_not_depend_on_its_trace(seeded: Settings) -> None:
    agent = make_agent(seeded, [proposal("SELECT 1")])
    agent.traces._settings = seeded.model_copy(update={"db_port": 1, "connect_timeout_s": 1})
    assert agent.ask("anything", actor="t").status is Status.ANSWERED


def test_daily_limit_is_shared_between_processes(no_usage: Settings) -> None:
    settings = no_usage.model_copy(update={"max_daily_tokens": 100})
    reply = LLMResponse(text="x", provider="p", model="m", usage=Usage(input_tokens=60))
    # A new client each time stands for a new process.
    for _ in range(2):
        DailyLimitedLLM(FakeLLM([reply]), settings).complete(REQUEST)
    with pytest.raises(DailyLimitError, match="100 tokens"):
        DailyLimitedLLM(FakeLLM([]), settings).complete(REQUEST)
    [(_, model, calls, tokens_in, _)] = read_usage(settings)
    assert (model, calls, tokens_in) == ("p/m", 2, 120)


def test_values_are_removed_from_sql() -> None:
    cleaned = without_values("SELECT a FROM t WHERE b = 'x' AND c > 5 -- note about x")
    assert cleaned == "SELECT a FROM t WHERE b = %s AND c > %s"
