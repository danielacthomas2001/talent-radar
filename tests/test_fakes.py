"""S3.3: FakeLLMClient and the fake_llm fixture."""

from pathlib import Path

import pytest
from pydantic import BaseModel

from fakes import FakeLLMClient
from talent_radar.llm.client import LLMOutputError, build_llm_client

FIXTURE = Path(__file__).parent / "fixtures" / "llm" / "assess_ok.json"


class FitPreview(BaseModel):
    fit_score: int
    decision: str


def test_fake_client_returns_fixture_json_for_a_stage() -> None:
    client = FakeLLMClient({"assess": FIXTURE})

    result = client.complete_structured("score this", FitPreview, stage="assess", job_id=4)

    assert result == FitPreview(fit_score=81, decision="apply")
    assert client.calls == [
        {"stage": "assess", "prompt": "score this", "job_id": 4, "run_id": None}
    ]


def test_fake_client_consumes_a_list_of_responses() -> None:
    client = FakeLLMClient(
        {
            "assess": [
                {"fit_score": 10, "decision": "skip"},
                {"fit_score": 90, "decision": "apply"},
            ]
        }
    )

    first = client.complete_structured("one", FitPreview, stage="assess")
    second = client.complete_structured("two", FitPreview, stage="assess")
    third = client.complete_structured("three", FitPreview, stage="assess")

    assert first.decision == "skip"
    assert second.decision == "apply"
    assert third.decision == "apply"


def test_missing_stage_response_is_a_clear_error() -> None:
    client = FakeLLMClient({"extract": {"ok": True}})

    with pytest.raises(AssertionError, match="no response for stage 'assess'"):
        client.complete_structured("score this", FitPreview, stage="assess")


def test_fake_llm_fixture_swaps_in_the_factory(fake_llm: FakeLLMClient) -> None:
    fake_llm.set_response("assess", {"fit_score": 55, "decision": "maybe"})

    swapped = build_llm_client(settings=None, call_logger=None)  # type: ignore[arg-type]
    result = swapped.complete_structured("score this", FitPreview, stage="assess")

    assert swapped is fake_llm
    assert result.fit_score == 55


def test_fake_client_can_fail_one_call_and_continue() -> None:
    client = FakeLLMClient(
        {"assess": [LLMOutputError("bad output"), {"fit_score": 90, "decision": "apply"}]}
    )

    with pytest.raises(LLMOutputError, match="bad output"):
        client.complete_structured("one", FitPreview, stage="assess")
    assert client.complete_structured("two", FitPreview, stage="assess").fit_score == 90


@pytest.mark.parametrize("bad", [{"fit_score": "nope"}, "not json"])
def test_invalid_fake_output_raises_the_real_clients_error(bad: dict[str, str] | str) -> None:
    client = FakeLLMClient({"assess": bad})

    with pytest.raises(LLMOutputError, match="stage 'assess' is invalid"):
        client.complete_structured("score this", FitPreview, stage="assess")


def test_fake_client_records_the_prompt_version() -> None:
    client = FakeLLMClient({"assess": "ok"})
    client.complete_text("score this", stage="assess", prompt_version="assess_v1")
    assert client.calls[0]["prompt_version"] == "assess_v1"


def test_fake_client_records_the_system_prefix() -> None:
    client = FakeLLMClient({"assess": FIXTURE})
    client.complete_structured("the job", FitPreview, stage="assess", system="my profile")
    assert client.calls[0]["system"] == "my profile"
