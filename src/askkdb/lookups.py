"""Facts the model can ask for before it writes SQL.

A lookup is part of the model's structured reply, not a provider's tool-calling feature.
One protocol then works with every provider, and it goes through the same validation.
Lookups only read, and only what the reader login may see.
"""

from collections import deque
from collections.abc import Mapping
from typing import Literal

from psycopg import sql
from pydantic import BaseModel, Field

from askkdb.config import DbRole, Settings
from askkdb.db.connection import connect
from askkdb.db.executor import QueryError, check_cost, run_query
from askkdb.db.introspect import SCHEMA, Table

_MAX_VALUES = 30
_MAX_VALUE_LENGTH = 60
_TEXT_TYPES = ("text", "character", "varchar")


class Lookup(BaseModel):
    tool: Literal["describe_table", "find_join_path", "sample_values"]
    table: str
    column: str | None = Field(default=None, description="For sample_values only.")
    other_table: str | None = Field(default=None, description="For find_join_path only.")

    def __str__(self) -> str:
        rest = [x for x in (self.column, self.other_table) if x]
        return f"{self.tool}({', '.join([self.table, *rest])})"


class Finding(BaseModel):
    lookup: str
    result: str | list[str]


def _join_path(start: str, goal: str, tables: Mapping[str, Table]) -> str:
    """The shortest chain of foreign keys between two tables."""
    links: dict[str, list[tuple[str, str]]] = {name: [] for name in tables}
    for name, table in tables.items():
        for key in table.foreign_keys:
            if key.ref_table in tables:
                on = f"{name}.{key.column} = {key.ref_table}.{key.ref_column}"
                links[name].append((key.ref_table, on))
                links[key.ref_table].append((name, on))
    paths = deque([(start, start)])
    seen = {start}
    while paths:
        here, path = paths.popleft()
        if here == goal:
            return path
        for there, on in links[here]:
            if there not in seen:
                seen.add(there)
                paths.append((there, f"{path} JOIN {there} ON {on}"))
    return f"No foreign keys connect {start} and {goal}."


def _sample(settings: Settings, table: Table, column: str) -> str | list[str]:
    known = {c.name: c for c in table.columns}
    if column not in known:
        return f"{table.name} has no column {column}."
    if not known[column].type.startswith(_TEXT_TYPES):
        return f"{column} is {known[column].type}; only text columns can be sampled."
    query = sql.SQL("SELECT DISTINCT {c} FROM {t} WHERE {c} IS NOT NULL ORDER BY 1 LIMIT {n}")
    try:
        with connect(settings, DbRole.READER) as conn:
            text = query.format(
                c=sql.Identifier(column),
                t=sql.Identifier(SCHEMA, table.name),
                n=sql.Literal(_MAX_VALUES + 1),
            ).as_string(conn)
            check_cost(conn, text, None, settings.max_plan_cost)
            rows = run_query(conn, text, None, settings).rows
    except QueryError as exc:
        return str(exc)
    if len(rows) > _MAX_VALUES:
        # Names and other free text stay out of the prompt: private, and no use there.
        return f"{column} has more than {_MAX_VALUES} different values. Search it with ILIKE."
    return [str(value)[:_MAX_VALUE_LENGTH] for (value,) in rows]


def look_up(
    lookup: Lookup,
    settings: Settings,
    tables: Mapping[str, Table],
    datasets: Mapping[str, Table],
) -> Finding:
    """Run one lookup. A mistake becomes the result, so the model can correct itself."""

    def run() -> str | list[str]:
        everything = {**tables, **datasets}
        if lookup.table not in everything:
            return f"There is no table named {lookup.table}."
        if lookup.tool == "describe_table":
            return everything[lookup.table].render()
        if lookup.table in datasets:
            return f"{lookup.table} is a dataset; use describe_table for it."
        if lookup.tool == "find_join_path":
            if lookup.other_table is None or lookup.other_table not in tables:
                return f"There is no table named {lookup.other_table}."
            return _join_path(lookup.table, lookup.other_table, tables)
        return _sample(settings, tables[lookup.table], lookup.column or "")

    return Finding(lookup=str(lookup), result=run())
