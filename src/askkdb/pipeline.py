"""Question in, validated proposal out of the model, result back from the database."""

from importlib import resources

from pydantic import BaseModel

from askkdb.config import DbRole, Settings
from askkdb.db.connection import connect
from askkdb.db.executor import QueryResult, execute
from askkdb.db.introspect import read_schema, render_schema
from askkdb.llm.base import LLMClient, Message, Usage
from askkdb.llm.structured import complete_structured
from askkdb.proposal import Param, SQLProposal, bind


class UnanswerableError(Exception):
    """The model says this database does not hold the answer."""


class Answer(BaseModel):
    question: str
    sql: str
    params: list[Param]
    result: QueryResult
    usage: Usage
    parse: str  # how the reply was read, e.g. "direct" or "extracted, 2 attempts"


def load_prompt(name: str) -> str:
    return resources.files("askkdb.prompts").joinpath(f"{name}.md").read_text("utf-8")


def ask(
    question: str, llm: LLMClient, settings: Settings, *, fallback: LLMClient | None = None
) -> Answer:
    with connect(settings, DbRole.OWNER) as conn:
        system = load_prompt("generate_sql").format(
            today=settings.reference_date.isoformat(), schema=render_schema(read_schema(conn))
        )
        reply = complete_structured(
            llm,
            [Message(role="system", content=system), Message(role="user", content=question)],
            SQLProposal,
            purpose="generate_sql",
            fallback=fallback,
        )
        proposal = reply.value
        if proposal.sql is None:
            raise UnanswerableError(proposal.cannot_answer)
        statement, values = bind(proposal.sql, proposal.params)
        result = execute(conn, statement, values, max_rows=settings.max_rows)
    attempts = f", {reply.attempts} attempts" if reply.attempts > 1 else ""
    return Answer(
        question=question,
        sql=proposal.sql,
        params=proposal.params,
        result=result,
        usage=reply.usage,
        parse=f"{reply.rung}{attempts}",
    )
