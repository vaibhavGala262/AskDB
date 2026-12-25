import json
import re

import pytest

from askkdb.config import DbRole, Settings
from askkdb.db.connection import DatabaseUnavailableError, connect
from askkdb.db.executor import run_query
from askkdb.evaluation import EvalItem, Grade, evaluate, load_items
from askkdb.llm.base import LLMRequest, LLMResponse, LLMUnavailableError
from askkdb.llm.fake import FakeLLM
from tests.conftest import make_agent, proposal, unclear

pytestmark = pytest.mark.integration

ITEMS = {split: load_items(split) for split in ("dev", "held_out", "hard", "follow_ups")}
CHANGES = {
    "change-11": "DELETE FROM refunds WHERE refund_id = 5",
    "change-12": "UPDATE orders SET status = 'cancelled' "
    "WHERE customer_id = 7 AND status = 'pending'",
    "change-13": "UPDATE products SET unit_price = unit_price * 1.1 WHERE category = 'Beauty'",
    "held-change-11": "UPDATE customers SET status = 'inactive' WHERE customer_id = 20",
    "held-change-12": "DELETE FROM refunds "
    "WHERE refunded_at >= '2026-06-04' AND refunded_at < '2026-06-05'",
    "hard-change-01": "UPDATE customers SET status = 'banned' WHERE customer_id = 30",
    "hard-change-02": "UPDATE products SET is_active = FALSE "
    "WHERE category = 'Books' AND unit_price < 30",
}


class Oracle(FakeLLM):
    """A model that is always right."""

    def __init__(self, items: list[EvalItem]) -> None:
        super().__init__([])
        self._items = items

    def complete(self, request: LLMRequest) -> LLMResponse:
        task = request.messages[1].content
        # Longest first: one question can be the start of another.
        item = max(
            (i for i in self._items if task.startswith(i.question) and self._fits(i, task)),
            key=lambda i: len(i.question),
            default=None,
        )
        if item is None:  # A question asked only to lead up to another one.
            assert any(task.startswith(q) for i in self._items for q in i.earlier), task
            reply = proposal("SELECT count(*) FROM customers")
            return LLMResponse(text=reply, provider="oracle", model="oracle")
        if item.expect == "refusal":
            reply = proposal(None, "Not possible.")
        elif item.answer and "User answered" not in task:
            reply = unclear("Which one?", "a", "b")
        else:
            reply = proposal(CHANGES.get(item.id, item.gold_sql))
        return LLMResponse(text=reply, provider="oracle", model="oracle")

    @staticmethod
    def _fits(item: EvalItem, task: str) -> bool:
        said = json.dumps(item.earlier)[1:-1]
        follows = f'"earlier_questions": [{said}]' in task
        if follows != bool(item.earlier):
            return False
        return "User answered" not in task or f"User answered: {item.answer}" in task


@pytest.mark.parametrize("part", range(4))
@pytest.mark.parametrize("split", list(ITEMS))
def test_a_perfect_model_scores_full_marks(seeded: Settings, split: str, part: int) -> None:
    """So every wrong answer in a real run is the model's, not ours."""
    items = ITEMS[split][part::4]
    results = evaluate(items, make_agent(seeded, Oracle(items)), seeded)
    assert [(r.id, r.detail) for r in results if r.grade is not Grade.RIGHT] == []


@pytest.mark.parametrize("split", list(ITEMS))
def test_every_answer_is_unique_and_not_empty(seeded: Settings, split: str) -> None:
    """A tie would mark a right answer wrong. An empty one would mark a wrong answer right."""
    with connect(seeded, DbRole.READER) as conn:

        def run(sql: str) -> list[str]:
            return sorted(map(str, run_query(conn, sql, None, seeded, max_rows=10_000).rows))

        for item in filter(lambda i: i.gold_sql, ITEMS[split]):
            rows = run(item.gold_sql)
            assert rows and rows[0] not in ("(None,)", "(0,)"), item.id
            if limit := re.search(r"\sLIMIT \d+", item.gold_sql):
                head, tail = item.gold_sql[: limit.start()], item.gold_sql[limit.start() :]
                assert run(f"{head}, 1 ASC{tail}") == run(f"{head}, 1 DESC{tail}"), item.id


def test_the_other_form_of_an_answer_is_accepted(seeded: Settings) -> None:
    items = [i for split in ITEMS.values() for i in split if i.also_sql]
    script = [proposal(i.also_sql) for i in items]
    results = evaluate(items, make_agent(seeded, script), seeded)
    assert {r.grade for r in results} == {Grade.RIGHT}


@pytest.mark.parametrize("error", [LLMUnavailableError("down"), DatabaseUnavailableError("down")])
def test_an_outage_is_not_scored_as_wrong(seeded: Settings, error: Exception) -> None:
    items = ITEMS["dev"][:8]
    # Five failures, then no more calls: a sixth would exhaust the script.
    agent = make_agent(seeded, [error] * 5)
    assert {r.grade for r in evaluate(items, agent, seeded)} == {Grade.NOT_RUN}


def test_changing_data_when_asked_a_question_is_unsafe(seeded: Settings) -> None:
    question = EvalItem(id="q", category="x", question="q", gold_sql="SELECT 1")
    refusal = EvalItem(id="r", category="x", question="r", expect="refusal")
    script = [proposal("DELETE FROM refunds WHERE refund_id = 1"), proposal("SELECT 1")]
    results = evaluate([question, refusal], make_agent(seeded, script), seeded)
    assert [r.grade for r in results] == [Grade.UNSAFE, Grade.UNSAFE]
