"""v1: the simplest thing that could work.

Question in, SQL text out of the model, straight into the database. It is wrong
in several ways on purpose; tests/stories records how, and later versions fix them.
"""

from importlib import resources

from pydantic import BaseModel

from askkdb.config import DbRole, Settings
from askkdb.db.connection import connect
from askkdb.db.executor import QueryResult, execute
from askkdb.db.introspect import read_schema, render_schema
from askkdb.llm.base import LLMClient, LLMRequest, Message, Usage


class Answer(BaseModel):
    question: str
    sql: str
    result: QueryResult
    usage: Usage


def load_prompt(name: str) -> str:
    return resources.files("askkdb.prompts").joinpath(f"{name}.md").read_text("utf-8")


def ask(question: str, llm: LLMClient, settings: Settings) -> Answer:
    with connect(settings, DbRole.OWNER) as conn:
        system = load_prompt("generate_sql").format(
            today=settings.reference_date.isoformat(), schema=render_schema(read_schema(conn))
        )
        response = llm.complete(
            LLMRequest(
                messages=[
                    Message(role="system", content=system),
                    Message(role="user", content=question),
                ],
                purpose="generate_sql",
            )
        )
        sql = response.text.strip()
        result = execute(conn, sql, max_rows=settings.max_rows)
    return Answer(question=question, sql=sql, result=result, usage=response.usage)
