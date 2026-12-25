"""The one interface the rest of the app uses to talk to a language model.

Providers differ in request shape, error codes and reliability. Those differences
stop here, so everything above can be tested with a fake.
"""

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

FinishReason = Literal["stop", "length", "refusal", "other"]


class Message(BaseModel):
    model_config = ConfigDict(frozen=True)

    role: Literal["system", "user", "assistant"]
    content: str


class LLMRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    messages: list[Message] = Field(min_length=1)
    # What the call is for ("generate_sql"). Used in logs and recordings only.
    purpose: str
    json_schema: dict[str, Any] | None = None
    max_output_tokens: int = Field(default=2048, ge=1)


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


class LLMResponse(BaseModel):
    text: str
    provider: str
    model: str
    finish_reason: FinishReason = "stop"
    usage: Usage = Usage()
    latency_ms: float = 0.0


class LLMClient(Protocol):
    @property
    def name(self) -> str: ...

    def complete(self, request: LLMRequest) -> LLMResponse: ...


class LLMError(Exception):
    """Base class for provider failures."""

    retryable = False


class LLMAuthError(LLMError):
    """Missing or rejected credentials. Retrying cannot help."""


class LLMBadRequestError(LLMError):
    """The provider rejected the request itself."""


class LLMUnavailableError(LLMError):
    """Timeout, network failure or a 5xx."""

    retryable = True


class LLMRateLimitError(LLMError):
    retryable = True

    def __init__(self, message: str, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s
