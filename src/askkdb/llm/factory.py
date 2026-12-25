"""Build the configured model client."""

from collections.abc import Callable
from typing import NamedTuple

import httpx

from askkdb.config import Settings
from askkdb.limits import Limits, SharedWindow
from askkdb.llm.base import LLMAuthError, LLMClient, LLMRequest, LLMResponse
from askkdb.llm.demo import DemoLLM
from askkdb.llm.providers.gemini import GeminiClient
from askkdb.llm.providers.groq import GroqClient
from askkdb.llm.resilient import ResilientLLM, Route
from askkdb.llm.usage import DailyLimitedLLM


class Models(NamedTuple):
    main: LLMClient
    fallback: LLMClient | None


def build_client(settings: Settings, provider: str | None = None) -> LLMClient:
    provider = provider or settings.llm_provider
    if provider == "demo":
        return DemoLLM(settings.demo_latency_s)
    http = httpx.Client(timeout=httpx.Timeout(settings.llm_timeout_s, connect=5.0))
    if provider == "gemini":
        if not settings.gemini_api_key:
            raise LLMAuthError("GEMINI_API_KEY is not set; add it to .env")
        return GeminiClient(settings.gemini_api_key, settings.gemini_model, http)
    if provider == "groq":
        if not settings.groq_api_key:
            raise LLMAuthError("GROQ_API_KEY is not set; add it to .env")
        return GroqClient(settings.groq_api_key, settings.groq_model, http)
    raise ValueError(f"unknown provider '{provider}'")


def other_provider(settings: Settings) -> str | None:
    """The other provider, if it has a key."""
    if settings.llm_provider == "gemini" and settings.groq_api_key:
        return "groq"
    if settings.llm_provider == "groq" and settings.gemini_api_key:
        return "gemini"
    return None


def _route(settings: Settings, provider: str) -> Route:
    limits = (
        Limits(settings.gemini_rpm)
        if provider == "gemini"
        else Limits(settings.groq_rpm, settings.groq_tpm)
    )
    return Route(
        build_client(settings, provider), SharedWindow(settings, f"llm:{provider}", limits)
    )


def build_models(settings: Settings, *, use_fallback: bool = True) -> Models:
    """The model stack the agent uses.

    The two providers cover for each other in two ways. If one is down, the other takes
    the call. If one keeps giving unusable replies, the other is asked once.
    """
    if settings.llm_provider == "demo":
        # Its tokens are imaginary, so they must not use up the real daily limit.
        return Models(build_client(settings), None)
    main = _route(settings, settings.llm_provider)
    other = other_provider(settings) if use_fallback else None
    if other is None:
        return Models(DailyLimitedLLM(ResilientLLM([main]), settings), None)
    # Shared, so both uses count against the same limits.
    second = _route(settings, other)
    return Models(
        DailyLimitedLLM(ResilientLLM([main, second]), settings),
        DailyLimitedLLM(ResilientLLM([second]), settings),
    )


def model_name(settings: Settings, provider: str | None = None) -> str:
    """The client's name, without needing its API key."""
    provider = provider or settings.llm_provider
    if provider == "demo":
        return DemoLLM().name
    model = settings.gemini_model if provider == "gemini" else settings.groq_model
    return f"{provider}/{model}"


class LazyClient:
    """Builds the real client on first use, so a missing key only matters when needed."""

    def __init__(self, build: Callable[[], LLMClient], name: str) -> None:
        self._build = build
        self._name = name
        self._client: LLMClient | None = None

    @property
    def name(self) -> str:
        return self._name

    def complete(self, request: LLMRequest) -> LLMResponse:
        self._client = self._client or self._build()
        return self._client.complete(request)
