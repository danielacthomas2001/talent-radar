import io
import json
import logging
from collections.abc import Iterator

import pytest

from talent_radar.logging import configure_logging


@pytest.fixture
def stream() -> Iterator[io.StringIO]:
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    buffer = io.StringIO()
    yield buffer
    root.handlers, root.level = saved_handlers, saved_level


def lines(buffer: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in buffer.getvalue().splitlines()]


def test_log_line_is_json_with_core_fields(stream: io.StringIO) -> None:
    configure_logging(stream=stream)
    logging.getLogger("talent_radar.test").info("hello %s", "world")

    (entry,) = lines(stream)
    assert entry["message"] == "hello world"
    assert entry["level"] == "INFO"
    assert entry["logger"] == "talent_radar.test"
    assert "T" in entry["timestamp"] and entry["timestamp"].endswith("+00:00")
    assert "stage" not in entry


def test_stage_and_extra_fields_are_included(stream: io.StringIO) -> None:
    configure_logging(stream=stream)
    logging.getLogger("talent_radar.test").info("fetched", extra={"stage": "ingest", "count": 3})

    (entry,) = lines(stream)
    assert entry["stage"] == "ingest"
    assert entry["count"] == 3


def test_debug_only_when_verbose(stream: io.StringIO) -> None:
    log = logging.getLogger("talent_radar.test")

    configure_logging(stream=stream)
    log.debug("hidden")
    configure_logging(verbose=True, stream=stream)
    log.debug("shown")

    assert [entry["message"] for entry in lines(stream)] == ["shown"]


def test_exception_is_included(stream: io.StringIO) -> None:
    configure_logging(stream=stream)
    try:
        raise ValueError("boom")
    except ValueError:
        logging.getLogger("talent_radar.test").exception("failed", extra={"stage": "score"})

    (entry,) = lines(stream)
    assert entry["level"] == "ERROR"
    assert entry["stage"] == "score"
    assert "ValueError: boom" in entry["exception"]


def test_non_json_values_are_stringified(stream: io.StringIO) -> None:
    configure_logging(stream=stream)
    logging.getLogger("talent_radar.test").info("odd", extra={"value": object()})

    (entry,) = lines(stream)
    assert entry["value"].startswith("<object object")
