"""Build the configured model client."""

from collections.abc import Callable

import httpx

from askkdb.config import Settings
from askkdb.llm.base import LLMAuthError, LLMClient, LLMRequest, LLMResponse
from askkdb.llm.providers.gemini import GeminiClient
from askkdb.llm.providers.groq import GroqClient


def build_client(settings: Settings, provider: str | None = None) -> LLMClient:
    provider = provider or settings.llm_provider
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


def build_fallback(settings: Settings) -> LLMClient | None:
    """The other provider, if it has a key."""
    if settings.llm_provider == "gemini" and settings.groq_api_key:
        return build_client(settings, "groq")
    if settings.llm_provider == "groq" and settings.gemini_api_key:
        return build_client(settings, "gemini")
    return None


def model_name(settings: Settings, provider: str | None = None) -> str:
    """The client's name, without needing its API key."""
    provider = provider or settings.llm_provider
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
