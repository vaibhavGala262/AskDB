"""Groq through its OpenAI-compatible chat endpoint."""

from typing import Any

import httpx
from pydantic import SecretStr

from askkdb.llm.base import FinishReason, LLMRequest, LLMResponse, LLMUnavailableError, Usage
from askkdb.llm.providers.http import post_json

URL = "https://api.groq.com/openai/v1/chat/completions"
_FINISH: dict[str, FinishReason] = {
    "stop": "stop",
    "length": "length",
    "content_filter": "refusal",
}


class GroqClient:
    def __init__(self, api_key: SecretStr, model: str, http: httpx.Client) -> None:
        self._api_key = api_key
        self._model = model
        self._http = http

    @property
    def name(self) -> str:
        return f"groq/{self._model}"

    def complete(self, request: LLMRequest) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [m.model_dump() for m in request.messages],
            "max_completion_tokens": request.max_output_tokens,
        }
        if request.json_schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": request.purpose,
                    "strict": True,
                    "schema": request.json_schema,
                },
            }
        data, latency_ms = post_json(
            self._http,
            URL,
            headers={"Authorization": f"Bearer {self._api_key.get_secret_value()}"},
            body=body,
        )
        choices = data.get("choices") or []
        if not choices:
            raise LLMUnavailableError("Groq returned no choices")
        message = choices[0].get("message") or {}
        counts = data.get("usage") or {}
        return LLMResponse(
            text=message.get("content") or "",
            provider="groq",
            model=self._model,
            finish_reason=(
                "refusal"
                if message.get("refusal")
                else _FINISH.get(choices[0].get("finish_reason"), "other")
            ),
            usage=Usage(
                input_tokens=counts.get("prompt_tokens") or 0,
                output_tokens=counts.get("completion_tokens") or 0,
            ),
            latency_ms=latency_ms,
        )
