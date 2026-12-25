"""v6: ask when a guess could be wrong, and only then."""

import pytest

from askkdb.agent.service import Agent, UnknownRunError, open_agent
from askkdb.agent.state import Outcome, Status
from askkdb.config import Settings
from askkdb.evaluation import EvalItem, Grade, evaluate
from askkdb.llm.fake import FakeLLM
from askkdb.safety.question import InvalidQuestionError
from tests.conftest import make_agent, proposal, unclear

pytestmark = pytest.mark.integration

BEST = "Who were our best 2 customers last month?"
JUNE = {"start": "2026-06-01T00:00:00+00:00", "until": "2026-07-01T00:00:00+00:00"}


def best_by(measure: str) -> str:
    return proposal(
        f"""SELECT customer_id FROM completed_order_values
        WHERE completed_at >= CAST(:start AS timestamptz)
          AND completed_at < CAST(:until AS timestamptz)
        GROUP BY customer_id ORDER BY {measure} DESC LIMIT 2""",
        **JUNE,
    )


COUNT = proposal("SELECT count(*) FROM customers")


def waiting(outcome: Outcome) -> list[str]:
    assert outcome.status is Status.AWAITING_ANSWER
    assert outcome.clarification is not None
    assert (outcome.sql, outcome.result) == ("", None)
    return outcome.clarification.options


def test_different_answers_give_different_customers(seeded: Settings) -> None:
    """Why asking matters: each reading of "best" has other winners in this data."""
    winners = {}
    for number, measure in [
        ("1", "SUM(net_amount)"),
        ("2", "SUM(gross_amount)"),
        ("3", "COUNT(*)"),
    ]:
        agent = make_agent(seeded, [best_by(measure)])
        outcome = agent.answer(agent.ask(BEST, actor="t").run_id, number)
        assert outcome.result is not None, outcome.message
        winners[number] = frozenset(outcome.result.rows)
    assert len(set(winners.values())) == 3


def test_a_known_vague_word_costs_no_tokens(seeded: Settings) -> None:
    llm = FakeLLM([best_by("SUM(net_amount)")])
    with open_agent(seeded, llm) as agent:
        first = agent.ask(BEST, actor="t")
        assert len(waiting(first)) == 4
        assert llm.requests == []
        done = agent.answer(first.run_id, "1")
    assert done.status is Status.ANSWERED
    assert [(a.question, a.answer) for a in done.answered] == [
        ("What should decide which customers come first?", "Net revenue, after refunds")
    ]
    assert done.interpretation[0].startswith("Net revenue: ")
    assert done.interpretation[1] == "Last month: 2026-06-01 to 2026-06-30 (UTC)"
    task = llm.requests[0].messages[1].content
    assert "User answered: Net revenue, after refunds" in task
    assert f"from {JUNE['start']} up to but not including {JUNE['until']}" in task


def test_the_model_can_ask_about_anything_else(seeded: Settings) -> None:
    agent = make_agent(seeded, [unclear("Lost in what sense?", "Cancelled", "Inactive"), COUNT])
    first = agent.ask("How many customers did we lose?", actor="t")
    assert waiting(first) == ["Cancelled", "Inactive"]
    assert agent.answer(first.run_id, "both of those").status is Status.ANSWERED


def test_an_answer_can_arrive_after_a_restart(seeded: Settings) -> None:
    with open_agent(seeded, FakeLLM([])) as before:
        run_id = before.ask(BEST, actor="t").run_id
    with open_agent(seeded, FakeLLM([best_by("COUNT(*)")])) as after:
        assert after.answer(run_id, "3").status is Status.ANSWERED


def test_a_model_that_keeps_asking_is_stopped(seeded: Settings) -> None:
    llm = FakeLLM([unclear(f"Question {n}?", "a", "b") for n in range(3)])
    with open_agent(seeded, llm) as agent:
        outcome = agent.ask("How are we doing?", actor="t")
        for _ in range(seeded.max_clarifications):
            waiting(outcome)
            outcome = agent.answer(outcome.run_id, "whatever")
    assert outcome.status is Status.CANNOT_ANSWER
    assert "Do not ask anything more" in llm.requests[-1].messages[1].content


def test_the_same_question_is_not_asked_twice(seeded: Settings) -> None:
    agent = make_agent(seeded, [COUNT])
    first = agent.ask(BEST, actor="t")
    assert agent.answer(first.run_id, "you decide").status is Status.ANSWERED


def test_an_answer_only_fits_a_run_that_asked(seeded: Settings) -> None:
    delete = proposal("DELETE FROM refunds WHERE refund_id = 1")
    agent: Agent = make_agent(seeded, [COUNT, delete])
    answered = agent.ask("How many customers?", actor="t")
    needs_approval = agent.ask("Remove refund 1", actor="t")
    assert needs_approval.status is Status.AWAITING_APPROVAL
    needs_answer = agent.ask(BEST, actor="t")
    for run_id in (answered.run_id, needs_approval.run_id, "nonsense"):
        with pytest.raises(UnknownRunError):
            agent.answer(run_id, "yes")
    # A plain "yes" typed as an answer must never count as an approval, or the reverse.
    with pytest.raises(UnknownRunError):
        agent.decide(needs_answer.run_id, approved=True, actor="t")
    with pytest.raises(InvalidQuestionError):
        agent.answer(needs_answer.run_id, "  ")
    waiting(needs_answer)


def test_wrong_dates_are_pointed_out(seeded: Settings) -> None:
    """The usual slip: ending a month at the start of its last day."""
    slip = proposal(
        "SELECT count(*) FROM orders WHERE completed_at BETWEEN '2026-06-01' AND '2026-06-30'"
    )
    outcome = make_agent(seeded, [slip]).ask("Orders completed last month?", actor="t")
    assert outcome.interpretation[-1].startswith("Check this: last month means 2026-06-01")


def test_evaluation_counts_both_kinds_of_mistake(seeded: Settings) -> None:
    gold = "SELECT count(*) FROM shop.customers"

    def item(name: str, answer: str | None) -> EvalItem:
        return EvalItem(id=name, category="x", question=name, gold_sql=gold, answer=answer)

    ask_first = unclear("Which?", "a", "b")
    agent = make_agent(seeded, [COUNT, ask_first, COUNT, ask_first, COUNT])
    results = evaluate(
        [item("clear", None), item("needless", None), item("guessed", "a"), item("asked", "a")],
        agent,
        seeded,
    )
    assert [(r.id, r.grade, r.asked) for r in results] == [
        ("clear", Grade.RIGHT, False),
        ("needless", Grade.WRONG, True),
        ("guessed", Grade.WRONG, False),
        ("asked", Grade.RIGHT, True),
    ]
