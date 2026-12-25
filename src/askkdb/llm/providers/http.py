"""Shared HTTP handling: every provider failure becomes one of our own errors."""

import time
from typing import Any

import httpx

from askkdb.llm.base import (
    LLMAuthError,
    LLMBadRequestError,
    LLMRateLimitError,
    LLMUnavailableError,
)

_BODY_PREVIEW = 300


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers["retry-after"])
    except (KeyError, ValueError):
        pass
    # Gemini puts the wait in the body instead: {"retryDelay": "12s"}.
    try:
        for detail in response.json()["error"]["details"]:
            if "retryDelay" in detail:
                return float(detail["retryDelay"].removesuffix("s"))
    except (ValueError, KeyError, TypeError):
        pass
    return None


def post_json(
    client: httpx.Client, url: str, *, headers: dict[str, str], body: dict[str, Any]
) -> tuple[dict[str, Any], float]:
    """POST and return (parsed body, latency in ms), or raise an LLMError."""
    started = time.perf_counter()
    try:
        response = client.post(url, headers=headers, json=body)
    except httpx.TimeoutException as exc:
        raise LLMUnavailableError("the model did not answer in time") from exc
    except httpx.TransportError as exc:
        raise LLMUnavailableError(f"could not reach the model provider: {exc}") from exc
    latency_ms = (time.perf_counter() - started) * 1000

    code = response.status_code
    preview = response.text[:_BODY_PREVIEW]
    # Gemini reports a bad key as 400, not 401.
    if code in (401, 403) or (code == 400 and "API_KEY_INVALID" in response.text):
        raise LLMAuthError(f"the provider rejected the API key (HTTP {code})")
    if code == 429:
        raise LLMRateLimitError(f"rate limited: {preview}", _retry_after(response))
    if code == 408 or code >= 500:
        raise LLMUnavailableError(f"provider error (HTTP {code}): {preview}")
    if code >= 400:
        raise LLMBadRequestError(f"provider rejected the request (HTTP {code}): {preview}")
    try:
        data = response.json()
    except ValueError as exc:
        raise LLMUnavailableError("provider returned a body that is not JSON") from exc
    if not isinstance(data, dict):
        raise LLMUnavailableError("provider returned an unexpected body")
    return data, latency_ms
