"""Find filters on words that the data does not contain.

`country = 'UK'` is valid SQL. When the data says "United Kingdom" it returns nothing, no
error is raised, and "0 customers" looks like an answer. The model cannot be relied on to
notice, so the statement is checked instead.
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import sqlglot
from pydantic import BaseModel
from sqlglot import exp

from askkdb.config import Settings
from askkdb.db.introspect import Table
from askkdb.lookups import MAX_VALUE_LENGTH, TEXT_TYPES, Finding, Lookup, look_up
from askkdb.proposal import Param

_COMPARISONS = (exp.EQ, exp.NEQ, exp.In, exp.Like, exp.ILike)
_IGNORES_CASE = (exp.Lower, exp.Upper)
# What may surround a plain value. Anything else is computed, so it cannot be checked here.
_AROUND_VALUES = (
    exp.Any,
    exp.Array,
    exp.Cast,
    exp.DataType,
    exp.Literal,
    exp.Paren,
    exp.Placeholder,
    exp.Tuple,
    *_IGNORES_CASE,
)


class TextFilter(BaseModel):
    """One word that a text column is compared with."""

    table: str
    column: str
    value: str
    pattern: bool = False
    ignores_case: bool = False

    def __str__(self) -> str:
        return f"no {self.table}.{self.column} is '{self.value}'"

    def matches(self, stored: str) -> bool:
        flags = re.DOTALL | (re.IGNORECASE if self.ignores_case else 0)
        wanted = re.escape(self.value)
        if self.pattern:
            wanted = wanted.replace("%", ".*").replace("_", ".")
        return re.fullmatch(wanted, stored, flags) is not None


def _owner(column: exp.Column, sources: Mapping[str, set[str]], tables: Mapping[str, Table]) -> str:
    """The table a text column belongs to, or "" if that is not certain."""
    names = sources.get(column.table, set()) if column.table else set().union(*sources.values())
    owners = [
        name
        for name in names
        if name in tables
        and any(
            c.name == column.name and c.type.startswith(TEXT_TYPES) for c in tables[name].columns
        )
    ]
    return owners[0] if len(owners) == 1 else ""


def _values(nodes: Sequence[exp.Expression], params: Mapping[str, object]) -> Iterator[str]:
    parts = [part for node in nodes for part in node.walk()]
    if not all(isinstance(part, _AROUND_VALUES) for part in parts):
        return
    for part in parts:
        value = params.get(part.name) if isinstance(part, exp.Placeholder) else None
        if isinstance(part, exp.Literal) and part.is_string:
            value = part.name
        if isinstance(value, str):
            yield value


def text_filters(
    sql: str, params: Sequence[Param], tables: Mapping[str, Table]
) -> list[TextFilter]:
    """Every comparison of a text column with a plain value."""
    tree = sqlglot.parse_one(sql, read="postgres")
    parts = {cte.alias for cte in tree.find_all(exp.CTE)}
    sources: dict[str, set[str]] = {}
    for table in tree.find_all(exp.Table):
        if table.name not in parts:
            sources.setdefault(table.alias_or_name, set()).add(table.name)
    given = {p.name: p.value for p in params}
    found: list[TextFilter] = []
    for node in tree.find_all(*_COMPARISONS):
        if isinstance(node.parent, exp.Update):
            continue  # SET status = 'x' stores a value, it does not look for one.
        sides = (
            [node.this, *node.expressions] if isinstance(node, exp.In) else node.iter_expressions()
        )
        columns: list[Any] = []
        others: list[Any] = []
        for side in sides:
            inner = side.this if isinstance(side, _IGNORES_CASE) else side
            (columns if isinstance(inner, exp.Column) else others).append(side)
        if len(columns) != 1:
            continue
        side = columns[0]
        column = side if isinstance(side, exp.Column) else side.this
        if owner := _owner(column, sources, tables):
            found += [
                TextFilter(
                    table=owner,
                    column=column.name,
                    value=value,
                    pattern=isinstance(node, exp.Like | exp.ILike),
                    ignores_case=isinstance(node, exp.ILike) or side is not column,
                )
                for value in _values(others, given)
                if len(value) < MAX_VALUE_LENGTH
            ]
    return found


def find_unmatched(
    sql: str, params: Sequence[Param], settings: Settings, tables: Mapping[str, Table]
) -> list[tuple[TextFilter, Finding]]:
    """Filters that match no stored value, each with the values that are stored.

    Columns with many different values, such as names, are left alone: listing them would
    be long and private, and "nobody has that name" is often the right answer.
    """
    unmatched = []
    for wanted in text_filters(sql, params, tables):
        lookup = Lookup(tool="sample_values", table=wanted.table, column=wanted.column)
        stored = look_up(lookup, settings, tables, {})
        if isinstance(stored.result, list) and not any(map(wanted.matches, stored.result)):
            unmatched.append((wanted, stored))
    return unmatched
