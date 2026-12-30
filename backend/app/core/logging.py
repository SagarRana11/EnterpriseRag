"""Structured JSON logging and the security-event logger (FR-FND-13).
Never log secrets or full document content (conventions: Security)."""

import json
import logging
from datetime import UTC, datetime
from typing import Any

SECURITY_LOGGER = "security"
# NFR-PII-04: below WARNING these write chat messages, document text and file names.
_TALKATIVE = ("docling", "docling_core", "nemoguardrails", "presidio-analyzer")

# LogRecord attributes that are plumbing, not caller-supplied `extra` fields.
_RESERVED = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _RESERVED:
                # Never let an extra overwrite a core field.
                payload[key if key not in payload else f"extra_{key}"] = value
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


class _SecurityEventFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.event_type = "security"
        return True


def configure_logging(level: str) -> None:
    """Route all logs, arq's included, through one JSON handler on the root logger."""
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
    for name in _TALKATIVE:
        logging.getLogger(name).setLevel(logging.WARNING)
    # arq's CLI attaches its own handler; drop it so lines are not printed twice (TD-0010).
    arq_logger = logging.getLogger("arq")
    arq_logger.handlers.clear()
    arq_logger.propagate = True


logging.getLogger(SECURITY_LOGGER).addFilter(_SecurityEventFilter())


def security_logger() -> logging.Logger:
    """Logger for security events (auth failures, permission denials); tags event_type=security.
    Use this logger itself: its filter does not apply to child loggers like `security.auth`."""
    return logging.getLogger(SECURITY_LOGGER)
