"""What the model is allowed to say: SQL with its values kept separate."""

from itertools import pairwise
from typing import Self

import sqlglot
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlglot.errors import SqlglotError
from sqlglot.tokenizer_core import Token, TokenType

from askkdb.clarify import Clarification

ParamValue = str | int | float | bool | None


class Param(BaseModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    value: ParamValue


def _placeholders(sql: str) -> list[tuple[Token, Token]]:
    """Each (colon, name) pair written as :name. Casts (::) and strings are not matched."""
    try:
        tokens = sqlglot.tokenize(sql, read="postgres")
    except SqlglotError as exc:
        raise ValueError("the SQL could not be read") from exc
    return [
        (colon, name)
        for colon, name in pairwise(tokens)
        if colon.token_type is TokenType.COLON
        and name.start == colon.end + 1
        and name.text.isidentifier()
    ]


class SQLProposal(BaseModel):
    """A query the model suggests. Nothing here has been authorised to run."""

    sql: str | None = Field(
        description="One PostgreSQL statement, with values written as :name placeholders."
    )
    params: list[Param] = Field(description="A value for every :name placeholder.")
    cannot_answer: str | None = Field(
        description="If this schema cannot answer the question, a short reason. Otherwise null."
    )
    unclear: Clarification | None = Field(
        default=None,
        description="If the question has readings that would give different answers, "
        "what to ask the user. Otherwise null.",
    )

    @field_validator("sql", "cannot_answer")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        given = [x for x in (self.sql, self.cannot_answer, self.unclear) if x is not None]
        if len(given) != 1:
            raise ValueError("give exactly one of sql, cannot_answer and unclear")
        names = [p.name for p in self.params]
        if len(names) != len(set(names)):
            raise ValueError("a parameter is defined twice")
        if self.sql:
            missing = {name.text for _, name in _placeholders(self.sql)} - set(names)
            if missing:
                raise ValueError(f"no value given for: {', '.join(sorted(missing))}")
        return self


def bind(sql: str, params: list[Param]) -> tuple[str, dict[str, ParamValue] | None]:
    """Convert :name placeholders to the driver's form.

    Returns None for the values when there are none, so the driver leaves % alone.
    """
    values = {p.name: p.value for p in params}
    used: dict[str, ParamValue] = {}
    out: list[str] = []
    position = 0
    for colon, name in _placeholders(sql):
        if name.text not in values:
            raise ValueError(f"no value given for: {name.text}")
        out += [sql[position : colon.start].replace("%", "%%"), f"%({name.text})s"]
        used[name.text] = values[name.text]
        position = name.end + 1
    if not used:
        return sql, None
    out.append(sql[position:].replace("%", "%%"))
    return "".join(out), used
