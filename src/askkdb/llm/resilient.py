"""Keep answering when a provider is slow, limited or down.

    pace -> call -> retry with backoff -> next provider -> give up

Pacing avoids most rate limit errors, retries cover short faults, and the circuit breaker
stops us from making every user wait for a provider that is down.

Pacing is shared between processes through `Window`. The circuit breaker is not: each process
finds out for itself within three calls, which is cheaper than asking the database every time.
"""

import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from askkdb.limits import Window
from askkdb.llm.base import (
    LLMAuthError,
    LLMClient,
    LLMError,
    LLMRateLimitError,
    LLMRequest,
    LLMResponse,
    LLMUnavailableError,
)
from askkdb.tracing import record


@dataclass
class Route:
    """One provider and what this process knows about its current state."""

    client: LLMClient
    window: Window
    failures: int = 0
    blocked_until: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock)


class ResilientLLM:
    def __init__(
        self,
        routes: list[Route],
        *,
        max_retries: int = 2,
        max_wait_s: float = 20.0,
        failures_to_open: int = 3,
        open_for_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self._routes = routes
        self._max_retries = max_retries
        self._max_wait_s = max_wait_s
        self._failures_to_open = failures_to_open
        self._open_for_s = open_for_s
        self._clock = clock
        self._sleep = sleep
        self._jitter = jitter

    @property
    def name(self) -> str:
        return self._routes[0].client.name

    def complete(self, request: LLMRequest) -> LLMResponse:
        problem: LLMError = LLMUnavailableError("no model provider is configured")
        # One allowance for all waiting, however it is split between retries and providers.
        deadline = self._clock() + self._max_wait_s
        for route in self._routes:
            try:
                return self._try(route, request, deadline)
            except (LLMRateLimitError, LLMUnavailableError, LLMAuthError) as exc:
                record("provider_gave_up", model=route.client.name, error=type(exc).__name__)
                problem = exc
        raise problem

    def _try(self, route: Route, request: LLMRequest, deadline: float) -> LLMResponse:
        # Four characters per token is close enough for pacing.
        estimate = 1 + sum(len(m.content) for m in request.messages) // 4
        attempt = 0
        while True:
            ticket = self._wait_for_slot(route, estimate, deadline)
            try:
                response = route.client.complete(request)
            except (LLMRateLimitError, LLMUnavailableError) as exc:
                self._note_failure(route, exc)
                # Random delays, so clients that failed together do not return together.
                delay = self._jitter() * 2.0**attempt
                if isinstance(exc, LLMRateLimitError) and exc.retry_after_s is not None:
                    delay = exc.retry_after_s
                attempt += 1
                if attempt > self._max_retries or self._clock() + delay > deadline:
                    raise
                record("llm_retry", model=route.client.name, error=type(exc).__name__)
                self._sleep(delay)
            else:
                route.window.settle(ticket, response.usage.total)
                with route.lock:
                    route.failures, route.blocked_until = 0, 0.0
                return response

    def _wait_for_slot(self, route: Route, estimate: int, deadline: float) -> int:
        while True:
            wait = route.blocked_until - self._clock()
            if wait <= 0:
                wait, ticket = route.window.take(estimate)
                if ticket:
                    return ticket
            if self._clock() + wait > deadline:
                raise LLMRateLimitError(
                    "The model is busy or over its limit. Try again in a minute.", wait
                )
            self._sleep(wait)

    def _note_failure(self, route: Route, error: LLMError) -> None:
        now = self._clock()
        with route.lock:
            if isinstance(error, LLMRateLimitError):
                # The provider is healthy and has told us when to come back.
                route.blocked_until = max(route.blocked_until, now + (error.retry_after_s or 0))
                return
            route.failures += 1
            if route.failures >= self._failures_to_open:
                # After this, one more failure blocks it again and one success clears it.
                route.blocked_until = now + self._open_for_s
