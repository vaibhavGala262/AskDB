import psycopg
import pytest

from askkdb.agent.service import open_agent
from askkdb.agent.state import Status
from askkdb.config import DbRole, Settings
from askkdb.llm.base import LLMUnavailableError
from askkdb.llm.fake import FakeLLM
from tests.conftest import ask, make_agent, proposal

pytestmark = pytest.mark.integration


def test_a_question_is_answered_without_approval(seeded: Settings) -> None:
    outcome = ask(seeded, proposal("SELECT count(*) AS n FROM products"))
    assert outcome.status is Status.ANSWERED
    assert outcome.result is not None
    assert (outcome.result.columns, outcome.result.rows) == (["n"], [(40,)])
    assert outcome.spent.llm_calls == 1


def test_the_model_can_say_it_does_not_know(seeded: Settings) -> None:
    outcome = ask(seeded, proposal(None, "There is no weather data."))
    assert (outcome.status, outcome.message) == (Status.CANNOT_ANSWER, "There is no weather data.")


def test_the_model_never_sees_private_columns(seeded: Settings) -> None:
    llm = FakeLLM([proposal("SELECT 1")])
    with open_agent(seeded, llm) as agent:
        agent.ask("anything", actor="t")
    assert "email" not in llm.requests[0].messages[0].content


def test_result_rows_are_not_kept_in_the_control_database(seeded: Settings) -> None:
    reply = proposal("SELECT concat('row-', 'marker') AS x")
    with open_agent(seeded, FakeLLM([reply])) as agent:
        outcome = agent.ask("anything", actor="t")
        assert outcome.result is not None
        assert outcome.result.rows == [("row-marker",)]
        saved = agent._graph.get_state(agent._config(outcome.run_id)).values
    assert "result" not in saved
    with psycopg.connect(seeded.conninfo(DbRole.CONTROL)) as conn:
        found = conn.execute(
            "SELECT count(*) FROM checkpoint_writes WHERE thread_id = %s"
            " AND position('row-marker'::bytea IN blob) > 0",
            [outcome.run_id],
        ).fetchone()
    assert found == (0,)


def test_run_budget_is_a_hard_stop(seeded: Settings) -> None:
    tight = seeded.model_copy(update={"max_llm_calls": 2})
    with pytest.raises(Exception, match="full allowance"):
        ask(tight, "junk", "junk", "junk", "junk")


def test_provider_failure_is_not_disguised_as_an_answer(seeded: Settings) -> None:
    with pytest.raises(LLMUnavailableError):
        make_agent(seeded, [LLMUnavailableError("down")]).ask("anything", actor="t")
