import pytest

from askkdb.llm.base import LLMRequest, LLMUnavailableError, Message
from askkdb.llm.fake import FakeLLM

REQUEST = LLMRequest(messages=[Message(role="user", content="hello")], purpose="test")


def test_plays_script_in_order_and_records_requests() -> None:
    llm = FakeLLM(["one", LLMUnavailableError("down"), "two"])
    assert llm.complete(REQUEST).text == "one"
    with pytest.raises(LLMUnavailableError):
        llm.complete(REQUEST)
    assert llm.complete(REQUEST).text == "two"
    assert llm.requests == [REQUEST] * 3


def test_unexpected_extra_call_fails_loudly() -> None:
    with pytest.raises(AssertionError, match="exhausted"):
        FakeLLM([]).complete(REQUEST)
