"""Open connections with the limits every query must run under."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg

from askkdb.config import DbRole, Settings
from askkdb.db.introspect import SCHEMA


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
    with psycopg.connect(settings.conninfo(role), options=options) as conn:
        yield conn
