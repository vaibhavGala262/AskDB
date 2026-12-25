"""Read the live schema from the database catalog."""

import hashlib
from dataclasses import dataclass, field
from typing import Any

import psycopg

SCHEMA = "shop"


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    nullable: bool
    comment: str | None


@dataclass(frozen=True)
class ForeignKey:
    column: str
    ref_table: str
    ref_column: str


@dataclass(frozen=True)
class Table:
    name: str
    comment: str | None
    columns: tuple[Column, ...]
    primary_key: tuple[str, ...]
    foreign_keys: tuple[ForeignKey, ...] = ()
    checks: tuple[str, ...] = field(default=())
    # Columns the current login may not read. Never shown to the model.
    private_columns: tuple[str, ...] = ()

    def render(self) -> str:
        """Compact text for a prompt: cheaper than DDL, with the same facts."""
        lines = [f"TABLE {self.name}" + (f" -- {self.comment}" if self.comment else "")]
        refs = {fk.column: f"{fk.ref_table}.{fk.ref_column}" for fk in self.foreign_keys}
        for col in self.columns:
            parts = [f"  {col.name} {col.type}"]
            if col.name in self.primary_key:
                parts.append("PK")
            if col.name in refs:
                parts.append(f"-> {refs[col.name]}")
            if col.nullable:
                parts.append("NULL")
            if col.comment:
                parts.append(f"-- {col.comment}")
            lines.append(" ".join(parts))
        lines += [f"  {check}" for check in self.checks]
        return "\n".join(lines)


_COLUMNS = """
SELECT c.relname, obj_description(c.oid, 'pg_class'), a.attname,
       format_type(a.atttypid, a.atttypmod), NOT a.attnotnull, col_description(c.oid, a.attnum),
       has_column_privilege(c.oid, a.attnum, 'SELECT')
FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
WHERE c.relnamespace = %s::regnamespace AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped
ORDER BY c.relname, a.attnum
"""

# One row per constraint. All keys in this schema are single-column.
_CONSTRAINTS = """
SELECT c.relname, k.contype::text, pg_get_constraintdef(k.oid),
       ARRAY(SELECT attname::text FROM pg_attribute
             WHERE attrelid = k.conrelid AND attnum = ANY (k.conkey)),
       r.relname,
       (SELECT attname::text FROM pg_attribute
        WHERE attrelid = k.confrelid AND attnum = k.confkey[1])
FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid
LEFT JOIN pg_class r ON r.oid = k.confrelid
WHERE c.relnamespace = %s::regnamespace AND k.contype IN ('p', 'f', 'c')
ORDER BY c.relname, k.conname
"""


def read_schema(conn: psycopg.Connection[Any]) -> dict[str, Table]:
    columns: dict[str, list[Column]] = {}
    comments: dict[str, str | None] = {}
    private: dict[str, list[str]] = {}
    for table, comment, name, type_, nullable, note, readable in conn.execute(_COLUMNS, [SCHEMA]):
        comments[table] = comment
        if readable:
            columns.setdefault(table, []).append(Column(name, type_, nullable, note))
        else:
            private.setdefault(table, []).append(name)

    keys: dict[str, tuple[str, ...]] = {}
    foreign: dict[str, list[ForeignKey]] = {}
    checks: dict[str, list[str]] = {}
    for table, kind, definition, cols, ref, ref_col in conn.execute(_CONSTRAINTS, [SCHEMA]):
        if kind == "p":
            keys[table] = tuple(cols)
        elif kind == "f":
            foreign.setdefault(table, []).append(ForeignKey(cols[0], ref, ref_col))
        else:
            checks.setdefault(table, []).append(definition)

    return {
        name: Table(
            name=name,
            comment=comments[name],
            columns=tuple(cols),
            primary_key=keys.get(name, ()),
            foreign_keys=tuple(foreign.get(name, ())),
            checks=tuple(checks.get(name, ())),
            private_columns=tuple(private.get(name, ())),
        )
        for name, cols in columns.items()
    }


def render_schema(tables: dict[str, Table]) -> str:
    return "\n\n".join(table.render() for table in tables.values())


def render_index(tables: dict[str, Table]) -> str:
    """Table names only, for schemas too large to put in every prompt."""
    return "\n".join(f"TABLE {t.name}: {t.comment or 'no description'}" for t in tables.values())


def schema_fingerprint(tables: dict[str, Table]) -> str:
    """Changes whenever a table, column, type, key or permission changes."""
    description = repr(sorted(tables.items()))
    return hashlib.sha256(description.encode()).hexdigest()
