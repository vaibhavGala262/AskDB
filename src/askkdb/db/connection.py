"""Open connections with the limits every query must run under."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg

from askkdb.config import DbRole, Settings
from askkdb.db.introspect import SCHEMA


class DatabaseUnavailableError(Exception):
    """No connection, or it was lost part-way.

    Deliberately not a QueryError: if the connection drops during a commit, nobody
    knows whether the change was saved, so this must never be reported as a failure.
    """


@contextmanager
def connect(settings: Settings, role: DbRole) -> Iterator[psycopg.Connection[Any]]:
    """A connection that commits on success and rolls back on error."""
    options = (
        f"-c statement_timeout={settings.statement_timeout_ms}"
        f" -c lock_timeout={settings.lock_timeout_ms}"
        f" -c idle_in_transaction_session_timeout={2 * settings.statement_timeout_ms}"
        f" -c search_path={SCHEMA} -c timezone=UTC"
    )
    if role is DbRole.READER:
        options += " -c default_transaction_read_only=on"
    try:
        conn = psycopg.connect(settings.conninfo(role), options=options)
    except psycopg.OperationalError as exc:
        raise DatabaseUnavailableError("The database is not reachable right now.") from exc
    try:
        with conn:
            yield conn
    except psycopg.OperationalError as exc:
        if conn.broken:
            raise DatabaseUnavailableError(
                "The database connection was lost. If you were approving a change, approve "
                "it again to find out whether it was applied. It will not be applied twice."
            ) from exc
        raise
