"""Run a statement and return a bounded result."""

import time
from collections.abc import Mapping
from typing import Any

import psycopg
from pydantic import BaseModel


class QueryError(Exception):
    """The database refused or failed the statement. Safe to show to a user."""


class QueryResult(BaseModel):
    columns: list[str]
    rows: list[tuple[Any, ...]]
    truncated: bool = False
    affected_rows: int = 0
    duration_ms: float = 0.0


def execute(
    conn: psycopg.Connection[Any],
    statement: str,
    values: Mapping[str, Any] | None = None,
    *,
    max_rows: int,
) -> QueryResult:
    started = time.perf_counter()
    try:
        cursor = conn.execute(statement.encode(), values)
        rows = cursor.fetchmany(max_rows + 1) if cursor.description else []
    except psycopg.errors.QueryCanceled as exc:
        raise QueryError("The query took too long and was cancelled.") from exc
    except psycopg.Error as exc:
        raise QueryError(exc.diag.message_primary or str(exc)) from exc
    return QueryResult(
        columns=[c.name for c in cursor.description or []],
        rows=rows[:max_rows],
        truncated=len(rows) > max_rows,
        affected_rows=0 if cursor.description else cursor.rowcount,
        duration_ms=(time.perf_counter() - started) * 1000,
    )
