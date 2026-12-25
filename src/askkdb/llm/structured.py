"""Turn unreliable model text into a validated object, or fail clearly.

The reply climbs a ladder, cheapest step first:

    direct -> extracted -> repaired -> re-asked -> fallback model -> error

Repairs only touch JSON punctuation. They never change a value, because a "fixed"
SQL string is a different query from the one the model proposed.
"""

import json
import re
from enum import StrEnum
from typing import Any, NamedTuple

from pydantic import BaseModel, ValidationError

from askkdb.llm.base import (
    LLMBadRequestError,
    LLMClient,
    LLMError,
    LLMRequest,
    LLMResponse,
    Message,
    Usage,
)

_ECHO_LIMIT = 2000
_DECODER = json.JSONDecoder()
# Control characters inside strings: models often break SQL over real newlines.
_LENIENT_DECODER = json.JSONDecoder(strict=False)
# Either a whole string (kept as is) or a comma that precedes a closing bracket.
_STRING_OR_TRAILING_COMMA = re.compile(r'"(?:[^"\\]|\\.)*"|,(?=\s*[}\]])', re.DOTALL)


class Rung(StrEnum):
    """How much help a reply needed."""

    DIRECT = "direct"
    EXTRACTED = "extracted"
    REPAIRED = "repaired"


class StructuredOutputError(LLMError):
    """No usable object after every step of the ladder."""


class ModelRefusedError(LLMError):
    """The model declined. Asking again in the same words will not help."""


class Structured[T: BaseModel](NamedTuple):
    value: T
    usage: Usage
    rung: Rung
    attempts: int
    model: str


class _BadReplyError(Exception):
    """One attempt failed. The message is written for the model to act on."""


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON Schema in the subset that strict modes accept.

    Every property is required and no extras are allowed; optional fields are
    expressed as nullable instead.
    """

    def tighten(node: Any) -> Any:
        if isinstance(node, list):
            return [tighten(item) for item in node]
        if not isinstance(node, dict):
            return node
        out = {k: tighten(v) for k, v in node.items() if k not in ("default", "title")}
        if isinstance(node.get("properties"), dict):
            # Field names are data here, so a field called "title" must survive.
            out["properties"] = {k: tighten(v) for k, v in node["properties"].items()}
            out["required"] = list(node["properties"])
            out["additionalProperties"] = False
        return out

    result = tighten(model.model_json_schema())
    assert isinstance(result, dict)
    return result


def _first_object(text: str, decoder: json.JSONDecoder, fields: set[str]) -> dict[str, Any] | None:
    """The first object with at least one expected field.

    Without the field check, a broken outer object would yield one of its valid
    inner objects instead of moving on to repair.
    """
    position = text.find("{")
    while position != -1:
        try:
            value, _ = decoder.raw_decode(text, position)
        except json.JSONDecodeError:
            value = None
        if isinstance(value, dict) and fields & value.keys():
            return value
        position = text.find("{", position + 1)
    return None


def parse_object(text: str, fields: set[str]) -> tuple[dict[str, Any], Rung]:
    """Find the JSON object in a reply."""
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            return value, Rung.DIRECT
    except json.JSONDecodeError:
        pass
    if (found := _first_object(text, _DECODER, fields)) is not None:
        return found, Rung.EXTRACTED
    cleaned = _STRING_OR_TRAILING_COMMA.sub(lambda m: "" if m[0] == "," else m[0], text)
    if (found := _first_object(cleaned, _LENIENT_DECODER, fields)) is not None:
        return found, Rung.REPAIRED
    raise _BadReplyError("Your reply did not contain a valid JSON object.")


def _describe(error: ValidationError) -> str:
    problems = [f"- {'.'.join(map(str, e['loc'])) or 'object'}: {e['msg']}" for e in error.errors()]
    return "The JSON did not match the required shape:\n" + "\n".join(problems)


def _read[T: BaseModel](response: LLMResponse, shape: type[T]) -> tuple[T, Rung]:
    if response.finish_reason == "refusal":
        raise ModelRefusedError("The model declined to answer this request.")
    if response.finish_reason == "length":
        # Never parse a cut-off reply: half a WHERE clause can still be valid SQL.
        raise _BadReplyError("Your reply was cut off. Give a shorter one.")
    data, rung = parse_object(response.text, set(shape.model_fields))
    try:
        return shape.model_validate(data), rung
    except ValidationError as exc:
        raise _BadReplyError(_describe(exc)) from exc


def complete_structured[T: BaseModel](
    llm: LLMClient,
    messages: list[Message],
    shape: type[T],
    *,
    purpose: str,
    max_output_tokens: int = 2048,
    max_reasks: int = 2,
    fallback: LLMClient | None = None,
) -> Structured[T]:
    """Ask until the reply validates, within a fixed number of attempts."""
    schema: dict[str, Any] | None = strict_schema(shape)
    base = [
        *messages,
        Message(
            role="system",
            content="Reply with one JSON object and nothing else. It must match this schema:\n"
            + json.dumps(schema, separators=(",", ":")),
        ),
    ]
    clients = [llm] * (1 + max_reasks) + ([fallback] if fallback else [])
    conversation = base
    spent = Usage()
    problem = "no attempts made"
    for attempt, client in enumerate(clients, start=1):
        if client is fallback:
            conversation = base  # A fresh start; do not anchor it to bad replies.
        request = LLMRequest(
            messages=conversation,
            purpose=purpose,
            json_schema=schema,
            max_output_tokens=max_output_tokens,
        )
        try:
            response = client.complete(request)
        except LLMBadRequestError as exc:
            if schema is None:
                raise
            # Some models reject the schema, or their own output against it. The
            # prompt already describes the shape, so carry on without native mode.
            schema, problem = None, str(exc)
            continue
        spent = Usage(
            input_tokens=spent.input_tokens + response.usage.input_tokens,
            output_tokens=spent.output_tokens + response.usage.output_tokens,
        )
        try:
            value, rung = _read(response, shape)
        except _BadReplyError as exc:
            problem = str(exc)
            if response.finish_reason == "length":
                max_output_tokens *= 2
            conversation = [
                *base,
                Message(role="assistant", content=response.text[:_ECHO_LIMIT] or "(empty)"),
                Message(role="user", content=f"{problem}\nReply again with only the JSON object."),
            ]
            continue
        return Structured(value, spent, rung, attempt, client.name)
    raise StructuredOutputError(
        f"The model gave no usable reply in {len(clients)} attempts. Last problem: {problem}"
    )
