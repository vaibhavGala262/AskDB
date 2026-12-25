"""Keep answering when a provider is slow, limited or down.

    pace -> call -> retry with backoff -> next provider -> give up

Pacing avoids most rate limit errors, retries cover short faults, and the circuit breaker
stops us from making every user wait for a provider that is down.

State is held in memory, so it covers one process.
"""

import random
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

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

_WINDOW_S = 60.0


@dataclass(frozen=True)
class Limits:
    requests_per_minute: int
    tokens_per_minute: int | None = None


@dataclass
class Route:
    """One provider and what we know about its current state."""

    client: LLMClient
    limits: Limits
    # When each recent request was made, and the tokens it used.
    recent: deque[list[float]] = field(default_factory=deque)
    failures: int = 0
    blocked_until: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def reserve(self, now: float, estimate: int) -> tuple[float, list[float] | None]:
        """Take a slot now, or say how long to wait for one."""
        with self.lock:
            while self.recent and self.recent[0][0] <= now - _WINDOW_S:
                self.recent.popleft()
            wait = max(0.0, self.blocked_until - now)
            if len(self.recent) >= self.limits.requests_per_minute:
                wait = max(wait, self.recent[0][0] + _WINDOW_S - now)
            limit = self.limits.tokens_per_minute
            used = sum(tokens for _, tokens in self.recent)
            if limit is not None and self.recent and used + estimate > limit:
                wait = max(wait, self.recent[0][0] + _WINDOW_S - now)
            if wait > 0:
                return wait, None
            slot = [now, float(estimate)]
            self.recent.append(slot)
            return 0.0, slot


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
            slot = self._wait_for_slot(route, estimate, deadline)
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
                with route.lock:
                    slot[1] = float(response.usage.total)
                    route.failures, route.blocked_until = 0, 0.0
                return response

    def _wait_for_slot(self, route: Route, estimate: int, deadline: float) -> list[float]:
        while True:
            wait, slot = route.reserve(self._clock(), estimate)
            if slot is not None:
                return slot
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
