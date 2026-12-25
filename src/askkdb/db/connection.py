"""Pooled connections with the limits every query must run under."""

import atexit
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from askkdb.config import DbRole, Settings
from askkdb.db.introspect import SCHEMA

# Per process. Two servers and a worker must stay within the login's own limit, which is
# 20 for the reader and 5 for the writer. One writer is enough: changes are small, short, and
# each has waited for a person. A second one at the same moment waits its turn.
_POOL_SIZE = {DbRole.READER: 6, DbRole.WRITER: 1, DbRole.CONTROL: 10, DbRole.OWNER: 1}

Conn = psycopg.Connection[Any]
_pools: dict[tuple[str, str], ConnectionPool[Conn]] = {}
_pools_lock = threading.Lock()


class DatabaseUnavailableError(Exception):
    """No connection, or it was lost part-way.

    Deliberately not a QueryError: if the connection drops during a commit, nobody
    knows whether the change was saved, so this must never be reported as a failure.
    """


def _clean(conn: Conn) -> None:
    """Undo per-use settings, so the next user of this connection starts fresh."""
    conn.isolation_level = None


def _pool(settings: Settings, role: DbRole) -> ConnectionPool[Conn]:
    options = f"-c statement_timeout={settings.statement_timeout_ms} -c timezone=UTC"
    if role is not DbRole.CONTROL:
        options += (
            f" -c lock_timeout={settings.lock_timeout_ms}"
            f" -c idle_in_transaction_session_timeout={2 * settings.statement_timeout_ms}"
            f" -c search_path={SCHEMA}"
        )
    if role is DbRole.READER:
        options += " -c default_transaction_read_only=on"
    key = (settings.conninfo(role), options)
    with _pools_lock:
        if key not in _pools:
            _pools[key] = ConnectionPool(
                key[0],
                # Prepared statements would break when a table changes under a kept
                # connection.
                kwargs={"options": options, "prepare_threshold": None},
                min_size=0,
                max_size=_POOL_SIZE[role],
                timeout=settings.connect_timeout_s,
                max_idle=60,
                check=ConnectionPool.check_connection,
                reset=_clean,
                open=True,
            )
        return _pools[key]


@atexit.register
def close_pools() -> None:
    with _pools_lock:
        while _pools:
            _pools.popitem()[1].close()


@contextmanager
def connect(settings: Settings, role: DbRole) -> Iterator[Conn]:
    """A connection that commits on success and rolls back on error."""
    pool = _pool(settings, role)
    try:
        conn = pool.getconn()
    except psycopg.OperationalError as exc:
        raise DatabaseUnavailableError("The database is not available right now.") from exc
    try:
        yield conn
        conn.commit()
    except psycopg.OperationalError as exc:
        if conn.broken:
            raise DatabaseUnavailableError(
                "The database connection was lost. If you were approving a change, approve "
                "it again to find out whether it was applied. It will not be applied twice."
            ) from exc
        raise
    finally:
        if not conn.broken:
            conn.rollback()  # does nothing after a commit
        pool.putconn(conn)
