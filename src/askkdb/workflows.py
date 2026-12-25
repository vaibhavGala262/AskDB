"""Save an answered question and run it on a schedule.

A workflow runs saved SQL and never calls the model, so it costs no tokens and cannot start
giving different answers. Only the dates change. If anything it was checked against changes,
it pauses until its owner confirms it again.

The queue is a PostgreSQL table. `FOR UPDATE SKIP LOCKED` lets any number of workers share it
safely, and at a few jobs a minute there is no reason to run Kafka as well.
"""

import hashlib
from contextlib import AbstractContextManager
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import structlog
from psycopg.rows import class_row, dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from askkdb.config import DbRole, Settings
from askkdb.db.connection import Conn, DatabaseUnavailableError, connect
from askkdb.db.executor import QueryError, check_cost, run_query
from askkdb.db.introspect import read_schema, schema_fingerprint
from askkdb.metrics import JOBS, JOBS_WAITING, OLDEST_JOB
from askkdb.periods import find_periods, uses
from askkdb.proposal import Param, ParamValue, bind
from askkdb.safety.policy import POLICY_VERSION, Kind, PolicyViolationError, review
from askkdb.semantic.layer import load_definitions

log = structlog.get_logger("askkdb")

Edge = Literal["start", "end"]
MAX_ATTEMPTS = 3
LEASE = timedelta(minutes=2)
KEEP_RESULTS = timedelta(days=7)


class WorkflowError(ValueError):
    """The request cannot be done. The message is safe to show."""


class Schedule(BaseModel):
    every: Literal["day", "week", "month"]
    hour: int = Field(default=6, ge=0, le=23)

    def latest_slot(self, now: datetime) -> datetime:
        """The most recent scheduled time. Weeks start on Monday, months on the 1st."""
        slot = now.replace(hour=self.hour, minute=0, second=0, microsecond=0)
        if self.every == "week":
            slot -= timedelta(days=slot.weekday())
        elif self.every == "month":
            slot = slot.replace(day=1)
        if slot <= now:
            return slot
        if self.every == "month":
            return (slot - timedelta(days=1)).replace(day=1)
        return slot - timedelta(days=7 if self.every == "week" else 1)


class SavedParam(BaseModel):
    """A fixed value, or one end of a period to work out again on each run."""

    name: str
    value: ParamValue = None
    period: str | None = None
    edge: Edge | None = None


class Workflow(BaseModel):
    workflow_id: UUID
    name: str
    owner: str
    question: str
    sql: str
    params: list[SavedParam]
    schedule: Schedule
    fingerprint: str
    paused_for: str | None
    active_since: datetime


def current_fingerprint(settings: Settings) -> str:
    """Changes when the schema, permissions, business definitions or safety rules change."""
    with connect(settings, DbRole.READER) as conn:
        schema = schema_fingerprint(read_schema(conn))
    parts = f"{schema}|{load_definitions().model_dump_json()}|{POLICY_VERSION}"
    return hashlib.sha256(parts.encode()).hexdigest()


def _save_params(
    question: str, sql: str, params: list[Param], settings: Settings
) -> list[SavedParam]:
    """Link date values back to the words they came from."""
    periods = find_periods(question, settings.reference_date, settings.timezone)
    saved = [SavedParam(name=p.name, value=p.value) for p in params]
    for period in periods:
        linked = set()
        for param in saved:
            edges: tuple[tuple[Edge, datetime], ...] = (
                ("start", period.start),
                ("end", period.end),
            )
            for edge, moment in edges:
                if param.period is None and uses(param.value, moment):
                    param.period, param.edge, param.value = period.phrase, edge, None
                    linked.add(edge)
                    break
        if not linked >= ({"start", "end"} if period.is_over else {"start"}):
            # Saving it anyway would report the same month for ever.
            raise WorkflowError(
                f'The dates for "{period.phrase}" are fixed in this query, so it cannot be '
                "scheduled. Ask the question again and save the new run."
            )
    return saved


