import json
import logging
import os
import sys
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

LOG_FORMAT_ENV_VAR = "KAKUREMINO_LOG_FORMAT"
LOG_LEVEL_ENV_VAR = "KAKUREMINO_LOG_LEVEL"

# Set per API request (middleware) and per proxied request, so their log lines can be correlated.
trace_id: ContextVar[str | None] = ContextVar("trace_id", default=None)


def safe_url(url: str) -> str:
    """Without credentials (`user:pass@`)."""
    parts = urlsplit(url)
    if "@" not in parts.netloc:
        return url
    return urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))


def fields(**values: Any) -> dict[str, Any]:
    """Structured fields for a log call: `logger.info("fetched", extra=fields(url=...))`."""
    return {"fields": values}


class JSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if current := trace_id.get():
            entry["trace_id"] = current
        entry.update(getattr(record, "fields", {}))
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        extra = dict(getattr(record, "fields", {}))
        if current := trace_id.get():
            extra["trace_id"] = current
        if extra:
            line += " " + " ".join(
                f"{k}={json.dumps(v, default=str)}" for k, v in extra.items()
            )
        return line


def configure_logging() -> None:
    log_format = os.environ.get(LOG_FORMAT_ENV_VAR, "json").lower()
    if log_format not in ("json", "text"):
        raise ValueError(
            f"{LOG_FORMAT_ENV_VAR} must be 'json' or 'text', not {log_format!r}"
        )
    level = os.environ.get(LOG_LEVEL_ENV_VAR, "INFO").upper()

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JSONFormatter() if log_format == "json" else TextFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    # uvicorn's loggers bring their own handlers when it configures logging; let them use ours.
    for name in ("uvicorn", "uvicorn.error"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True
    # Kakuremino logs requests itself; uvicorn's access log would repeat them with the raw path,
    # which can contain an API key (/flaresolverr/<key>/v1).
    access = logging.getLogger("uvicorn.access")
    access.handlers = []
    access.propagate = False
