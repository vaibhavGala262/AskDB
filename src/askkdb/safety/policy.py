"""Decide what a generated statement is allowed to do.

The model proposes, this module authorises, PostgreSQL enforces. It works from the
parsed syntax tree and allows only what is listed. PostgreSQL permissions are the
backstop for anything it misses.
"""

from collections.abc import Mapping
from enum import StrEnum

import sqlglot
from pydantic import BaseModel, ConfigDict
from sqlglot import exp
from sqlglot.errors import SqlglotError

from askkdb.db.introspect import SCHEMA, Table

# Bump when a rule changes: approvals record which rules they were given under.
POLICY_VERSION = 3

# Names as sqlglot reports them, which are not always the PostgreSQL names.
ALLOWED_FUNCTIONS = frozenset(
    # Aggregates
    "count sum avg min max stddev stddev_samp stddev_pop variance variance_pop corr mode "
    "percentile_cont percentile_disc logical_and logical_or group_concat array_agg "
    # Numbers
    "round ceil floor trunc abs sqrt power sign ln exp greatest least width_bucket "
    # NULLs, conditions, types
    "coalesce nullif case if cast exists array and or xor "
    # Dates
    "timestamp_trunc extract age time_to_str str_to_date str_to_time unix_to_time "
    "date_from_parts make_interval current_timestamp current_date justify_days date_bin "
    # Text. No repeat or lpad: they build huge values from nothing.
    "lower upper initcap length trim substring left right replace concat concat_ws "
    "split_part str_position starts_with regexp_like regexp_i_like regexp_replace "
    # Windows
    "row_number rank dense_rank ntile percent_rank cume_dist lag lead first_value "
    "last_value nth_value "
    # Rows from nothing. Useful for calendars; the cost and time limits bound it.
    "exploding_generate_series generate_series explode unnest".split()
)

_WRITES = (exp.Insert, exp.Update, exp.Delete)
_ACTIONS: dict[type[exp.Expr], str] = {
    exp.Insert: "added",
    exp.Update: "changed",
    exp.Delete: "deleted",
}
_NEVER_NESTED = (
    exp.DML,
    exp.DDL,
    *_WRITES,
    exp.Drop,
    exp.Alter,
    exp.Command,
    exp.Copy,
    exp.Set,
    exp.Transaction,
)


class Kind(StrEnum):
    READ = "read"
    WRITE = "write"


class PolicyViolationError(Exception):
    """The statement is not allowed. The message is safe to show.

    `fixable` marks slips worth sending back to the model, like an unknown table.
    Attempts to do something forbidden are not fixable.
    """

    def __init__(self, reason: str, *, fixable: bool = False) -> None:
        super().__init__(reason)
        self.fixable = fixable


