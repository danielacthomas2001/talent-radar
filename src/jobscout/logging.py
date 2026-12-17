"""Structured JSON logging.

Each log line is one JSON object with `timestamp`, `level`, `logger` and `message`, plus any
fields passed through `extra=`, e.g. `log.info("fetched", extra={"stage": "ingest", "count": 3})`.
"""

import json
import logging
import sys
from datetime import UTC, datetime
from typing import IO, Any

_RECORD_ATTRIBUTES = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {
    "message",
    "asctime",
    "taskName",
}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _RECORD_ATTRIBUTES and not key.startswith("_"):
                entry[key] = value
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


def configure_logging(verbose: bool = False, stream: IO[str] | None = None) -> None:
    """Send JSON logs to stderr (or `stream`): DEBUG and up if `verbose`, else INFO and up."""
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
