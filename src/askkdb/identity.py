"""Who is calling, and what they may do."""

import hashlib
import secrets
from enum import StrEnum
from typing import Any

import psycopg
from pydantic import BaseModel

from askkdb.config import DbRole, Settings


class Role(StrEnum):
    ANALYST = "analyst"  # asks questions and requests changes
    APPROVER = "approver"  # can also decide on changes other people requested


class User(BaseModel):
    name: str
    role: Role


class UserExistsError(ValueError):
    """The name is taken."""


def _hash(key: str) -> str:
    # A slow password hash is not needed: keys are 256 random bits, not guessable words.
    return hashlib.sha256(key.encode()).hexdigest()


class UserStore:
    def __init__(self, settings: Settings) -> None:
        self._conninfo = settings.conninfo(DbRole.CONTROL)

    def _connect(self) -> psycopg.Connection[Any]:
        return psycopg.connect(self._conninfo)

    def add(self, name: str, role: Role) -> str:
        """Create a user and return their API key. Only its hash is kept."""
        key = f"askk_{secrets.token_urlsafe(32)}"
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO users (name, role, key_hash) VALUES (%s, %s, %s)",
                    [name, role, _hash(key)],
                )
        except psycopg.errors.UniqueViolation as exc:
            raise UserExistsError(f"There is already a user named {name}.") from exc
        return key

    def disable(self, name: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute("UPDATE users SET is_active = false WHERE name = %s", [name])
            return cursor.rowcount == 1

    def find(self, key: str) -> User | None:
        """The active user this key belongs to."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT name, role FROM users WHERE key_hash = %s AND is_active", [_hash(key)]
            ).fetchone()
        return User(name=row[0], role=row[1]) if row else None
