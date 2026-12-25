"""Preview a data change, then apply it only if it still does what was approved.

Approving a statement is not the same as approving its effects: between the preview and
the approval, other people change the data. So the preview records exactly which rows
would be touched and what they contained. Applying repeats that measurement inside the
final transaction and stops if anything differs.

Both run at REPEATABLE READ, where every statement in the transaction sees one snapshot.
Row locks alone would not be enough, because they cannot lock a matching row that
somebody inserts a moment later.
"""

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql
from pydantic import BaseModel

from askkdb.config import DbRole, Settings
from askkdb.db.connection import connect
from askkdb.db.executor import QueryError, readable
from askkdb.db.introspect import SCHEMA, Table
from askkdb.proposal import Param, bind
from askkdb.safety.policy import Kind, Verdict

Conn = psycopg.Connection[Any]
_FK_ACTIONS = {"c": "deleted", "n": "changed", "d": "changed"}


class WriteRefusedError(QueryError):
    """The change cannot be made safely. The message is safe to show."""


class StaleApprovalError(QueryError):
    """The data changed since the preview, so the approval no longer applies."""


class TouchedRows(BaseModel):
    """Rows of one table, each as (primary key, hash of its contents before the change)."""

    table: str
    action: str  # "added", "changed" or "deleted"
    rows: list[tuple[str, str]]


class Effects(BaseModel):
    direct: TouchedRows
    knock_on: list[TouchedRows] = []  # caused by foreign keys, not by the statement itself

    def fingerprint(self) -> str:
        direct = self.direct
        if direct.action == "added":
            # New keys come from a sequence that moves on every attempt, so an added
            # row is identified by its contents only.
            direct = direct.model_copy(update={"rows": [("", h) for _, h in direct.rows]})
        parts = [direct, *self.knock_on]
        canonical = [[p.table, p.action, sorted(p.rows)] for p in parts]
        return hashlib.sha256(json.dumps(canonical).encode()).hexdigest()


class _ForeignKeyIn(BaseModel):
    child: str
    column: str
    action: str


def _incoming_keys(conn: Conn, table: str) -> list[_ForeignKeyIn]:
    """Foreign keys that would change other tables when a row here is deleted."""
    rows = conn.execute(
        """SELECT c.relname, a.attname, k.confdeltype::text
           FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
           JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = k.conkey[1]
           WHERE k.contype = 'f' AND k.confrelid = %s::regclass
             AND k.confdeltype IN ('c', 'n', 'd')
           ORDER BY 1, 2""",
        [f"{SCHEMA}.{table}"],
    )
    return [_ForeignKeyIn(child=c, column=a, action=_FK_ACTIONS[d]) for c, a, d in rows]


def _refuse_triggers(conn: Conn, table: str) -> None:
    row = conn.execute(
        "SELECT tgname FROM pg_trigger WHERE tgrelid = %s::regclass AND NOT tgisinternal LIMIT 1",
        [f"{SCHEMA}.{table}"],
    ).fetchone()
    if row:
        raise WriteRefusedError(
            f"{table} has a trigger ({row[0]}) whose effects cannot be previewed."
        )


def _key(table: Table) -> str:
    if len(table.primary_key) != 1:
        raise WriteRefusedError(f"{table.name} needs a single-column primary key to be changed.")
    return table.primary_key[0]


def _content_hash(table: Table) -> sql.Composed:
    """Hash of the readable columns.

    Contents, not xmin: a version number would also change when a row is rewritten
    with identical values.
    """
    columns = sql.SQL(", ").join(sql.Identifier(c.name) for c in table.columns)
    return sql.SQL("md5(ROW({})::text)").format(columns)


def _snapshot(conn: Conn, table: Table, action: str, column: str, values: list[str]) -> TouchedRows:
    rows = conn.execute(
        sql.SQL("SELECT {}::text, {} FROM {} WHERE {}::text = ANY(%s) ORDER BY 1").format(
            sql.Identifier(_key(table)),
            _content_hash(table),
            sql.Identifier(SCHEMA, table.name),
            sql.Identifier(column),
        ),
        [values],
    ).fetchall()
    return TouchedRows(table=table.name, action=action, rows=rows)


