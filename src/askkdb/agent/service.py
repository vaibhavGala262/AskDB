"""The agent as the rest of the app sees it: ask, then answer or decide if needed."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

import psycopg
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

from askkdb.agent.graph import Steps, build_graph
from askkdb.agent.state import Outcome, Status
from askkdb.approvals import ApprovalStore
from askkdb.config import DbRole, Settings
from askkdb.followup import MAX_EARLIER, Earlier, FollowUpError
from askkdb.llm.base import LLMClient
from askkdb.safety.policy import Kind
from askkdb.safety.question import clean_question
from askkdb.semantic.layer import load_definitions
from askkdb.tracing import TraceStore


class UnknownRunError(LookupError):
    """There is no such run, or it is not waiting for an answer."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


class RunBusyError(RuntimeError):
    """Another request is working on this run right now."""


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
        self._control = settings.conninfo(DbRole.CONTROL)
        self.approvals = ApprovalStore(settings)
        self.traces = TraceStore(settings)
        steps = Steps(settings, llm, fallback, self.approvals, load_definitions(), now)
        self._graph = build_graph(steps).compile(checkpointer=checkpointer)

    def ask(self, question: str, *, actor: str, after: str | None = None) -> Outcome:
        """Ask something new, or continue from an answered run."""
        state: dict[str, Any] = {"question": clean_question(question), "actor": actor}
        if after is not None:
            state["earlier"] = self._earlier(after, actor).model_dump(mode="json")
        return self._advance(uuid4().hex, state)

    def _earlier(self, run_id: str, actor: str) -> Earlier:
        values = self._graph.get_state(self._config(run_id)).values
        # The same reply for "not yours" and "does not exist", so ids cannot be probed.
        if values.get("actor") != actor:
            raise UnknownRunError("There is no such run.")
        if values.get("status") != Status.ANSWERED or values.get("kind") != Kind.READ:
            raise FollowUpError("Only a question that was answered can be followed up.")
        before = Earlier.model_validate(values["earlier"]) if values.get("earlier") else None
        replies = [a["answer"] for a in values.get("answered", [])]
        questions = [
            *(before.questions if before else []),
            "\n".join([values["question"], *replies]),
        ]
        return Earlier.model_validate(
            {
                "questions": questions[-MAX_EARLIER:],
                "answered": [*(before.answered if before else []), *values.get("answered", [])],
                "sql": values["draft"],
                "params": values["params"],
                "periods": values.get("periods", []),
            }
        )

    def answer(self, run_id: str, reply: str) -> Outcome:
        """Answer the question a run is waiting on."""
        with self._only_one(run_id):
            return self._answer(run_id, reply)

    @contextmanager
    def _only_one(self, run_id: str) -> Iterator[None]:
        """Stop two requests, such as a double click, from working on the same run at once.

        The lock is in the database, so it also works between two servers, and it goes
        away by itself if the process dies.
        """
        with psycopg.connect(self._control, autocommit=True) as conn:
            row = conn.execute("SELECT pg_try_advisory_lock(hashtext(%s))", [run_id]).fetchone()
            if not (row and row[0]):
                raise RunBusyError("This run is already being worked on.")
            yield

    def owner(self, run_id: str) -> str | None:
        """Who started a run, or None if there is no such run."""
        actor: str | None = self._graph.get_state(self._config(run_id)).values.get("actor")
        return actor

    def show(self, run_id: str) -> Outcome:
        """Where a run stands, without its result rows."""
        snapshot = self._graph.get_state(self._config(run_id))
        if not snapshot.values:
            raise UnknownRunError("There is no such run.")
        if not snapshot.interrupts and "status" not in snapshot.values:
            with self._only_one(run_id):  # Being worked on, or did it stop?
                snapshot = self._graph.get_state(self._config(run_id))
        waiting = {"__interrupt__": snapshot.interrupts} if snapshot.interrupts else {}
        # Neither waiting nor finished: the process stopped part-way through.
        stopped = {"status": Status.FAILED, "message": "This run stopped before it finished."}
        return self._outcome(run_id, stopped | snapshot.values | waiting)

    def _answer(self, run_id: str, reply: str) -> Outcome:
        snapshot = self._graph.get_state(self._config(run_id))
        if snapshot.next == ("wait_for_answer",):
            return self._advance(run_id, Command(resume=clean_question(reply)))
        if snapshot.values.get("answered") and snapshot.next and not snapshot.interrupts:
            # The answer was saved but the process stopped before finishing.
            return self._advance(run_id, None)
        raise UnknownRunError(f"Run {run_id} is not waiting for an answer.")

    def decide(self, run_id: str, *, approved: bool, actor: str) -> Outcome:
        """Approve or reject the change a run is waiting on.

        Deciding again after it was applied is safe: the first decision stands. Only one
        request at a time, because a run that is still being saved can look finished
        before its result is there.
        """
        with self._only_one(run_id):
            return self._decide(run_id, approved=approved, actor=actor)

    def _decide(self, run_id: str, *, approved: bool, actor: str) -> Outcome:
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


@contextmanager
def open_agent(
    settings: Settings,
    llm: LLMClient,
    *,
    fallback: LLMClient | None = None,
    now: Callable[[], datetime] = _utc_now,
) -> Iterator[Agent]:
    """An agent whose runs survive a restart. Safe to use from several threads."""
    options = {"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row}
    with ConnectionPool(
        settings.conninfo(DbRole.CONTROL), min_size=1, max_size=10, kwargs=options, open=True
    ) as pool:
        saver = PostgresSaver(cast(ConnectionPool[psycopg.Connection[DictRow]], pool))
        yield Agent(settings, llm, saver, fallback=fallback, now=now)
