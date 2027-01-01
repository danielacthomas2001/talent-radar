"""Write resumes in the background, one at a time, while the jobs page stays usable (S14.5).

What is running is kept in memory. If the server stops, the work is lost but any earlier
draft is unchanged, because `tailor_job()` saves only at the end.
"""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass

from talent_radar.config import ConfigError
from talent_radar.pipeline.tracking import TrackingError

logger = logging.getLogger(__name__)

WAITING = "waiting for another resume to finish"


@dataclass(frozen=True)
class Progress:
    active: bool
    message: str
    failed: bool = False


class ResumeQueue:
    """Runs `write(job_id, on_progress)` on one thread, so two jobs can't race for the budget."""

    def __init__(self, write: Callable[[int, Callable[[str], None]], None]) -> None:
        self._write = write
        self._lock = threading.Lock()
        self._progress: dict[int, Progress] = {}
        self._waiting: queue.Queue[int] = queue.Queue()
        self._thread: threading.Thread | None = None

    def start(self, job_id: int, prepare: Callable[[], None]) -> bool:
        """Queue a resume. False, without calling `prepare`, if the job already has one coming.

        `prepare` runs first and may raise to refuse, which leaves nothing queued.
        """
        with self._lock:
            before = self._progress.get(job_id)
            if before is not None and before.active:
                return False
            # Claimed before preparing, so a double click can't get past this point twice.
            busy = any(item.active for item in self._progress.values())
            self._progress[job_id] = Progress(True, WAITING if busy else "starting")
        try:
            prepare()
        except BaseException:
            with self._lock:
                del self._progress[job_id]
            raise
        self._waiting.put(job_id)
        with self._lock:
            if self._thread is None:
                # A daemon, so that Ctrl+C doesn't wait for the AI to finish.
                self._thread = threading.Thread(target=self._run, name="resumes", daemon=True)
                self._thread.start()
        return True

    def get(self, job_id: int) -> Progress | None:
        with self._lock:
            return self._progress.get(job_id)

    def active(self) -> list[int]:
        with self._lock:
            return [job_id for job_id, item in self._progress.items() if item.active]

    def _set(self, job_id: int, progress: Progress) -> None:
        with self._lock:
            self._progress[job_id] = progress

    def _run(self) -> None:
        while True:
            job_id = self._waiting.get()
            self._set(job_id, Progress(True, "starting"))
            try:
                self._write(
                    job_id, lambda step, job_id=job_id: self._set(job_id, Progress(True, step))
                )
            except (TrackingError, ConfigError) as error:
                self._set(job_id, Progress(False, str(error), failed=True))
            except Exception as error:
                logger.exception("resume failed", extra={"job_id": job_id})
                self._set(
                    job_id,
                    Progress(
                        False,
                        f"Something went wrong ({type(error).__name__}). The terminal running "
                        "the page has the details. No resume was saved, so you can try again.",
                        failed=True,
                    ),
                )
            else:
                self._set(job_id, Progress(False, "Resume ready"))
