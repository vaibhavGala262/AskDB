"""Score answers by comparing result sets, never SQL text."""

import itertools
import time
from collections import Counter
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from askkdb.agent.service import Agent
from askkdb.agent.state import Status
from askkdb.config import DbRole, Settings
from askkdb.db.connection import connect
from askkdb.db.executor import run_query
from askkdb.errors import USER_FACING

EVAL_DIR = Path("evals")
Rows = Sequence[tuple[Any, ...]]


class EvalItem(BaseModel):
    id: str
    category: str
    question: str
    gold_sql: str
    # Set when the question is ambiguous: what the user says when asked. gold_sql is then
    # the right query for that answer.
    answer: str | None = None


class EvalOutcome(BaseModel):
    id: str
    category: str
    correct: bool
    ambiguous: bool = False
    asked: bool = False
    repairs: int = 0
    detail: str = ""
    sql: str = ""
    tokens: int = 0
    parse: str = ""


def load_items(split: str) -> list[EvalItem]:
    raw = yaml.safe_load((EVAL_DIR / f"{split}.yaml").read_text("utf-8"))
    return [EvalItem.model_validate(item) for item in raw]


def _normalise(value: Any) -> Any:
    """Make equal answers compare equal: 3 == 3.0, midnight == its date."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int | float | Decimal):
        return round(float(value), 2) + 0.0
    if isinstance(value, datetime):
        midnight = value.hour == value.minute == value.second == value.microsecond == 0
        return value.date().isoformat() if midnight else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def results_match(expected: Rows, actual: Rows) -> bool:
    """True if the expected columns appear in the actual result with the same rows.

    Row order, column order and extra columns are ignored: "name and total" and
    "total, name, id" are the same answer to a person.
    """
    if len(expected) != len(actual):
        return False
    if not expected:
        return True
    want = [tuple(map(_normalise, row)) for row in expected]
    have = [tuple(map(_normalise, row)) for row in actual]
    have_columns = [Counter(col) for col in zip(*have, strict=True)]
    candidates = [
        [i for i, col in enumerate(have_columns) if col == Counter(want_col)]
        for want_col in zip(*want, strict=True)
    ]
    target = Counter(want)
    return any(
        len(set(choice)) == len(choice)
        and Counter(tuple(row[i] for i in choice) for row in have) == target
        for choice in itertools.product(*candidates)
    )


def evaluate(
    items: list[EvalItem],
    agent: Agent,
    settings: Settings,
    *,
    delay_s: float = 0.0,
) -> list[EvalOutcome]:
    outcomes: list[EvalOutcome] = []
    for index, item in enumerate(items):
        if index and delay_s:
            time.sleep(delay_s)
        with connect(settings, DbRole.READER) as conn:
            gold = run_query(conn, item.gold_sql, None, settings, max_rows=10_000)
        outcome = EvalOutcome(id=item.id, category=item.category, correct=False)
        outcome.ambiguous = item.answer is not None
        try:
            got = agent.ask(item.question, actor="eval")
            while got.status is Status.AWAITING_ANSWER:
                outcome.asked = True
                if item.answer is None:
                    break
                got = agent.answer(got.run_id, item.answer)
        except USER_FACING as exc:
            outcome.detail = f"{type(exc).__name__}: {exc}"
        else:
            if outcome.asked != outcome.ambiguous:
                asked = got.clarification.question if got.clarification else ""
                outcome.detail = f"asked needlessly: {asked}" if outcome.asked else "did not ask"
            elif got.result is None:
                outcome.detail = f"{got.status}: {got.message}"
            else:
                outcome.correct = results_match(gold.rows, got.result.rows)
                outcome.detail = "" if outcome.correct else "different result"
            outcome.sql = got.sql
            outcome.repairs = len(got.attempts)
            outcome.tokens = got.spent.tokens
            outcome.parse = got.parse
        outcomes.append(outcome)
    return outcomes
