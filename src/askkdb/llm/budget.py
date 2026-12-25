"""One ceiling over everything a run does.

Separate retry limits are not enough: two repairs of three attempts each, on every
clarification, still adds up. This wraps the client, so no caller can forget it.
"""

import time
from collections.abc import Callable

from pydantic import BaseModel

from askkdb.config import Settings
from askkdb.llm.base import LLMClient, LLMError, LLMRequest, LLMResponse
from askkdb.tracing import record


class BudgetExceededError(LLMError):
    """The run used up its allowance."""


class Spent(BaseModel):
    """What a run has used. Saved with the run, so pausing does not reset it."""

    llm_calls: int = 0
    tokens: int = 0
    seconds: float = 0.0


class BudgetedLLM:
    def __init__(
        self,
        client: LLMClient,
        settings: Settings,
        spent: Spent,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._settings = settings
        self._clock = clock
        self.spent = spent

    @property
    def name(self) -> str:
        return self._client.name

    def complete(self, request: LLMRequest) -> LLMResponse:
        limits = self._settings
        if (
            self.spent.llm_calls >= limits.max_llm_calls
            or self.spent.tokens >= limits.max_run_tokens
            or self.spent.seconds >= limits.max_run_seconds
        ):
            raise BudgetExceededError(
                "This question used its full allowance without reaching an answer. "
                "Try asking something more specific."
            )
        started = self._clock()
        self.spent.llm_calls += 1
        try:
            response = self._client.complete(request)
        finally:
            self.spent.seconds += self._clock() - started
        self.spent.tokens += response.usage.total
        record(
            "llm_call",
            purpose=request.purpose,
            model=f"{response.provider}/{response.model}",
            tokens=response.usage.total,
            ms=round(response.latency_ms),
            finish=response.finish_reason,
        )
        return response
