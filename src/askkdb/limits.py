"""Sliding one-minute limits.

The shared version lives in PostgreSQL. With two servers, each counting in its own memory,
a limit of 10 a minute would really be 20.
"""

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from askkdb.config import DbRole, Settings
from askkdb.db.connection import connect

WINDOW_S = 60.0


@dataclass(frozen=True)
class Limits:
    requests_per_minute: int
    tokens_per_minute: int | None = None

    def wait(self, count: int, tokens: float, oldest_leaves_in: float, estimate: int) -> float:
        """How long until there is room, or 0 if there is room now."""
        full = count >= self.requests_per_minute
        if self.tokens_per_minute is not None and count:
            full = full or tokens + estimate > self.tokens_per_minute
        return max(oldest_leaves_in, 0.01) if full else 0.0


class Window(Protocol):
    def take(self, estimate: int = 0) -> tuple[float, int]:
        """Take a slot and return (0, ticket), or (seconds to wait, 0)."""
        ...

    def settle(self, ticket: int, tokens: int) -> None:
        """Replace the estimate with what was really used."""
        ...


class LocalWindow:
    """For a single process, and for tests."""

    def __init__(self, limits: Limits, clock: Callable[[], float] = time.monotonic) -> None:
        self._limits = limits
        self._clock = clock
        self._recent: deque[tuple[int, float]] = deque()
        self._tokens: dict[int, int] = {}
        self._next = 1
        self._lock = threading.Lock()

    def take(self, estimate: int = 0) -> tuple[float, int]:
        with self._lock:
            now = self._clock()
            while self._recent and self._recent[0][1] <= now - WINDOW_S:
                self._tokens.pop(self._recent.popleft()[0])
            leaves_in = self._recent[0][1] + WINDOW_S - now if self._recent else 0.0
            used = sum(self._tokens.values())
            wait = self._limits.wait(len(self._recent), used, leaves_in, estimate)
            if wait:
                return wait, 0
            ticket, self._next = self._next, self._next + 1
            self._recent.append((ticket, now))
            self._tokens[ticket] = estimate
            return 0.0, ticket

    def settle(self, ticket: int, tokens: int) -> None:
        with self._lock:
            if ticket in self._tokens:
                self._tokens[ticket] = tokens


class SharedWindow:
    """One limit for every process that uses the same control database."""

    def __init__(self, settings: Settings, key: str, limits: Limits) -> None:
        self._settings = settings
        self._key = key
        self._limits = limits

    def take(self, estimate: int = 0) -> tuple[float, int]:
        with connect(self._settings, DbRole.CONTROL) as conn:
            # One at a time per key: two servers must not both see the last free slot.
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [self._key])
            # The database's clock, since servers' clocks differ. clock_timestamp() and not
            # now(), which is when the transaction began, before waiting for the lock.
            row = conn.execute(
                """SELECT count(*), coalesce(sum(tokens), 0),
                          coalesce(extract(epoch FROM min(at) + interval '60 seconds'
                                                      - clock_timestamp()), 0)
                   FROM rate_events
                   WHERE key = %s AND at > clock_timestamp() - interval '60 seconds'""",
                [self._key],
            ).fetchone()
            assert row is not None
            wait = self._limits.wait(row[0], float(row[1]), float(row[2]), estimate)
            if wait:
                return wait, 0
            conn.execute(
                "DELETE FROM rate_events WHERE key = %s"
                " AND at < clock_timestamp() - interval '60 seconds'",
                [self._key],
            )
            ticket = conn.execute(
                "INSERT INTO rate_events (key, at, tokens)"
                " VALUES (%s, clock_timestamp(), %s) RETURNING id",
                [self._key, estimate],
            ).fetchone()
            assert ticket is not None
            return 0.0, int(ticket[0])

    def settle(self, ticket: int, tokens: int) -> None:
        with connect(self._settings, DbRole.CONTROL) as conn:
            conn.execute("UPDATE rate_events SET tokens = %s WHERE id = %s", [tokens, ticket])
