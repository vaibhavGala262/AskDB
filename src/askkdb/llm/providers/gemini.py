"""Google Gemini through the stateless generateContent endpoint.

Google recommends the newer Interactions API, but that stores conversations by
default. We keep our own state, so the stateless endpoint is the better fit.
"""

from typing import Any

import httpx
from pydantic import SecretStr

from askkdb.llm.base import (
    FinishReason,
    LLMRequest,
    LLMResponse,
    LLMUnavailableError,
    Usage,
)
from askkdb.llm.providers.http import post_json

BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
_REFUSALS = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}


def _finish_reason(raw: str | None) -> FinishReason:
    if raw == "STOP":
        return "stop"
    if raw == "MAX_TOKENS":
        return "length"
    return "refusal" if raw in _REFUSALS else "other"


class GeminiClient:
    def __init__(self, api_key: SecretStr, model: str, http: httpx.Client) -> None:
        self._api_key = api_key
        self._model = model
        self._http = http

    @property
    def name(self) -> str:
        return f"gemini/{self._model}"

    def complete(self, request: LLMRequest) -> LLMResponse:
        config: dict[str, Any] = {"maxOutputTokens": request.max_output_tokens}
        if request.json_schema is not None:
            config["responseMimeType"] = "application/json"
            config["responseJsonSchema"] = request.json_schema
        body: dict[str, Any] = {
            "contents": [
                {
                    "role": "model" if m.role == "assistant" else "user",
                    "parts": [{"text": m.content}],
                }
                for m in request.messages
                if m.role != "system"
            ],
            "generationConfig": config,
        }
        system = "\n\n".join(m.content for m in request.messages if m.role == "system")
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}

        data, latency_ms = post_json(
            self._http,
            f"{BASE_URL}/{self._model}:generateContent",
            headers={"x-goog-api-key": self._api_key.get_secret_value()},
            body=body,
        )
        return self._parse(data, latency_ms)

    def _parse(self, data: dict[str, Any], latency_ms: float) -> LLMResponse:
        counts = data.get("usageMetadata") or {}
        usage = Usage(
            input_tokens=counts.get("promptTokenCount") or 0,
            # Thinking is billed as output, so count it.
            output_tokens=(counts.get("candidatesTokenCount") or 0)
            + (counts.get("thoughtsTokenCount") or 0),
        )
        finish: FinishReason
        candidates = data.get("candidates") or []
        if candidates:
            finish = _finish_reason(candidates[0].get("finishReason"))
            parts = (candidates[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        elif (data.get("promptFeedback") or {}).get("blockReason"):
            finish, text = "refusal", ""
        else:
            raise LLMUnavailableError("Gemini returned no candidates")
        return LLMResponse(
            text=text,
            provider="gemini",
            model=self._model,
            finish_reason=finish,
            usage=usage,
            latency_ms=latency_ms,
        )
