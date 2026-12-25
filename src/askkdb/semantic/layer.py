"""Business definitions, enforced by code instead of requested in a prompt.

SQL can be valid and still answer the wrong question. Joining orders to refunds counts an
order twice when it was refunded twice, and nothing fails. So the risky part lives in a
dataset: the model refers to it by name, and `expand` inserts the tested SQL.

Database views would do the same job, but would need permission to create objects in the
business database.
"""

import re
from collections.abc import Iterable, Mapping
from functools import cached_property
from importlib import resources
from typing import Any

import psycopg
import sqlglot
import yaml
from pydantic import BaseModel, ConfigDict, Field
from sqlglot import exp

from askkdb.clarify import Clarification
from askkdb.db.introspect import Column, Table
from askkdb.safety.policy import Kind, PolicyViolationError, render_sql, review


def _any_of(words: Iterable[str]) -> str:
    """Longest first, so "gross revenue" is not read as "revenue"."""
    return "(?:" + "|".join(map(re.escape, sorted(words, key=len, reverse=True))) + ")"


class SemanticLayerError(Exception):
    """The definitions do not fit the database. Raised at startup, not mid-question."""


class Dataset(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    description: str
    sql: str


class Metric(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    meaning: str
    words: list[str] = Field(min_length=1)
    source: str
    expression: str
    time_column: str | None = None


class VagueTerm(BaseModel):
    """A description such as "best customers" that people mean in different ways."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    describing: list[str] = Field(min_length=1)
    about: list[str] = Field(min_length=1)
    question: str
    options: list[str]
    settled_by: list[str]

    @cached_property
    def clarification(self) -> Clarification:
        return Clarification(question=self.question, options=self.options)

    @cached_property
    def _pattern(self) -> re.Pattern[str]:
        # Up to two words between, as in "best 2 customers" or "top five new customers",
        # but "best day for customers" is about the day.
        between = r"(?:(?!(?:for|of|in|to|from|with|and|at|on)\b)\w+\s+){0,2}"
        return re.compile(
            rf"\b{_any_of(self.describing)}\s+{between}{_any_of(self.about)}\b",
            re.IGNORECASE,
        )

    def is_open_in(self, text: str) -> bool:
        settled = re.search(rf"\b{_any_of(self.settled_by)}\b", text, re.IGNORECASE)
        return bool(self._pattern.search(text)) and not settled


class Definitions(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    datasets: dict[str, Dataset]
    metrics: dict[str, Metric]
    vague: list[VagueTerm] = []

    @cached_property
    def _word_pattern(self) -> tuple[re.Pattern[str], dict[str, str]]:
        owner = {word.lower(): name for name, m in self.metrics.items() for word in m.words}
        return re.compile(rf"\b({_any_of(owner)})\b", re.IGNORECASE), owner

    def mentioned(self, question: str) -> list[str]:
        """Metrics whose words appear in the question, in order."""
        pattern, owner = self._word_pattern
        found = [owner[match.lower()] for match in pattern.findall(question)]
        return list(dict.fromkeys(found))

    def unclear_in(self, text: str) -> Clarification | None:
        """What to ask about, if a known vague term is left open.

        Leans towards not asking. A term missed here can still be raised by the model,
        while a needless question cannot be taken back.
        """
        if self.mentioned(text):
            return None
        return next((term.clarification for term in self.vague if term.is_open_in(text)), None)


def load_definitions(name: str = "shop") -> Definitions:
    text = resources.files("askkdb.semantic").joinpath(f"{name}.yaml").read_text("utf-8")
    definitions = Definitions.model_validate(yaml.safe_load(text))
    words = [word.lower() for m in definitions.metrics.values() for word in m.words]
    repeated = {word for word in words if words.count(word) > 1}
    if repeated:
        raise SemanticLayerError(f"these words have two meanings: {', '.join(sorted(repeated))}")
    return definitions


class SemanticLayer:
    """Definitions that have been checked against a live database."""

    def __init__(
        self, definitions: Definitions, tables: Mapping[str, Table], datasets: dict[str, Table]
    ) -> None:
        self.definitions = definitions
        self.tables = dict(tables)
        self.datasets = datasets

    @classmethod
    def bind(
        cls,
        definitions: Definitions,
        tables: Mapping[str, Table],
        conn: psycopg.Connection[Any],
    ) -> "SemanticLayer":
        """Check every definition against the database, so a renamed column fails early."""
        datasets: dict[str, Table] = {}
        for name, dataset in definitions.datasets.items():
            if name in tables:
                raise SemanticLayerError(f"dataset {name} has the same name as a table")
            datasets[name] = Table(
                name=name,
                comment=dataset.description,
                columns=_columns(conn, name, dataset.sql, tables),
                primary_key=(),
            )
        layer = cls(definitions, tables, datasets)
        for name, metric in definitions.metrics.items():
            layer._check(conn, name, f"SELECT {metric.expression} FROM {metric.source}")
            if metric.time_column:
                layer._check(conn, name, f"SELECT {metric.time_column} FROM {metric.source}")
        return layer

    def _check(self, conn: psycopg.Connection[Any], name: str, sql: str) -> None:
        try:
            verdict = review(sql, self.queryable)
            _columns(conn, name, self.expand(verdict.sql, verdict.tables), self.tables)
        except PolicyViolationError as exc:
            raise SemanticLayerError(f"metric {name} is not valid: {exc}") from exc

    @property
    def queryable(self) -> dict[str, Table]:
        """Everything a SELECT may name."""
        return {**self.tables, **self.datasets}

    def expand(self, sql: str, used: tuple[str, ...]) -> str:
        """Insert the SQL of every dataset the statement uses."""
        names = [name for name in used if name in self.datasets]
        if not names:
            return sql
        tree = sqlglot.parse_one(sql, read="postgres")
        assert isinstance(tree, exp.Query)
        existing = tree.args.get("with_")
        written = list(existing.expressions) if existing else []
        ours = [
            exp.CTE(
                this=sqlglot.parse_one(self.definitions.datasets[name].sql, read="postgres"),
                alias=exp.TableAlias(this=exp.to_identifier(name)),
            )
            for name in names
        ]
        recursive = bool(existing and existing.args.get("recursive"))
        # Ours come first: the statement's own WITH parts may refer to them.
        tree.set("with_", exp.With(expressions=ours + written, recursive=recursive))
        return review(render_sql(tree), self.tables).sql

    def render(self) -> str:
        """The definitions as prompt text."""
        lines = []
        for name, metric in self.definitions.metrics.items():
            when = f", dated by {metric.time_column}" if metric.time_column else ""
            lines.append(
                f"- {name} (also: {', '.join(metric.words)}): {metric.meaning} "
                f"Use {metric.expression} from {metric.source}{when}."
            )
        return "\n".join(lines)

    def interpretation(self, question: str, used: tuple[str, ...]) -> list[str]:
        """How the business words in a question were read. Built from facts, not by a model."""
        notes = []
        for name in self.definitions.mentioned(question):
            metric = self.definitions.metrics[name]
            label = name.replace("_", " ").capitalize()
            if metric.source in used:
                notes.append(f"{label}: {metric.meaning}")
            else:
                notes.append(
                    f"Check this: the question mentions {label.lower()}, but the query does not "
                    f"use its standard definition ({metric.meaning})"
                )
        return notes

    def inherited(self, questions: list[str], used: tuple[str, ...], sql: str) -> list[str]:
        """The same for a follow-up that names no measure: what it kept from before."""
        for question in reversed(questions):
            if names := self.definitions.mentioned(question):
                metrics = {name: self.definitions.metrics[name] for name in names}
                return [
                    f"{name.replace('_', ' ').capitalize()}: {metric.meaning}"
                    for name, metric in metrics.items()
                    if metric.source in used and _names(metric.expression) <= _names(sql)
                ]
        return []


def _names(sql: str) -> set[str]:
    return {c.name for c in sqlglot.parse_one(sql, read="postgres").find_all(exp.Column)}


def _columns(
    conn: psycopg.Connection[Any], name: str, sql: str, tables: Mapping[str, Table]
) -> tuple[Column, ...]:
    """The columns a query returns, found by running it for zero rows."""
    try:
        verdict = review(sql, tables)
        if verdict.kind is not Kind.READ:
            raise SemanticLayerError(f"{name} must be a SELECT")
        cursor = conn.execute(f"SELECT * FROM ({verdict.sql}) AS q LIMIT 0".encode())
    except (PolicyViolationError, psycopg.Error) as exc:
        raise SemanticLayerError(f"{name} does not fit the database: {exc}") from exc
    return tuple(
        Column(name=c.name, type=c.type_display, nullable=False, comment=None)
        for c in cursor.description or []
    )
