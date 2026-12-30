"""Structured JSON logs with redaction of addresses and secret-looking values."""
from __future__ import annotations

import json
import logging
import re
from contextvars import ContextVar
from datetime import UTC, datetime

correlation_id: ContextVar[str] = ContextVar("correlation_id", default="-")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_SECRET = re.compile(
    r"(?i)((?:api[_-]?key|token|password|passwd|secret|authorization|cookie)[\"']?\s*[:=]\s*[\"']?)(?:bearer\s+)?[^\s\"',;}]+"
)
_KEYLIKE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|BSA[A-Za-z0-9_-]{20,})\b")
_DSN = re.compile(r"(://[^:/\s]+:)[^@\s]+@")


def redact(text: str) -> str:
    text = _DSN.sub(r"\1***@", text)
    text = _SECRET.sub(r"\1***", text)
    text = _KEYLIKE.sub("***", text)
    return _EMAIL.sub(r"***@\1", text)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "component": record.name,
            "correlation_id": correlation_id.get(),
            "message": redact(record.getMessage()),
        }
        for key, value in getattr(record, "ctx", {}).items():
            out[key] = redact(str(value))
        if record.exc_info:
            out["exception"] = redact(self.formatException(record.exc_info))[-4000:]
        return json.dumps(out, ensure_ascii=False)


def setup_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for noisy in ("httpx", "httpcore", "uvicorn.access", "pdfminer", "anthropic", "openai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def log(component: str, level: int, message: str, **ctx) -> None:
    logging.getLogger(component).log(level, message, extra={"ctx": ctx})
