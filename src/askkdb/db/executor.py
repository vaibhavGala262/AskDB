"""Run a checked query and return a bounded result."""

import time
from collections.abc import Mapping
from typing import Any

import psycopg
from pydantic import BaseModel

from askkdb.config import Settings

_BATCH = 50


class QueryError(Exception):
    """The database refused or failed the statement. Safe to show to a user.

    `fixable` marks mistakes in the SQL itself, like a wrong column name.
    """

    fixable = False


class BadSQLError(QueryError):
    """The statement does not fit the database. Worth one more try by the model."""

    fixable = True


class QueryTooExpensiveError(QueryError):
    """Stopped before running, based on the planner's estimate.

    Not fixable: the model could only "fix" it by answering a smaller question.
    """


class QueryResult(BaseModel):
    columns: list[str]
    rows: list[tuple[Any, ...]]
    truncated: bool = False
    duration_ms: float = 0.0


# Unknown names, wrong types, bad syntax, division by zero.
_MISTAKES = (psycopg.errors.ProgrammingError, psycopg.errors.DataError)
_PERMISSION = psycopg.errors.InsufficientPrivilege


def readable(error: psycopg.Error) -> QueryError:
    """Turn a driver error into one line a person can act on."""
    if isinstance(error, psycopg.errors.QueryCanceled):
        return QueryError("The query took too long and was cancelled.")
    if isinstance(error, psycopg.errors.ConfigurationLimitExceeded):
        return QueryError("The query needed too much temporary storage and was stopped.")
    if isinstance(error, _MISTAKES) and not isinstance(error, _PERMISSION):
        return BadSQLError(error.diag.message_primary or str(error))
    return QueryError(error.diag.message_primary or str(error))


def check_cost(
    conn: psycopg.Connection[Any], sql: str, values: Mapping[str, Any] | None, max_cost: float
) -> float:
    """Ask the planner what the query would cost, without running it.

    Plain EXPLAIN only. EXPLAIN ANALYZE executes the statement.
    """
    try:
        row = conn.execute(b"EXPLAIN (FORMAT JSON) " + sql.encode(), values).fetchone()
    except psycopg.Error as exc:
        raise readable(exc) from exc
    assert row is not None
    cost = float(row[0][0]["Plan"]["Total Cost"])
    if cost > max_cost:
        raise QueryTooExpensiveError(
            "This query would scan too much data. Try a narrower question, such as a "
            "shorter period."
        )
    return cost


def run_query(
    conn: psycopg.Connection[Any],
    sql: str,
    values: Mapping[str, Any] | None,
    settings: Settings,
    *,
    max_rows: int | None = None,
) -> QueryResult:
    """Run a SELECT, stopping at the row or byte limit.

    A server-side cursor keeps unread rows in the database. A normal cursor would
    load the whole result into memory before the limit applied.
    """
    max_rows = max_rows or settings.max_rows
    rows: list[tuple[Any, ...]] = []
    size = 0
    truncated = False
    started = time.perf_counter()
    try:
        with conn.cursor(name="askkdb_query") as cursor:
            cursor.execute(sql.encode(), values)
            columns = [c.name for c in cursor.description or []]
            while not truncated and (batch := cursor.fetchmany(_BATCH)):
                for row in batch:
                    size += sum(len(str(value)) for value in row)
                    if len(rows) == max_rows or size > settings.max_result_bytes:
                        truncated = True
                        break
                    rows.append(row)
    except psycopg.Error as exc:
        raise readable(exc) from exc
    return QueryResult(
        columns=columns,
        rows=rows,
        truncated=truncated,
        duration_ms=(time.perf_counter() - started) * 1000,
    )
