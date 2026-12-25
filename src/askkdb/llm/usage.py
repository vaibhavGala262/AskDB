"""A daily token limit shared by every process.

It lives in the database because each command is its own process: a counter in memory
would start from zero every time.
"""

from datetime import UTC, date, datetime
from typing import Any

from askkdb.config import DbRole, Settings
from askkdb.db.connection import connect
from askkdb.llm.base import LLMClient, LLMError, LLMRequest, LLMResponse


class DailyLimitError(LLMError):
    """Today's tokens are used up."""


def _today() -> date:
    return datetime.now(UTC).date()


class DailyLimitedLLM:
    """Checks the limit before a call and records what the call used.

    Calls running at the same moment can overshoot by one call each. That is acceptable
    for a cost limit and avoids holding a lock during a model call.
    """

    def __init__(self, client: LLMClient, settings: Settings) -> None:
        self._client = client
        self._limit = settings.max_daily_tokens
        self._settings = settings

    @property
    def name(self) -> str:
        return self._client.name

    def complete(self, request: LLMRequest) -> LLMResponse:
        with connect(self._settings, DbRole.CONTROL) as conn:
            row = conn.execute(
                "SELECT coalesce(sum(input_tokens + output_tokens), 0) FROM llm_usage"
                " WHERE day = %s",
                [_today()],
            ).fetchone()
        if row and row[0] >= self._limit:
            raise DailyLimitError(
                f"Today's limit of {self._limit:,} tokens is used up. It resets at midnight UTC."
            )
        response = self._client.complete(request)
        with connect(self._settings, DbRole.CONTROL) as conn:
            conn.execute(
                """INSERT INTO llm_usage AS u (day, model, calls, input_tokens, output_tokens)
                   VALUES (%s, %s, 1, %s, %s)
                   ON CONFLICT (day, model) DO UPDATE SET calls = u.calls + 1,
                     input_tokens = u.input_tokens + excluded.input_tokens,
                     output_tokens = u.output_tokens + excluded.output_tokens""",
                [
                    _today(),
                    f"{response.provider}/{response.model}",
                    response.usage.input_tokens,
                    response.usage.output_tokens,
                ],
            )
        return response


def read_usage(settings: Settings, days: int = 7) -> list[tuple[Any, ...]]:
    with connect(settings, DbRole.CONTROL) as conn:
        return conn.execute(
            "SELECT day, model, calls, input_tokens, output_tokens FROM llm_usage"
            " WHERE day > %s::date - %s::int ORDER BY day DESC, model",
            [_today(), days],
        ).fetchall()
