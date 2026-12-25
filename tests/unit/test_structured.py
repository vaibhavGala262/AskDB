import pytest
from pydantic import BaseModel

from askkdb.llm.base import LLMBadRequestError, LLMResponse, Message
from askkdb.llm.fake import FakeLLM, ScriptStep
from askkdb.llm.structured import (
    ModelRefusedError,
    Rung,
    Structured,
    StructuredOutputError,
    complete_structured,
    strict_schema,
)


class Inner(BaseModel):
    name: str


class Shape(BaseModel):
    title: str
    inner: list[Inner] = []


GOOD = '{"title": "a", "inner": [{"name": "b"}]}'
MESSAGES = [Message(role="user", content="go")]


def run(script: list[ScriptStep], fallback: FakeLLM | None = None) -> Structured[Shape]:
    return complete_structured(FakeLLM(script), MESSAGES, Shape, purpose="test", fallback=fallback)


@pytest.mark.parametrize(
    ("reply", "rung"),
    [
        (GOOD, Rung.DIRECT),
        (f"```json\n{GOOD}\n```", Rung.EXTRACTED),
        (f"Sure, here you go: {GOOD} Hope that helps!", Rung.EXTRACTED),
        (f"I considered {{this}} first.\n{GOOD}", Rung.EXTRACTED),
        ('{"title": "a", "inner": [{"name": "b"},],}', Rung.REPAIRED),
        ('```\n{"title": "a", "inner": [{"name": "b"}],}\n```', Rung.REPAIRED),
    ],
)
def test_messy_replies_are_read_without_another_call(reply: str, rung: Rung) -> None:
    result = run([reply])
    assert result.value == Shape(title="a", inner=[Inner(name="b")])
    assert (result.rung, result.attempts) == (rung, 1)


def test_repair_never_changes_a_value() -> None:
    result = run(['{"title": "IN (1,2,] ,}\n-- next line",}'])
    assert result.rung is Rung.REPAIRED
    assert result.value.title == "IN (1,2,] ,}\n-- next line"


@pytest.mark.parametrize(
    "bad", ["", "no idea", "[1, 2]", '{"title": 5}', '{"inner": []}', '{"title": "a']
)
def test_unusable_reply_is_asked_again_with_the_reason(bad: str) -> None:
    llm = FakeLLM([bad, GOOD])
    result = complete_structured(llm, MESSAGES, Shape, purpose="test")
    assert result.attempts == 2
    follow_up = llm.requests[1].messages[-1]
    assert follow_up.role == "user"
    assert "JSON" in follow_up.content


def test_validation_problem_names_the_field() -> None:
    llm = FakeLLM(['{"title": "a", "inner": [{}]}', GOOD])
    complete_structured(llm, MESSAGES, Shape, purpose="test")
    assert "inner.0.name: Field required" in llm.requests[1].messages[-1].content


def test_cut_off_reply_is_never_parsed_even_if_it_looks_complete() -> None:
    cut = LLMResponse(text=GOOD, provider="f", model="f", finish_reason="length")
    llm = FakeLLM([cut, GOOD])
    assert complete_structured(llm, MESSAGES, Shape, purpose="t").attempts == 2
    assert llm.requests[1].max_output_tokens == 2 * llm.requests[0].max_output_tokens


def test_refusal_stops_at_once() -> None:
    refusal = LLMResponse(text="", provider="f", model="f", finish_reason="refusal")
    with pytest.raises(ModelRefusedError):
        run([refusal, GOOD])


def test_rejected_schema_falls_back_to_the_prompt() -> None:
    llm = FakeLLM([LLMBadRequestError("schema not supported"), GOOD])
    complete_structured(llm, MESSAGES, Shape, purpose="test")
    assert llm.requests[0].json_schema is not None
    assert llm.requests[1].json_schema is None


def test_fallback_model_starts_fresh() -> None:
    fallback = FakeLLM([GOOD])
    assert run(["x", "y", "z"], fallback).attempts == 4
    assert not any(m.role == "assistant" for m in fallback.requests[0].messages)


def test_gives_up_with_the_last_reason() -> None:
    with pytest.raises(StructuredOutputError, match=r"3 attempts.*valid JSON"):
        run(["x", "y", "z"])


def test_tokens_from_failed_attempts_are_counted() -> None:
    assert run(["x" * 400, GOOD]).usage.output_tokens >= 100


def test_strict_schema_requires_everything_and_keeps_field_names() -> None:
    schema = strict_schema(Shape)
    assert schema["required"] == ["title", "inner"]
    assert schema["additionalProperties"] is False
    assert schema["$defs"]["Inner"]["additionalProperties"] is False
    assert "title" in schema["properties"]
