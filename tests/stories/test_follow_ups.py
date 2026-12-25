""" "And the month before?" means nothing by itself."""

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from askkdb import cli
from askkdb.agent.service import UnknownRunError, open_agent
from askkdb.agent.state import Status
from askkdb.config import Settings
from askkdb.evaluation import Grade, evaluate
from askkdb.followup import FollowUpError
from askkdb.llm.demo import DemoLLM
from askkdb.llm.fake import FakeLLM
from askkdb.reports import ReportStore
from tests.conftest import lookups, make_agent, proposal, unclear
from tests.integration.test_api import Headers, people, serve  # noqa: F401

pytestmark = pytest.mark.integration

REVENUE = (
    "SELECT sum(net_amount) AS total FROM completed_order_values"
    " WHERE completed_at >= CAST(:a AS timestamptz) AND completed_at < CAST(:b AS timestamptz)"
)
JUNE = proposal(REVENUE, a="2026-06-01", b="2026-07-01")
MAY = proposal(REVENUE, a="2026-05-01", b="2026-06-01")
APRIL = proposal(REVENUE, a="2026-04-01", b="2026-05-01")
COUNT = proposal("SELECT count(*) FROM customers")


def test_a_follow_up_knows_what_came_before(seeded: Settings) -> None:
    llm = FakeLLM([JUNE, MAY, APRIL])
    agent = make_agent(seeded, llm)
    first = agent.ask("What was our revenue last month?", actor="ana")
    second = agent.ask("And the month before?", actor="ana", after=first.run_id)
    third = agent.ask("and the previous month?", actor="ana", after=second.run_id)
    assert first.result and second.result and third.result
    assert len({str(o.result.rows) for o in (first, second, third) if o.result}) == 3

    task = llm.requests[2].messages[1].content
    assert task.startswith("and the previous month?")
    assert "What was our revenue last month?" in task and "And the month before?" in task
    assert '"a": "2026-05-01"' in task  # the last query's values
    assert '"the previous month" is from 2026-04-01' in task
    # The user sees the dates and the measure that were kept.
    assert any("2026-04-01 to 2026-04-30" in note for note in third.interpretation)
    assert any(note.startswith("Net revenue:") for note in third.interpretation)


def test_the_wrong_month_is_pointed_out(seeded: Settings) -> None:
    agent = make_agent(seeded, [JUNE, JUNE])
    first = agent.ask("What was our revenue last month?", actor="ana")
    second = agent.ask("And the month before?", actor="ana", after=first.run_id)
    assert any(n.startswith("Check this") and "2026-05-01" in n for n in second.interpretation)


def test_what_is_dropped_is_not_a_mistake(seeded: Settings) -> None:
    agent = make_agent(seeded, [JUNE, COUNT])
    first = agent.ask("What was our revenue last month?", actor="ana")
    second = agent.ask("How many customers are there?", actor="ana", after=first.run_id)
    assert second.interpretation == []


def test_ordinary_questions_are_sent_as_before(seeded: Settings) -> None:
    """Or every recorded reply would have to be made again."""
    llm = FakeLLM([COUNT])
    make_agent(seeded, llm).ask("How many customers?", actor="ana")
    assert llm.requests[0].messages[1].content == "How many customers?"


def test_an_answered_question_is_not_asked_again(seeded: Settings) -> None:
    agent = make_agent(seeded, [JUNE, MAY])
    first = agent.ask("Who were our best 2 customers last month?", actor="ana")
    assert first.status is Status.AWAITING_ANSWER
    first = agent.answer(first.run_id, "1")
    second = agent.ask(
        "And our best 2 customers the month before?", actor="ana", after=first.run_id
    )
    assert second.status is Status.ANSWERED
    assert second.earlier and "Net revenue" in second.earlier.questions[0]


def test_only_your_own_answered_questions(seeded: Settings) -> None:
    script = [
        COUNT,
        unclear("Which?", "a", "b"),
        proposal("DELETE FROM refunds WHERE refund_id = 5"),
    ]
    agent = make_agent(seeded, script)
    answered = agent.ask("How many customers?", actor="ana").run_id
    for run_id, actor in ((answered, "ben"), ("nothing", "ana")):
        with pytest.raises(UnknownRunError, match="no such run"):
            agent.ask("and now?", actor=actor, after=run_id)
    for question in ("something", "delete refund 5"):
        waiting = agent.ask(question, actor="ana").run_id
        with pytest.raises(FollowUpError):
            agent.ask("and now?", actor="ana", after=waiting)