class WritePlan(BaseModel):
    """A checked statement, with RETURNING added so its real effects can be read back."""

    statement: str
    values: dict[str, Any] | None
    action: str
    target: str

    @classmethod
    def build(cls, verdict: Verdict, params: list[Param], tables: dict[str, Table]) -> "WritePlan":
        assert verdict.kind is Kind.WRITE
        assert verdict.target is not None
        table = tables[verdict.target]
        key = _key(table)
        if key in verdict.assigned_columns:
            raise WriteRefusedError("Changing a primary key is not supported.")
        if verdict.action == "added":
            content = sql.SQL("md5(ROW({})::text)").format(
                sql.SQL(", ").join(sql.Identifier(c.name) for c in table.columns if c.name != key)
            )
        else:
            content = sql.Composed([sql.SQL("''")])
        returning = sql.SQL(" RETURNING {}::text, {}").format(
            sql.Identifier(verdict.target_alias or table.name, key), content
        )
        statement, values = bind(verdict.sql + returning.as_string(), params)
        return cls(statement=statement, values=values, action=verdict.action, target=table.name)

    def run(self, conn: Conn) -> list[tuple[str, str]]:
        return sorted(conn.execute(self.statement.encode(), self.values).fetchall())


def _measure(conn: Conn, plan: WritePlan, tables: dict[str, Table], limit: int) -> Effects:
    """Run the change, note what it touched, undo it, and read what was there before."""
    with conn.transaction(force_rollback=True):
        touched = plan.run(conn)
    if len(touched) > limit:
        raise WriteRefusedError(
            f"This would change {len(touched):,} rows. The limit is {limit}, so please "
            "narrow it down."
        )
    if plan.action == "added":
        return Effects(direct=TouchedRows(table=plan.target, action="added", rows=touched))

    keys = [key for key, _ in touched]
    target = tables[plan.target]
    effects = Effects(direct=_snapshot(conn, target, plan.action, _key(target), keys))
    if plan.action != "deleted":
        return effects
    # Follow the foreign keys: a deleted customer takes its subscriptions with it.
    queue = [(plan.target, keys)]
    while queue:
        parent, parent_keys = queue.pop()
        for link in _incoming_keys(conn, parent):
            _refuse_triggers(conn, link.child)
            child = _snapshot(conn, tables[link.child], link.action, link.column, parent_keys)
            if not child.rows:
                continue
            effects.knock_on.append(child)
            if sum(len(t.rows) for t in effects.knock_on) > limit * 10:
                raise WriteRefusedError("Deleting these rows would affect too many others.")
            if link.action == "deleted":
                queue.append((link.child, [key for key, _ in child.rows]))
    return effects


@contextmanager
def _writer(settings: Settings) -> Iterator[Conn]:
    try:
        with connect(settings, DbRole.WRITER) as conn:
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            yield conn
    except (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected) as exc:
        raise StaleApprovalError(
            "Someone else was changing the same rows. Nothing was changed."
        ) from exc
    except psycopg.errors.LockNotAvailable as exc:
        raise QueryError("The rows are in use right now. Nothing was changed.") from exc
    except psycopg.Error as exc:
        raise readable(exc) from exc


def preview(settings: Settings, plan: WritePlan, tables: dict[str, Table]) -> Effects:
    """What the change would do right now. Changes nothing."""
    with _writer(settings) as conn:
        _refuse_triggers(conn, plan.target)
        effects = _measure(conn, plan, tables, settings.max_write_rows)
        conn.rollback()
    return effects


def find_receipt(settings: Settings, approval_id: UUID) -> int | None:
    """How many rows this approval changed, or None if it was never applied."""
    with _writer(settings) as conn:
        row = conn.execute(
            "SELECT row_count FROM askkdb.write_receipts WHERE approval_id = %s", [approval_id]
        ).fetchone()
    return row[0] if row else None


def apply(
    settings: Settings,
    plan: WritePlan,
    tables: dict[str, Table],
    *,
    approval_id: UUID,
    actor: str,
    approved: Effects,
) -> int:
    """Apply an approved change at most once. Returns the number of rows changed.

    The receipt and the change commit together. If the process dies right after the
    commit, the next attempt hits the receipt's primary key and changes nothing.
    """
    try:
        with _writer(settings) as conn:
            count = len(approved.direct.rows)
            try:
                conn.execute(
                    "INSERT INTO askkdb.write_receipts (approval_id, actor, row_count)"
                    " VALUES (%s, %s, %s)",
                    [approval_id, actor, count],
                )
            except psycopg.errors.UniqueViolation:
                conn.rollback()
                raise _AlreadyAppliedError from None
            _refuse_triggers(conn, plan.target)
            now = _measure(conn, plan, tables, settings.max_write_rows)
            if now.fingerprint() != approved.fingerprint():
                raise StaleApprovalError(
                    "The affected rows changed after the preview. Nothing was changed; "
                    "ask again to see the current effect."
                )
            if len(plan.run(conn)) != count:
                raise StaleApprovalError("The change did not match its preview. It was undone.")
            return count
    except _AlreadyAppliedError:
        return find_receipt(settings, approval_id) or 0


class _AlreadyAppliedError(Exception):
    pass
