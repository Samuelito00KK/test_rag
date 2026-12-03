"""Logging strutturato thread-safe con redaction automatica dei segreti."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"AIza[0-9A-Za-z\-_]{20,}"), "[REDACTED_GEMINI_KEY]"),
    (re.compile(r"sk-[A-Za-z0-9\-_]{16,}"), "[REDACTED_OPENAI_KEY]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1[REDACTED_TOKEN]"),
    (
        re.compile(r"(?i)(api[_-]?key\s*[=:]\s*['\"]?)[^'\"\s,;]+"),
        r"\1[REDACTED]",
    ),
)

_STANDARD_RECORD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "thread",
        "threadName",
        "taskName",
    }
)


def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Maschera chiavi API, token Bearer e segreti espliciti da qualsiasi stringa."""
    masked = text
    for secret in extra_secrets:
        cleaned = (secret or "").strip()
        if len(cleaned) >= 6 and cleaned in masked:
            masked = masked.replace(cleaned, "[REDACTED_SECRET]")
    for pattern, replacement in _SECRET_PATTERNS:
        masked = pattern.sub(replacement, masked)
    return masked


def hash_query_for_log(query: str) -> str:
    """Restituisce un identificatore anonimizzato (12 hex char) della query."""
    return hashlib.sha256(query.strip().encode("utf-8")).hexdigest()[:12]


class JsonLogFormatter(logging.Formatter):
    """Formatter JSON compatto con redaction integrata."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact_secrets(record.getMessage()),
        }
        for key, value in record.__dict__.items():
            if key in _STANDARD_RECORD_ATTRS or key.startswith("_"):
                continue
            payload[key] = (
                redact_secrets(value) if isinstance(value, str) else value
            )
        if record.exc_info:
            payload["exc"] = redact_secrets(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


class TextLogFormatter(logging.Formatter):
    """Formatter testuale leggibile con redaction integrata."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
        msg = redact_secrets(record.getMessage())
        extras = {
            k: (redact_secrets(v) if isinstance(v, str) else v)
            for k, v in record.__dict__.items()
            if k not in _STANDARD_RECORD_ATTRS and not k.startswith("_")
        }
        suffix = f" | {json.dumps(extras, ensure_ascii=False)}" if extras else ""
        base = f"[{ts}] {record.levelname} {record.name}: {msg}{suffix}"
        if record.exc_info:
            base += "\n" + redact_secrets(self.formatException(record.exc_info))
        return base


def configure_logging(level: str = "INFO", fmt: str = "json") -> logging.Logger:
    """Configura il logger di pacchetto `rag_it` su stderr."""
    logger = logging.getLogger("rag_it")
    resolved_level = getattr(logging, level.strip().upper(), logging.INFO)
    logger.setLevel(resolved_level)
    logger.propagate = False

    handler = logging.StreamHandler(sys.stderr)
    handler.setLevel(resolved_level)
    if fmt.strip().lower() == "text":
        handler.setFormatter(TextLogFormatter())
    else:
        handler.setFormatter(JsonLogFormatter())

    logger.handlers.clear()
    logger.addHandler(handler)
    return logger


def get_logger(name: str) -> logging.Logger:
    """Restituisce un logger figlio sotto il namespace `rag_it`."""
    if not logging.getLogger("rag_it").handlers:
        configure_logging()
    return logging.getLogger(name)