class Verdict(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: Kind
    # Regenerated from the tree that was checked. Running this, and not the model's
    # text, means a quirk our parser reads differently from PostgreSQL cannot slip by.
    sql: str
    tables: tuple[str, ...]
    # Set for writes only.
    action: str = ""  # "added", "changed" or "deleted"
    target: str | None = None
    target_alias: str | None = None
    assigned_columns: tuple[str, ...] = ()


def _parse(sql: str) -> exp.Expr:
    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except SqlglotError as exc:
        raise PolicyViolationError("The SQL could not be parsed.", fixable=True) from exc
    if len(statements) != 1:
        raise PolicyViolationError("Only one statement may run at a time.")
    return statements[0]


def _classify(tree: exp.Expr) -> Kind:
    if isinstance(tree, _WRITES):
        kind = Kind.WRITE
    elif isinstance(tree, exp.Select | exp.SetOperation | exp.Subquery | exp.Values):
        kind = Kind.READ
    else:
        raise PolicyViolationError("Only SELECT, INSERT, UPDATE and DELETE are supported.")

    for node in tree.walk():
        # A DELETE inside WITH still looks like a SELECT from the outside.
        if node is not tree and isinstance(node, _NEVER_NESTED):
            raise PolicyViolationError("A statement may not contain another data change.")
        if isinstance(node, exp.Into):
            raise PolicyViolationError("SELECT INTO creates a table and is not allowed.")
        if isinstance(node, exp.Lock):
            raise PolicyViolationError("Row locks are not allowed in a query.", fixable=True)
    if kind is Kind.WRITE:
        for part in (exp.With, exp.OnConflict, exp.Returning):
            if tree.find(part):
                raise PolicyViolationError(
                    "Data changes must be a plain statement, without WITH, ON CONFLICT "
                    "or RETURNING.",
                    fixable=True,
                )
    return kind


def _check_functions(tree: exp.Expr) -> None:
    for func in tree.find_all(exp.Func):
        anonymous = isinstance(func, exp.Anonymous | exp.AnonymousAggFunc)
        name = (func.name if anonymous else func.sql_name()).lower()
        if name not in ALLOWED_FUNCTIONS:
            raise PolicyViolationError(f"The function {name} is not allowed.", fixable=True)


def _check_tables(tree: exp.Expr, tables: Mapping[str, Table]) -> tuple[str, ...]:
    ctes = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
    if shadowed := ctes & tables.keys():
        # Otherwise a query could quietly replace what "orders" or a dataset means.
        raise PolicyViolationError(
            f"A WITH query may not reuse the name {min(shadowed)}.", fixable=True
        )
    used: set[str] = set()
    for node in tree.find_all(exp.Table):
        if isinstance(node.this, exp.Func):
            continue  # A function in FROM, already checked as a function.
        name, schema = node.name.lower(), node.db.lower()
        # pg_* resolves to the system catalog even without a schema, so it is refused
        # by name, including as the name of a CTE.
        if name.startswith("pg_") or schema not in ("", SCHEMA) or node.catalog:
            raise PolicyViolationError(f"The table {node.name} is not available.", fixable=True)
        if name in tables:
            used.add(name)
        elif schema or name not in ctes:
            raise PolicyViolationError(f"There is no table named {node.name}.", fixable=True)
    return tuple(sorted(used))


def _check_private_columns(
    tree: exp.Expr, used: tuple[str, ...], tables: Mapping[str, Table]
) -> None:
    private = {column for name in used for column in tables[name].private_columns}
    if not private:
        return
    for identifier in tree.find_all(exp.Identifier):
        if identifier.name.lower() in private:
            raise PolicyViolationError(f"The column {identifier.name} is private.")
    for star in tree.find_all(exp.Star):
        if isinstance(star.parent, exp.Count):
            continue
        select = star.find_ancestor(exp.Select)
        for node in select.find_all(exp.Table) if select else ():
            table = tables.get(node.name.lower())
            if table and table.private_columns and node.parent_select is select:
                raise PolicyViolationError(
                    f"{table.name} has private columns, so list the columns you need "
                    "instead of using *.",
                    fixable=True,
                )


def render_sql(tree: exp.Expr) -> str:
    """SQL text with :name placeholders kept and comments dropped."""
    named = tree.transform(lambda n: exp.var(f":{n.name}") if isinstance(n, exp.Placeholder) else n)
    return named.sql(dialect="postgres", comments=False)


def review(sql: str, tables: Mapping[str, Table]) -> Verdict:
    """Return what the statement does, or raise PolicyViolationError."""
    tree = _parse(sql)
    kind = _classify(tree)
    _check_functions(tree)
    used = _check_tables(tree, tables)
    _check_private_columns(tree, used, tables)
    verdict = Verdict(kind=kind, sql=render_sql(tree), tables=used)
    if kind is Kind.READ:
        return verdict

    table = tree.this.find(exp.Table)
    if table is None or table.name.lower() not in tables:
        raise PolicyViolationError("The table to change could not be identified.")
    assignments = tree.expressions if isinstance(tree, exp.Update) else []
    return verdict.model_copy(
        update={
            "action": _ACTIONS[type(tree)],
            "target": table.name.lower(),
            "target_alias": table.alias or None,
            "assigned_columns": tuple(a.this.name.lower() for a in assignments),
        }
    )
