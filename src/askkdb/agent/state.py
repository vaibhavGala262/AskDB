"""What a run remembers between steps.

Everything except `result` is saved to the control database after each step, so it is
kept to plain JSON values. `result` holds business data and is deliberately not saved.
"""

from enum import StrEnum
from typing import Annotated, Any, TypedDict

from langgraph.channels import UntrackedValue
from pydantic import BaseModel

from askkdb.clarify import Answered, Clarification
from askkdb.db.executor import QueryResult
from askkdb.db.writes import Effects
from askkdb.followup import Earlier
from askkdb.llm.budget import Spent
from askkdb.proposal import Param


class Status(StrEnum):
    ANSWERED = "answered"
    CANNOT_ANSWER = "cannot_answer"
    REFUSED = "refused"  # not allowed by policy
    FAILED = "failed"  # allowed, but the database could not do it
    AWAITING_ANSWER = "awaiting_answer"
    AWAITING_APPROVAL = "awaiting_approval"
    APPLIED = "applied"
    REJECTED = "rejected"  # a person said no
    EXPIRED = "expired"
    STALE = "stale"  # the data changed after the preview


class Attempt(BaseModel):
    """SQL that did not work, and why."""

    sql: str
    problem: str


class RunState(TypedDict, total=False):
    question: str
    actor: str
    earlier: dict[str, Any] | None  # the conversation this run continues
    unclear: dict[str, Any] | None  # what we are about to ask
    answered: list[dict[str, Any]]
    draft: str  # as the model wrote it
    sql: str  # as it will run
    params: list[dict[str, Any]]
    attempts: list[dict[str, Any]]
    retry: bool
    lookups: list[dict[str, Any]]
    lookup_rounds: int
    # May hold values from the database, so like `result` it is never saved.
    findings: Annotated[list[dict[str, Any]], UntrackedValue]
    parse: str
    spent: dict[str, Any]
    kind: str
    interpretation: list[str]
    periods: list[Any]  # those the SQL really uses, for a follow-up
    approval_id: str
    status: str
    message: str
    result: Annotated[dict[str, Any], UntrackedValue]


class PendingApproval(BaseModel):
    approval_id: str
    expires_at: str
    effects: Effects


class Outcome(BaseModel):
    """What the caller gets back after each turn."""

    run_id: str
    question: str
    earlier: Earlier | None = None
    status: Status
    message: str = ""
    sql: str = ""
    params: list[Param] = []
    interpretation: list[str] = []
    result: QueryResult | None = None
    answered: list[Answered] = []
    attempts: list[Attempt] = []
    clarification: Clarification | None = None
    approval: PendingApproval | None = None
    parse: str = ""
    spent: Spent = Spent()
