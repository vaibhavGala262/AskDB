"""Question in, checked SQL out of the model, bounded result back."""

from importlib import resources

from pydantic import BaseModel

from askkdb.config import DbRole, Settings
from askkdb.db.connection import connect
from askkdb.db.executor import QueryResult, check_cost, run_query
from askkdb.db.introspect import read_schema, render_schema
from askkdb.llm.base import LLMClient, Message, Usage
from askkdb.llm.structured import complete_structured
from askkdb.proposal import Param, SQLProposal, bind
from askkdb.safety.policy import Kind, PolicyViolationError, review
from askkdb.safety.question import clean_question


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
    question = clean_question(question)
    # The connection is closed before the model call, which can take seconds.
    with connect(settings, DbRole.READER) as conn:
        tables = read_schema(conn)
    system = load_prompt("generate_sql").format(
        today=settings.reference_date.isoformat(), schema=render_schema(tables)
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

    verdict = review(proposal.sql, tables)
    if verdict.kind is Kind.WRITE:
        raise PolicyViolationError("Changing data needs approval, which is not available yet.")
    statement, values = bind(verdict.sql, proposal.params)
    with connect(settings, DbRole.READER) as conn:
        check_cost(conn, statement, values, settings.max_plan_cost)
        result = run_query(conn, statement, values, settings)

    attempts = f", {reply.attempts} attempts" if reply.attempts > 1 else ""
    return Answer(
        question=question,
        sql=verdict.sql,
        params=proposal.params,
        result=result,
        usage=reply.usage,
        parse=f"{reply.rung}{attempts}",
    )
