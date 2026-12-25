import json
from collections.abc import Callable

import httpx
import pytest
from pydantic import SecretStr

from askkdb.llm.base import (
    LLMAuthError,
    LLMBadRequestError,
    LLMError,
    LLMRateLimitError,
    LLMRequest,
    LLMUnavailableError,
    Message,
)
from askkdb.llm.providers.gemini import GeminiClient
from askkdb.llm.providers.groq import GroqClient

KEY = SecretStr("test-key-value")
SCHEMA = {"type": "object", "properties": {"sql": {"type": "string"}}}
REQUEST = LLMRequest(
    messages=[
        Message(role="system", content="be brief"),
        Message(role="user", content="hi"),
        Message(role="assistant", content="hello"),
        Message(role="user", content="again"),
    ],
    purpose="test",
    json_schema=SCHEMA,
)
GEMINI_OK = {
    "candidates": [{"content": {"parts": [{"text": "SELECT 1"}]}, "finishReason": "STOP"}],
    "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 3, "thoughtsTokenCount": 4},
}
Handler = Callable[[httpx.Request], httpx.Response]


def gemini(handler: Handler) -> GeminiClient:
    return GeminiClient(KEY, "m", httpx.Client(transport=httpx.MockTransport(handler)))


def groq(handler: Handler) -> GroqClient:
    return GroqClient(KEY, "m", httpx.Client(transport=httpx.MockTransport(handler)))


def test_gemini_request_and_response() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=GEMINI_OK)

    response = gemini(handler).complete(REQUEST)
    body = json.loads(seen[0].content)
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
    assert body["systemInstruction"]["parts"][0]["text"] == "be brief"
    assert body["generationConfig"]["responseJsonSchema"] == SCHEMA
    assert "test-key-value" not in str(seen[0].url)
    assert response.text == "SELECT 1"
    assert response.usage.output_tokens == 7  # thinking counts as output


@pytest.mark.parametrize(
    ("body", "finish"),
    [
        ({"candidates": [{"finishReason": "MAX_TOKENS"}]}, "length"),
        ({"candidates": [{"finishReason": "SAFETY"}]}, "refusal"),
        ({"candidates": [{"finishReason": "SOMETHING_NEW"}]}, "other"),
        ({"promptFeedback": {"blockReason": "SAFETY"}}, "refusal"),
    ],
)
def test_gemini_abnormal_endings(body: dict, finish: str) -> None:
    assert (
        gemini(lambda _: httpx.Response(200, json=body)).complete(REQUEST).finish_reason == finish
    )


def test_groq_request_and_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["response_format"]["json_schema"]["strict"] is True
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}, "finish_reason": "length"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2},
            },
        )

    response = groq(handler).complete(REQUEST)
    assert (response.text, response.finish_reason, response.usage.total) == ("ok", "length", 7)


@pytest.mark.parametrize("make", [gemini, groq])
@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (httpx.Response(401, text="no"), LLMAuthError),
        (httpx.Response(400, text='{"reason": "API_KEY_INVALID"}'), LLMAuthError),
        (httpx.Response(400, text="bad schema"), LLMBadRequestError),
        (httpx.Response(429, text="slow down"), LLMRateLimitError),
        (httpx.Response(503, text="overloaded"), LLMUnavailableError),
        (httpx.Response(200, text="<html>"), LLMUnavailableError),
        (httpx.Response(200, json=[]), LLMUnavailableError),
        (httpx.Response(200, json={}), LLMUnavailableError),
    ],
)
def test_http_failures_become_our_errors(
    make: Callable[[Handler], GeminiClient | GroqClient],
    reply: httpx.Response,
    error: type[LLMError],
) -> None:
    with pytest.raises(error) as caught:
        make(lambda _: reply).complete(REQUEST)
    assert "test-key-value" not in str(caught.value)


def test_timeout_is_retryable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(LLMUnavailableError) as caught:
        gemini(handler).complete(REQUEST)
    assert caught.value.retryable


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(429, headers={"retry-after": "12"}),
        httpx.Response(429, json={"error": {"details": [{"retryDelay": "12s"}]}}),
    ],
)
def test_retry_after_is_read_from_header_or_body(reply: httpx.Response) -> None:
    with pytest.raises(LLMRateLimitError) as caught:
        gemini(lambda _: reply).complete(REQUEST)
    assert caught.value.retry_after_s == 12
