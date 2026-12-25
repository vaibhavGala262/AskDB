from pathlib import Path

import pytest

from askkdb.llm.base import LLMRequest, Message
from askkdb.llm.fake import FakeLLM
from askkdb.llm.recorded import MissingRecordingError, RecordedLLM


def request(text: str) -> LLMRequest:
    return LLMRequest(messages=[Message(role="user", content=text)], purpose="test")


def test_records_once_then_replays(tmp_path: Path) -> None:
    live = RecordedLLM(tmp_path, "m", FakeLLM(["answer"]))
    assert live.complete(request("q")).text == "answer"
    assert live.complete(request("q")).text == "answer"
    assert live.live_calls == 1
    assert RecordedLLM(tmp_path, "m").complete(request("q")).text == "answer"


def test_a_changed_prompt_or_model_misses(tmp_path: Path) -> None:
    RecordedLLM(tmp_path, "m", FakeLLM(["answer"])).complete(request("q"))
    with pytest.raises(MissingRecordingError):
        RecordedLLM(tmp_path, "m").complete(request("q, reworded"))
    with pytest.raises(MissingRecordingError):
        RecordedLLM(tmp_path, "other").complete(request("q"))
