"""The agent as the rest of the app sees it: ask, then answer or decide if needed."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import resources
from typing import Any
from uuid import uuid4

import psycopg
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command

from askkdb.agent.graph import Steps, build_graph
from askkdb.agent.state import Outcome, Status
from askkdb.approvals import ApprovalStore
from askkdb.config import DbRole, Settings
from askkdb.llm.base import LLMClient
from askkdb.safety.question import clean_question
from askkdb.semantic.layer import load_definitions
from askkdb.tracing import TraceStore


class UnknownRunError(LookupError):
    """There is no such run, or it is not waiting for an answer."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


class Agent:
    def __init__(
        self,
        settings: Settings,
        llm: LLMClient,
        checkpointer: BaseCheckpointSaver[Any],
        *,
        fallback: LLMClient | None = None,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        self.approvals = ApprovalStore(settings)
        self.traces = TraceStore(settings)
        steps = Steps(settings, llm, fallback, self.approvals, load_definitions(), now)
        self._graph = build_graph(steps).compile(checkpointer=checkpointer)

    def ask(self, question: str, *, actor: str) -> Outcome:
        run_id = uuid4().hex
        state = {"question": clean_question(question), "actor": actor}
        return self._advance(run_id, state)

    def answer(self, run_id: str, reply: str) -> Outcome:
        """Answer the question a run is waiting on."""
        snapshot = self._graph.get_state(self._config(run_id))
        if snapshot.next == ("wait_for_answer",):
            return self._advance(run_id, Command(resume=clean_question(reply)))
        if snapshot.values.get("answered") and snapshot.next and not snapshot.interrupts:
            # The answer was saved but the process stopped before finishing.
            return self._advance(run_id, None)
        raise UnknownRunError(f"Run {run_id} is not waiting for an answer.")

    def decide(self, run_id: str, *, approved: bool, actor: str) -> Outcome:
        """Approve or reject the change a run is waiting on.

        Deciding again after it was applied is safe: the first decision stands.
        """
        snapshot = self._graph.get_state(self._config(run_id))
        if not snapshot.values.get("approval_id"):
            raise UnknownRunError(f"Run {run_id} is not waiting for approval.")
        if not snapshot.next:
            return self._outcome(run_id, snapshot.values)
        if snapshot.interrupts:
            return self._advance(run_id, Command(resume={"approved": approved, "by": actor}))
        # The decision was recorded but the process stopped before finishing.
        return self._advance(run_id, None)

    @staticmethod
    def _config(run_id: str) -> RunnableConfig:
        return {"configurable": {"thread_id": run_id}}

    def _advance(self, run_id: str, step: Any) -> Outcome:
        # "sync" saves each step before the next begins, so a crash loses nothing.
        with self.traces.turn(run_id):
            values = self._graph.invoke(step, self._config(run_id), durability="sync")
        return self._outcome(run_id, values)

    @staticmethod
    def _outcome(run_id: str, values: dict[str, Any]) -> Outcome:
        interrupts = values.get("__interrupt__")
        waiting: dict[str, Any] = {}
        if interrupts and "approval_id" in interrupts[0].value:
            waiting = {"status": Status.AWAITING_APPROVAL, "approval": interrupts[0].value}
        elif interrupts:
            waiting = {"status": Status.AWAITING_ANSWER, "clarification": interrupts[0].value}
        return Outcome.model_validate(
            {
                **{k: v for k, v in values.items() if k in Outcome.model_fields},
                **waiting,
                "run_id": run_id,
            }
        )


def prepare_control_database(settings: Settings) -> None:
    """Create the agent's own tables. Safe to run every time."""
    script = resources.files("askkdb.db.sql").joinpath("control.sql").read_bytes()
    with psycopg.connect(settings.conninfo(DbRole.CONTROL)) as conn:
        conn.execute(script)
    with PostgresSaver.from_conn_string(settings.conninfo(DbRole.CONTROL)) as saver:
        saver.setup()


@contextmanager
def open_agent(
    settings: Settings,
    llm: LLMClient,
    *,
    fallback: LLMClient | None = None,
    now: Callable[[], datetime] = _utc_now,
) -> Iterator[Agent]:
    """An agent whose runs survive a restart."""
    with PostgresSaver.from_conn_string(settings.conninfo(DbRole.CONTROL)) as saver:
        yield Agent(settings, llm, saver, fallback=fallback, now=now)
