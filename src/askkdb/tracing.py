"""What happened in a run, step by step.

Events never contain the question, parameter values, literals from the SQL, or results.
The run id links them to the saved run for someone who is allowed to see it.
"""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import psycopg
import sqlglot
import structlog
from psycopg.types.json import Jsonb
from sqlglot import exp
from sqlglot.errors import SqlglotError

from askkdb.config import DbRole, Settings
from askkdb.db.connection import DatabaseUnavailableError, connect
from askkdb.metrics import observe_turn

log = structlog.get_logger("askkdb")

_events: ContextVar[list[dict[str, Any]] | None] = ContextVar("events", default=None)


def record(step: str, **data: Any) -> None:
    """Note an event in the current run. Does nothing outside a run."""
    events = _events.get()
    if events is not None:
        events.append({"step": step, "at": time.time(), **data})


def without_values(sql: str) -> str:
    """The SQL with every literal replaced, so it can be kept in a trace."""
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except SqlglotError:
        return "(not readable)"
    hidden = tree.transform(lambda n: exp.Placeholder() if isinstance(n, exp.Literal) else n)
    return hidden.sql(dialect="postgres", comments=False)


class TraceStore:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @contextmanager
    def turn(self, run_id: str) -> Iterator[None]:
        """Collect events while the agent works, then save them together."""
        events: list[dict[str, Any]] = []
        token = _events.set(events)
        started = time.perf_counter()
        error = None
        try:
            yield
        except BaseException as exc:
            error = type(exc).__name__
            raise
        finally:
            _events.reset(token)
            seconds = time.perf_counter() - started
            observe_turn(events, seconds, error)
            duration_ms = round(seconds * 1000)
            tokens = sum(e.get("tokens", 0) for e in events)
            events.append(
                {"step": "turn_ended", "at": time.time(), "ms": duration_ms, "error": error}
            )
            self._save(run_id, events)
            log.info("turn", run_id=run_id, ms=duration_ms, tokens=tokens, error=error)

    def _save(self, run_id: str, events: list[dict[str, Any]]) -> None:
        rows = [(run_id, e.pop("step"), e.pop("at"), Jsonb(e)) for e in events]
        try:
            with connect(self._settings, DbRole.CONTROL) as conn, conn.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO trace_events (run_id, step, at, data)"
                    " VALUES (%s, %s, to_timestamp(%s), %s)",
                    rows,
                )
        except (psycopg.Error, DatabaseUnavailableError) as exc:
            # Losing a trace is better than failing a run that worked.
            log.warning("trace_not_saved", run_id=run_id, error=type(exc).__name__)

    def read(self, run_id: str) -> list[tuple[Any, ...]]:
        with connect(self._settings, DbRole.CONTROL) as conn:
            return conn.execute(
                "SELECT at, step, data FROM trace_events WHERE run_id = %s ORDER BY id", [run_id]
            ).fetchall()