def test_a_change_after_a_question_still_needs_approval(seeded: Settings) -> None:
    agent = make_agent(seeded, [COUNT, proposal("DELETE FROM refunds WHERE refund_id = 5")])
    first = agent.ask("How many refunds?", actor="ana").run_id
    second = agent.ask("Delete number 5", actor="ana", after=first)
    assert second.status is Status.AWAITING_APPROVAL


def test_long_conversations_stay_short(seeded: Settings) -> None:
    agent = make_agent(seeded, [COUNT] * 8)
    run = agent.ask("question 0", actor="ana")
    for n in range(1, 8):
        run = agent.ask(f"question {n}", actor="ana", after=run.run_id)
    assert run.earlier and run.earlier.questions == [f"question {n}" for n in range(2, 7)]


def test_a_follow_up_survives_a_restart_and_keeps_no_data(seeded: Settings) -> None:
    script = [
        lookups({"kind": "sample_values", "table": "customers", "column": "country"}),
        proposal("SELECT full_name FROM customers ORDER BY customer_id LIMIT 1"),
    ]
    with open_agent(seeded, FakeLLM(script)) as agent:
        first = agent.ask("Who is first?", actor="ana")
    assert first.result
    llm = FakeLLM([COUNT])
    with open_agent(seeded, llm) as agent:
        agent.ask("and how many?", actor="ana", after=first.run_id)
    task = llm.requests[0].messages[1].content
    assert "Who is first?" in task
    assert first.result.rows[0][0] not in task and "Germany" not in task


def test_a_reported_follow_up_keeps_its_questions(seeded: Settings) -> None:
    agent = make_agent(seeded, [JUNE, JUNE])
    first = agent.ask("What was our revenue last month?", actor="ana")
    second = agent.ask("And the month before?", actor="ana", after=first.run_id)
    store = ReportStore(seeded)
    report = store.add(second, by="ana", reason="this is June again")
    gold = REVENUE.replace(":a", "'2026-05-01'").replace(":b", "'2026-06-01'")
    item = store.confirm(
        report.report_id, by="boss", correct_sql=gold, note="", now=report.created_at
    ).as_test()
    assert item.earlier == ["What was our revenue last month?"]
    grades = [evaluate([item], make_agent(seeded, [JUNE, r]), seeded)[0].grade for r in (JUNE, MAY)]
    assert grades == [Grade.WRONG, Grade.RIGHT]


def test_over_http(
    serve: Callable[..., TestClient],  # noqa: F811
    people: dict[str, Headers],  # noqa: F811
) -> None:
    client = serve(JUNE, MAY)

    def ask(who: str, question: str, after: str | None = None) -> Any:
        body = {"question": question, "after": after}
        return client.post("/v1/questions", json=body, headers=people[who])

    first = ask("ana", "What was our revenue last month?").json()["run_id"]
    assert ask("ben", "And the month before?", first).status_code == 404
    second = ask("ana", "And the month before?", first).json()
    assert second["status"] == "answered"
    # Saved like this, it would report May for ever.
    body = {"run_id": second["run_id"], "name": "n", "schedule": {"every": "month"}}
    reply = client.post("/v1/workflows", json=body, headers=people["ana"])
    assert reply.status_code == 422 and "complete question" in reply.json()["detail"]


def test_chatting_with_the_demo_model(
    command_line: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_models", lambda _: (DemoLLM(), None))
    typed = (
        "What was our revenue last month?\nAnd the month before?\nnew\nAnd the month before?\n\n"
    )
    result = CliRunner().invoke(cli.app, ["chat"], input=typed)
    assert result.exit_code == 0, result.output
    assert "2026-05-01 to 2026-05-31" in result.output
    # After "new" there is nothing to go back from.
    assert "The demo model only knows" in " ".join(result.output.split())
