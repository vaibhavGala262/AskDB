"""A scripted model, so development and tests cost no tokens."""

from collections.abc import Iterable

from askkdb.llm.base import LLMRequest, LLMResponse, Usage

ScriptStep = str | LLMResponse | Exception


class FakeLLM:
    """Plays back a script in order. An exception in the script is raised.

    Running past the end is an error: it means the code made a call the test
    did not expect.
    """

    def __init__(self, script: Iterable[ScriptStep]) -> None:
        self._script = list(script)
        self.requests: list[LLMRequest] = []

    @property
    def name(self) -> str:
        return "fake"

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if not self._script:
            raise AssertionError(f"FakeLLM script exhausted by a '{request.purpose}' call")
        step = self._script.pop(0)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, LLMResponse):
            return step
        # Rough token counts, good enough to exercise budget logic.
        usage = Usage(
            input_tokens=sum(len(m.content) for m in request.messages) // 4,
            output_tokens=len(step) // 4,
        )
        return LLMResponse(text=step, provider="fake", model="fake", usage=usage)
