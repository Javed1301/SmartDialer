"""Structured logging with correlation ID propagation and PII scrubbing."""
import json
import logging
import re
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Dict

correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="-")

# Scrub phone-like digit sequences (7+ digits with optional +, spaces, dashes, parens)
_PHONE_PATTERN = re.compile(r"(?<!\w)\+?\d[\d\s\-()]{6,}\d(?!\w)")


def scrub_pii(message: str) -> str:
    """Redact phone-number-like sequences from log strings."""
    return _PHONE_PATTERN.sub("[REDACTED_PHONE]", message)


class PIIScrubbingFilter(logging.Filter):
    """Logging filter that redacts phone numbers from formatted log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            scrubbed = scrub_pii(rendered)
            if scrubbed != rendered:
                record.msg = scrubbed
                record.args = ()
        except Exception:
            pass
        record.correlation_id = correlation_id_var.get()
        return True


class JSONLogFormatter(logging.Formatter):
    """Emit structured single-line JSON log entries suitable for cloud log aggregators."""

    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "correlation_id": getattr(record, "correlation_id", "-"),
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO", log_format: str = "text") -> None:
    """Configure root logger once with PII scrubbing and optional JSON output."""
    root = logging.getLogger()
    root.setLevel(level.upper())

    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(PIIScrubbingFilter())
    if log_format.strip().lower() == "json":
        handler.setFormatter(JSONLogFormatter())
    else:
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s [%(correlation_id)s] %(name)s: %(message)s"
            )
        )

    root.handlers.clear()
    root.addHandler(handler)