def _bind_params(workflow: Workflow, slot: datetime, settings: Settings) -> list[Param]:
    today = slot.astimezone(settings.timezone).date()
    params = []
    for saved in workflow.params:
        value = saved.value
        if saved.period:
            [period] = find_periods(saved.period, today, settings.timezone)
            value = (period.start if saved.edge == "start" else period.end).isoformat()
        params.append(Param(name=saved.name, value=value))
    return params


class WorkflowStore:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _connect(self) -> AbstractContextManager[Conn]:
        return connect(self._settings, DbRole.CONTROL)

    def save(
        self,
        *,
        name: str,
        owner: str,
        question: str,
        sql: str,
        params: list[Param],
        schedule: Schedule,
        now: datetime,
    ) -> Workflow:
        workflow = Workflow(
            workflow_id=uuid4(),
            name=name,
            owner=owner,
            question=question,
            sql=sql,
            params=_save_params(question, sql, params, self._settings),
            schedule=schedule,
            fingerprint=current_fingerprint(self._settings),
            paused_for=None,
            active_since=now,
        )
        self._check(workflow)
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO workflows (workflow_id, name, owner, question, sql, params,
                                          schedule, fingerprint, active_since)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [
                    workflow.workflow_id,
                    name,
                    owner,
                    question,
                    sql,
                    Jsonb([p.model_dump() for p in workflow.params]),
                    Jsonb(schedule.model_dump()),
                    workflow.fingerprint,
                    now,
                ],
            )
        return workflow

    def _check(self, workflow: Workflow) -> str:
        """The SQL to run, checked against today's schema and rules."""
        with connect(self._settings, DbRole.READER) as conn:
            verdict = review(workflow.sql, read_schema(conn))
        if verdict.kind is not Kind.READ:
            raise WorkflowError("Only questions can be scheduled, not changes.")
        return verdict.sql

    def owned_by(self, owner: str) -> list[Workflow]:
        with self._connect() as conn, conn.cursor(row_factory=class_row(Workflow)) as cursor:
            cursor.execute("SELECT * FROM workflows WHERE owner = %s ORDER BY name", [owner])
            return cursor.fetchall()

    def get(self, workflow_id: UUID, owner: str) -> Workflow:
        found = [w for w in self.owned_by(owner) if w.workflow_id == workflow_id]
        if not found:
            raise LookupError("There is no such workflow.")
        return found[0]

    def pause(self, workflow_id: UUID, reason: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE workflows SET paused_for = %s WHERE workflow_id = %s",
                [reason, workflow_id],
            )

    def resume(self, workflow_id: UUID, owner: str, now: datetime) -> Workflow:
        """The owner accepts the workflow as it stands under today's schema and rules."""
        workflow = self.get(workflow_id, owner)
        try:
            self._check(workflow)
        except PolicyViolationError as exc:
            raise WorkflowError(f"It no longer passes the checks: {exc}") from exc
        with self._connect() as conn:
            conn.execute(
                "UPDATE workflows SET paused_for = NULL, fingerprint = %s, active_since = %s"
                " WHERE workflow_id = %s",
                [current_fingerprint(self._settings), now, workflow_id],
            )
        return self.get(workflow_id, owner)

    def results(self, workflow_id: UUID, owner: str) -> list[dict[str, Any]]:
        self.get(workflow_id, owner)
        with self._connect() as conn, conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                "SELECT slot, status, attempts, result, error, finished_at FROM jobs"
                " WHERE workflow_id = %s ORDER BY slot DESC LIMIT 20",
                [workflow_id],
            )
            return cursor.fetchall()

    # The worker's side.

    def enqueue_due(self, now: datetime) -> int:
        """Create the jobs that are due. Several workers may do this at once.

        Only the latest slot is created, so an outage is not followed by a flood of old ones.
        """
        created = 0
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT workflow_id, schedule, active_since FROM workflows WHERE paused_for IS NULL"
            ).fetchall()
            for workflow_id, schedule, active_since in rows:
                local = now.astimezone(self._settings.timezone)
                slot = Schedule.model_validate(schedule).latest_slot(local)
                if slot > active_since:
                    created += conn.execute(
                        "INSERT INTO jobs (workflow_id, slot, ready_at) VALUES (%s, %s, %s)"
                        " ON CONFLICT DO NOTHING",
                        [workflow_id, slot, now],
                    ).rowcount
            conn.execute("DELETE FROM jobs WHERE finished_at < %s", [now - KEEP_RESULTS])
        return created

    def measure_queue(self, now: datetime) -> None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT count(*), min(ready_at) FROM jobs"
                " WHERE status IN ('waiting', 'running') AND ready_at <= %s",
                [now],
            ).fetchone()
        assert row is not None
        JOBS_WAITING.set(row[0])
        OLDEST_JOB.set((now - row[1]).total_seconds() if row[1] else 0)

    def _claim(self, now: datetime) -> tuple[UUID, datetime, int] | None:
        """Take one job for the length of a lease. A crashed worker's job comes back."""
        with self._connect() as conn:
            row: tuple[UUID, datetime, int] | None = conn.execute(
                """UPDATE jobs SET status = 'running', attempts = attempts + 1, ready_at = %s
                   WHERE (workflow_id, slot) = (
                       SELECT workflow_id, slot FROM jobs
                       WHERE status IN ('waiting', 'running') AND ready_at <= %s
                       ORDER BY ready_at LIMIT 1 FOR UPDATE SKIP LOCKED)
                   RETURNING workflow_id, slot, attempts""",
                [now + LEASE, now],
            ).fetchone()
            return row

    def run_next(self, now: datetime) -> bool:
        """Run one waiting job. False if there was none."""
        claimed = self._claim(now)
        if claimed is None:
            return False
        workflow_id, slot, attempt = claimed
        status, result, error, ready_at = "done", None, None, now
        try:
            if attempt > MAX_ATTEMPTS:
                raise QueryError("The worker stopped several times while running this.")
            result = self._run(workflow_id, slot)
        except DatabaseUnavailableError as exc:
            # The only failure that may pass by itself.
            error = str(exc)
            status = "failed" if attempt >= MAX_ATTEMPTS else "waiting"
            ready_at = now + timedelta(minutes=2**attempt)
        except (QueryError, PolicyViolationError, WorkflowError) as exc:
            status, error = "failed", str(exc)
        if status != "waiting":
            JOBS.labels(status).inc()
        if status == "failed":
            log.error("workflow_failed", workflow_id=str(workflow_id), slot=slot.isoformat())
        with self._connect() as conn:
            # The attempt number is checked so a slow worker whose lease ran out cannot
            # overwrite the result of the worker that replaced it.
            conn.execute(
                """UPDATE jobs SET status = %s, result = %s, error = %s, ready_at = %s,
                          finished_at = CASE WHEN %s = 'waiting' THEN NULL ELSE %s END
                   WHERE workflow_id = %s AND slot = %s AND attempts = %s""",
                [
                    status,
                    Jsonb(result) if result else None,
                    error,
                    ready_at,
                    status,
                    now,
                    workflow_id,
                    slot,
                    attempt,
                ],
            )
        return True

    def _run(self, workflow_id: UUID, slot: datetime) -> dict[str, Any]:
        with self._connect() as conn, conn.cursor(row_factory=class_row(Workflow)) as cursor:
            cursor.execute("SELECT * FROM workflows WHERE workflow_id = %s", [workflow_id])
            workflow = cursor.fetchone()
            active = conn.execute(
                "SELECT is_active FROM users u JOIN workflows w ON w.owner = u.name"
                " WHERE workflow_id = %s",
                [workflow_id],
            ).fetchone()
        assert workflow is not None
        reason = None
        if not (active and active[0]):
            reason = "Its owner no longer has access."
        elif workflow.fingerprint != current_fingerprint(self._settings):
            reason = "The database, the business definitions or the safety rules changed."
        if reason:
            self.pause(workflow_id, reason)
            raise WorkflowError(f"Paused: {reason} The owner has to confirm it again.")
        statement, values = bind(
            self._check(workflow), _bind_params(workflow, slot, self._settings)
        )
        with connect(self._settings, DbRole.READER) as conn:
            check_cost(conn, statement, values, self._settings.max_plan_cost)
            return run_query(conn, statement, values, self._settings).model_dump(mode="json")
