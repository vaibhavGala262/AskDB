"""Record real responses once, then replay them for free.

Recordings are keyed by everything that affects the answer, so changing a prompt
makes the old recording miss instead of quietly testing the wrong thing.
"""

import hashlib
import json
from pathlib import Path

from askkdb.llm.base import LLMClient, LLMRequest, LLMResponse


class MissingRecordingError(Exception):
    """Replaying, but this exact request was never recorded."""


class RecordedLLM:
    def __init__(self, directory: Path, model_name: str, live: LLMClient | None = None) -> None:
        self._directory = directory
        self._model_name = model_name
        self._live = live
        self.live_calls = 0

    @property
    def name(self) -> str:
        return self._model_name

    def _path(self, request: LLMRequest) -> Path:
        key = json.dumps([self._model_name, request.model_dump()], sort_keys=True)
        digest = hashlib.sha256(key.encode()).hexdigest()[:20]
        return self._directory / f"{request.purpose}-{digest}.json"

    def complete(self, request: LLMRequest) -> LLMResponse:
        path = self._path(request)
        if path.exists():
            return LLMResponse.model_validate_json(path.read_text("utf-8"))
        if self._live is None:
            raise MissingRecordingError(
                f"no recording for this '{request.purpose}' request; use --live to record it"
            )
        response = self._live.complete(request)
        self.live_calls += 1
        self._directory.mkdir(parents=True, exist_ok=True)
        path.write_text(response.model_dump_json(indent=2) + "\n", "utf-8", newline="\n")
        return response
