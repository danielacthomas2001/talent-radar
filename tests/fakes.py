"""Test doubles. Pipeline tests should use `FakeLLMClient` via the `fake_llm` fixture."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TypeVar

import pytest
from pydantic import BaseModel, ValidationError

from talent_radar.config import Stage
from talent_radar.llm.client import LLMOutputError

T = TypeVar("T", bound=BaseModel)

ResponseItem = Mapping[str, Any] | Path | str | Exception
ResponseValue = ResponseItem | Sequence[ResponseItem]


class FakeLLMClient:
    """Stand-in for `LLMClient`: returns pre-written answers keyed by stage.

    Each stage maps to:
    - a dict (reused on every structured call)
    - a list of any of these (consumed in order; the last one is then reused)
    - a path to a JSON fixture file
    - a string (`complete_text`, or JSON for structured calls)
    - an exception, which is raised (e.g. `LLMOutputError` or `BudgetExceeded`)

    A structured answer that doesn't match the schema raises `LLMOutputError`, as the real
    client does once its retry is used up. The fake itself doesn't retry.
    """

    def __init__(self, responses: Mapping[str, ResponseValue] | None = None) -> None:
        self._queues: dict[str, list[Any]] = {}
        self.calls: list[dict[str, Any]] = []
        if responses:
            for stage, value in responses.items():
                self.set_response(stage, value)

    def set_response(self, stage: str, value: ResponseValue) -> None:
        """Replace the queued answer(s) for `stage`."""
        if _is_payload_list(value):
            self._queues[stage] = [_load_response(item) for item in value]
        else:
            self._queues[stage] = [_load_response(value)]

    def complete_structured(
        self,
        prompt: str,
        schema: type[T],
        *,
        stage: Stage,
        system: str | None = None,
        prompt_version: str | None = None,
        job_id: int | None = None,
        run_id: int | None = None,
    ) -> T:
        payload = self._next(
            stage,
            prompt=prompt,
            system=system,
            prompt_version=prompt_version,
            job_id=job_id,
            run_id=run_id,
        )
        try:
            if isinstance(payload, str):
                payload = json.loads(payload)
            return schema.model_validate(payload)
        except (json.JSONDecodeError, ValidationError) as error:
            raise LLMOutputError(f"Fake output for stage {stage!r} is invalid: {error}") from error

    def complete_text(
        self,
        prompt: str,
        *,
        stage: Stage,
        prompt_version: str | None = None,
        job_id: int | None = None,
        run_id: int | None = None,
    ) -> str:
        payload = self._next(
            stage, prompt=prompt, prompt_version=prompt_version, job_id=job_id, run_id=run_id
        )
        if isinstance(payload, str):
            return payload
        return json.dumps(payload)

    def _next(
        self,
        stage: str,
        *,
        prompt: str,
        system: str | None = None,
        prompt_version: str | None,
        job_id: int | None,
        run_id: int | None,
    ) -> Any:
        call = {"stage": stage, "prompt": prompt, "job_id": job_id, "run_id": run_id}
        if system is not None:
            call["system"] = system
        if prompt_version is not None:
            call["prompt_version"] = prompt_version
        self.calls.append(call)
        queue = self._queues.get(stage)
        if not queue:
            known = ", ".join(sorted(self._queues)) or "(none)"
            raise AssertionError(
                f"FakeLLMClient has no response for stage {stage!r}. Configured stages: {known}."
            )
        response = queue[0] if len(queue) == 1 else queue.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _is_payload_list(value: ResponseValue) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, Path))


def _load_response(value: Any) -> Any:
    if isinstance(value, Path):
        return json.loads(value.read_text(encoding="utf-8"))
    return value


@pytest.fixture
def fake_llm(monkeypatch: pytest.MonkeyPatch) -> FakeLLMClient:
    """Swap the real LLM factory for a `FakeLLMClient`. Register answers with `set_response`."""
    client = FakeLLMClient()

    def _build(*_args: object, **_kwargs: object) -> FakeLLMClient:
        return client

    monkeypatch.setattr("talent_radar.llm.client._build_override", _build)
    return client
