import pytest

from askkdb.limits import Limits, LocalWindow
from askkdb.llm.base import (
    LLMAuthError,
    LLMBadRequestError,
    LLMRateLimitError,
    LLMRequest,
    LLMResponse,
    LLMUnavailableError,
    Message,
    Usage,
)
from askkdb.llm.fake import FakeLLM, ScriptStep
from askkdb.llm.resilient import ResilientLLM, Route

DOWN = LLMUnavailableError("down")
REQUEST = LLMRequest(messages=[Message(role="user", content="hi")], purpose="test")


class Time:
    """A clock that only moves when somebody sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def build(time: Time, *scripts: list[ScriptStep], limits: Limits | None = None) -> ResilientLLM:
    routes = [
        Route(FakeLLM(script), LocalWindow(limits or Limits(100), time.clock)) for script in scripts
    ]
    return ResilientLLM(routes, clock=time.clock, sleep=time.sleep, jitter=lambda: 1.0)


def test_a_short_fault_is_retried_with_growing_delays() -> None:
    time = Time()
    assert build(time, [DOWN, DOWN, "ok"]).complete(REQUEST).text == "ok"
    assert time.slept == [1.0, 2.0]


def test_the_provider_decides_how_long_to_wait() -> None:
    time = Time()
    llm = build(time, [LLMRateLimitError("slow down", 7.0), "ok"])
    assert llm.complete(REQUEST).text == "ok"
    assert sum(time.slept) == 7.0


def test_a_long_wait_goes_to_the_other_provider_at_once() -> None:
    time = Time()
    llm = build(time, [LLMRateLimitError("slow down", 3600.0)], ["second", "second"])
    assert llm.complete(REQUEST).text == "second"
    # And it is not asked again before it said it would be ready.
    assert llm.complete(REQUEST).text == "second"
    assert time.slept == []


def test_an_outage_moves_to_the_other_provider() -> None:
    assert build(Time(), [DOWN] * 3, ["second"]).complete(REQUEST).text == "second"


def test_a_provider_that_is_down_is_left_alone_then_tried_again() -> None:
    time = Time()
    llm = build(time, [DOWN] * 3 + ["back"], ["second", "second"])
    llm.complete(REQUEST)
    waited = time.now
    assert llm.complete(REQUEST).text == "second"
    assert time.now == waited  # no user waited for the broken one
    time.now += 30
    assert llm.complete(REQUEST).text == "back"


def test_when_everything_is_down_the_error_says_so() -> None:
    with pytest.raises(LLMUnavailableError):
        build(Time(), [DOWN] * 3, [DOWN] * 3).complete(REQUEST)


def test_a_bad_request_is_not_repeated_or_passed_on() -> None:
    # A retry or a second provider would exhaust the scripts and fail the test.
    with pytest.raises(LLMBadRequestError):
        build(Time(), [LLMBadRequestError("no")], []).complete(REQUEST)


def test_a_bad_key_is_not_retried_but_the_other_provider_can_help() -> None:
    assert build(Time(), [LLMAuthError("key")], ["second"]).complete(REQUEST).text == "second"
    with pytest.raises(LLMAuthError):
        build(Time(), [LLMAuthError("key")]).complete(REQUEST)


def test_requests_are_spread_out_before_the_limit_is_hit() -> None:
    time = Time()
    llm = build(time, ["ok"] * 3, limits=Limits(requests_per_minute=2))
    llm.complete(REQUEST)
    time.now += 45
    llm.complete(REQUEST)
    llm.complete(REQUEST)
    assert time.slept == [15.0]


def test_tokens_are_paced_too() -> None:
    time = Time()
    big = LLMResponse(text="ok", provider="p", model="m", usage=Usage(input_tokens=900))
    llm = build(time, [big, "ok"], limits=Limits(100, tokens_per_minute=900))
    llm.complete(REQUEST)
    time.now += 50
    llm.complete(REQUEST)
    assert time.slept == [10.0]


def test_waiting_is_limited() -> None:
    llm = build(Time(), ["ok"], limits=Limits(requests_per_minute=1))
    llm.complete(REQUEST)
    with pytest.raises(LLMRateLimitError, match="Try again"):
        llm.complete(REQUEST)
