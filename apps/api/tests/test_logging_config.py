"""Log redaction and settings."""

from __future__ import annotations

import json

import pytest
import structlog

from app.core.config import Settings
from app.core.logging import REDACTED, configure_logging, get_logger, redact_pii


def test_redact_drops_sensitive_keys_and_masks_values() -> None:
    event = {
        "event": "x",
        "body": "full customer message",
        "Authorization": "Bearer abc",
        "note": "contact jane.doe@example.com or +1 415 555 0100, card 4111 1111 1111 1111",
        "ticket_id": "7c1e",
    }
    out = redact_pii(None, "info", event)
    assert out["body"] == REDACTED
    assert out["Authorization"] == REDACTED
    assert "jane.doe@example.com" not in out["note"]
    assert "4111" not in out["note"]
    assert "555 0100" not in out["note"]
    assert out["ticket_id"] == "7c1e"


def test_dates_are_not_masked_as_phones() -> None:
    out = redact_pii(None, "info", {"event": "x", "note": "due 2026-12-25 10:00"})
    assert out["note"] == "due 2026-12-25 10:00"


def test_json_log_line_has_required_fields(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(Settings(app_env="test", service_name="api"))
    structlog.contextvars.bind_contextvars(request_id="req-1")
    get_logger("t").info("action.executed", amount=19.99, body="raw text")
    structlog.contextvars.clear_contextvars()
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["event"] == "action.executed"
    assert line["level"] == "info"
    assert line["service"] == "api" and line["env"] == "test"
    assert line["request_id"] == "req-1"
    assert line["body"] == REDACTED
    assert "ts" in line


def test_debug_is_refused_in_prod(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(Settings(app_env="prod", log_level="debug"))
    get_logger("t").debug("hidden")
    assert "hidden" not in capsys.readouterr().out


def test_secrets_do_not_appear_in_settings_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:topsecret@db/acsrp")
    monkeypatch.setenv("APP_ENV", "dev")
    s = Settings()
    assert s.app_env == "dev"
    assert s.database_url is not None
    assert "topsecret" not in repr(s)
    assert "topsecret" in s.database_url.get_secret_value()


def test_nested_values_and_url_passwords_are_redacted() -> None:
    out = redact_pii(
        None,
        "info",
        {
            "event": "x",
            "ctx": {"token": "abc", "who": ["jo@mail.com"]},
            "dsn": "postgresql://acsrp:topsecret@db:5432/acsrp",
        },
    )
    assert out["ctx"]["token"] == REDACTED
    assert out["ctx"]["who"] == ["<EMAIL>"]
    assert "topsecret" not in out["dsn"]
    assert out["dsn"].startswith("postgresql://acsrp:***@db")


def test_stdlib_and_server_logs_are_json_and_redacted(capsys: pytest.CaptureFixture[str]) -> None:
    import logging

    configure_logging(Settings(app_env="test"))
    try:
        raise ConnectionError("cannot reach postgresql://u:hunter2@db for jo@mail.com")
    except ConnectionError:
        logging.getLogger("uvicorn.error").exception("Exception in ASGI application")
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["event"] == "Exception in ASGI application"
    assert line["level"] == "error"
    assert "ConnectionError" in line["exception"]
    assert "hunter2" not in line["exception"] and "jo@mail.com" not in line["exception"]


def test_uppercase_env_values_are_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    monkeypatch.setenv("APP_ENV", "PROD")
    s = Settings()
    assert s.log_level == "info" and s.is_prod
