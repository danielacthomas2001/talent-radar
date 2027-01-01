"""S14.5: writing resumes in the background, one at a time."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

import pytest

from talent_radar.pipeline.tracking import TrackingError
from talent_radar.web.generate import WAITING, Progress, ResumeQueue


def wait(resumes: ResumeQueue, job_id: int) -> Progress:
    """The job's progress once it's no longer active."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        progress = resumes.get(job_id)
        if progress is not None and not progress.active:
            return progress
        time.sleep(0.01)
    raise AssertionError("the resume never finished")


def nothing() -> None:
    pass


def test_one_resume_at_a_time_in_the_order_asked() -> None:
    started, gate = threading.Event(), threading.Event()
    written: list[int] = []

    def write(job_id: int, on_progress: Callable[[str], None]) -> None:
        on_progress("drafting")
        started.set()
        assert gate.wait(10)
        written.append(job_id)

    resumes = ResumeQueue(write)
    assert resumes.start(1, nothing)
    assert started.wait(10)
    assert resumes.start(2, nothing)

    assert resumes.get(1) == Progress(True, "drafting")
    assert resumes.get(2) == Progress(True, WAITING)
    assert resumes.active() == [1, 2]
    gate.set()
    assert wait(resumes, 2) == Progress(False, "Resume ready")
    assert written == [1, 2]
    assert resumes.active() == []


def test_a_double_click_starts_one_even_while_preparing() -> None:
    """The second click arrives before the first one's `prepare` is done."""
    written: list[int] = []
    resumes = ResumeQueue(lambda job_id, _report: written.append(job_id))
    second: list[bool] = []

    assert resumes.start(1, lambda: second.append(resumes.start(1, nothing)))

    wait(resumes, 1)
    assert second == [False]
    assert written == [1]


def test_a_refusal_queues_nothing() -> None:
    written: list[int] = []
    resumes = ResumeQueue(lambda job_id, _report: written.append(job_id))

    def refuse() -> None:
        raise TrackingError("closed")

    with pytest.raises(TrackingError):
        resumes.start(1, refuse)

    assert resumes.get(1) is None
    assert resumes.start(1, nothing)
    wait(resumes, 1)
    assert written == [1]


def test_a_failure_is_shown_and_the_next_one_still_runs() -> None:
    problems: list[Exception] = [TrackingError("budget reached"), ValueError("secret detail")]

    def write(_job_id: int, _report: Callable[[str], None]) -> None:
        if problems:
            raise problems.pop(0)

    resumes = ResumeQueue(write)

    resumes.start(1, nothing)
    assert wait(resumes, 1) == Progress(False, "budget reached", failed=True)
    resumes.start(1, nothing)
    unexpected = wait(resumes, 1)
    assert unexpected.failed and "ValueError" in unexpected.message
    assert "secret detail" not in unexpected.message
    resumes.start(1, nothing)
    assert wait(resumes, 1) == Progress(False, "Resume ready")
