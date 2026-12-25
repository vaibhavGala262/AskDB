"""A stand-in model that knows a few questions.

It lets someone try the whole application without an API key, and lets a load test measure
our own code instead of a provider's rate limits. It is not an AI and does not pretend to be.
"""

import json
import re
import time

from askkdb.llm.base import LLMRequest, LLMResponse, Usage

_PERIOD = re.compile(
    r'"(?:last month|the month before)" is from (\S+) up to but not including (\S+)\.'
)
_LAST_SQL = re.compile(r'^{"earlier_questions".*$', re.MULTILINE)
_IN_PERIOD = (
    "completed_at >= CAST(:start AS timestamptz) AND completed_at < CAST(:until AS timestamptz)"
)
_BEST = (
    "SELECT c.full_name, {value} AS value FROM completed_order_values AS v "
    "JOIN customers AS c ON c.customer_id = v.customer_id WHERE v." + _IN_PERIOD + " "
    "GROUP BY c.customer_id, c.full_name ORDER BY value DESC LIMIT 2"
)
QUESTIONS = {
    "How many customers do we have?": "SELECT COUNT(*) AS customers FROM customers",
    "What was our revenue last month?": (
        "SELECT SUM(net_amount) AS net_revenue FROM completed_order_values WHERE " + _IN_PERIOD
    ),
    "Who were our best 2 customers last month?": _BEST,
    "And the month before?": "",  # after either of the two above
    "Delete refund number 5.": "DELETE FROM refunds WHERE refund_id = :id",
}


class DemoLLM:
    def __init__(self, latency_s: float = 0.0) -> None:
        self._latency_s = latency_s

    @property
    def name(self) -> str:
        return "demo/scripted"

    def complete(self, request: LLMRequest) -> LLMResponse:
        time.sleep(self._latency_s)
        task = request.messages[1].content
        sql = QUESTIONS.get(task.split("\n", 1)[0])
        if sql == "" and (last := _LAST_SQL.search(task)):
            sql = str(json.loads(last[0])["last_sql"])
        params: dict[str, object] = {}
        if sql:
            if "{value}" in sql:
                sql = sql.format(value=self._measure(task))
            if (period := _PERIOD.search(task)) and ":start" in sql:
                params = {"start": period[1], "until": period[2]}
            if ":id" in sql:
                params = {"id": 5}
        reply = {
            "sql": sql or None,
            "params": [{"name": k, "value": v} for k, v in params.items()],
            "cannot_answer": None if sql else "The demo model only knows: " + " / ".join(QUESTIONS),
        }
        text = json.dumps(reply)
        usage = Usage(
            input_tokens=sum(len(m.content) for m in request.messages) // 4,
            output_tokens=len(text) // 4,
        )
        return LLMResponse(
            text=text,
            provider="demo",
            model="scripted",
            usage=usage,
            latency_ms=self._latency_s * 1000,
        )

    @staticmethod
    def _measure(task: str) -> str:
        if "User answered: Gross" in task:
            return "SUM(v.gross_amount)"
        if "User answered: Number" in task:
            return "COUNT(*)"
        return "SUM(v.net_amount)"
