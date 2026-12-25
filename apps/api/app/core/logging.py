"""Structured JSON logging with structlog (LLD §20.1).

Rules: no raw message bodies at any level; PII-looking values are redacted;
`debug` is refused in prod. Request-scoped fields (request_id, tenant_id, ...)
are bound with `structlog.contextvars`. Records from the standard library
(uvicorn, gunicorn, libraries) go through the same processors, so tracebacks
are JSON and redacted too.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog

from app.core.config import Settings

# Keys whose values are never logged.
SENSITIVE_KEYS = frozenset(
    {
        "authorization",
        "api_key",
        "body",
        "cookie",
        "message",
        "password",
        "refresh_token",
        "secret",
        "text",
        "token",
    }
)
REDACTED = "[redacted]"
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_PHONE = re.compile(r"(?<![\w-])\+\d[\d ().-]{7,}\d(?!\w)")
_URL_CREDENTIALS = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^:/@\s]*:)[^@\s]+@", re.IGNORECASE)
# Loggers owned by the servers: route them to the root handler instead of their own.
_SERVER_LOGGERS = (
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
    "gunicorn.error",
    "gunicorn.access",
)


def _scrub(value: str) -> str:
    value = _URL_CREDENTIALS.sub(r"\1***@", value)
    value = _EMAIL.sub("<EMAIL>", value)
    value = _CARD.sub("<CARD>", value)
    return _PHONE.sub("<PHONE>", value)


def _redact(key: str | None, value: Any) -> Any:
    if key is not None and key.lower() in SENSITIVE_KEYS:
        return REDACTED
    if isinstance(value, str):
        return _scrub(value)
    if isinstance(value, dict):
        return {k: _redact(str(k), v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_redact(None, v) for v in value]
    return value


def redact_pii(_: Any, __: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """structlog processor: drop sensitive keys, mask emails, cards, phones and URL passwords.

    Runs after the exception is rendered, so tracebacks are scrubbed as well. This is a safety
    net for logs only; the LLM gateway has its own, stricter masker (LLD §10.3).
    """
    for key in list(event_dict):
        event_dict[key] = _redact(key, event_dict[key])
    return event_dict


def configure_logging(settings: Settings) -> None:
    level_name = settings.log_level
    if settings.is_prod and level_name == "debug":
        level_name = "info"  # debug is disabled in prod (LLD §20.1)
    level = getattr(logging, level_name.upper())

    shared: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True, key="ts"),
        _static_fields(settings),
    ]
    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *shared,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=False,
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.format_exc_info,
            redact_pii,
            structlog.processors.JSONRenderer(),
        ],
    )
    handler = _StdoutHandler()
    handler.setFormatter(formatter)
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    for name in _SERVER_LOGGERS:
        server_logger = logging.getLogger(name)
        server_logger.handlers = []
        server_logger.propagate = True
    # The app writes its own access line (middleware); the servers' would duplicate it.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("gunicorn.access").setLevel(logging.WARNING)


class _StdoutHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """Writes to whatever `sys.stdout` is at emit time (test capture, reloads)."""

    def __init__(self) -> None:
        super().__init__(sys.stdout)

    @property
    def stream(self) -> Any:
        return sys.stdout

    @stream.setter
    def stream(self, _: Any) -> None:
        pass


def _static_fields(settings: Settings) -> Any:
    def add(_: Any, __: str, event_dict: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
        event_dict.setdefault("service", settings.service_name)
        event_dict.setdefault("env", settings.app_env)
        return event_dict

    return add


def get_logger(name: str | None = None) -> Any:
    return structlog.get_logger(name)
