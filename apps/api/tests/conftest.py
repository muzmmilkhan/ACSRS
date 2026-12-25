"""Shared fixtures: an app with fake readiness checks, so unit tests need no services."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.api.health import Check
from app.core.config import Settings
from app.main import create_app


async def ok() -> None:
    return None


@pytest.fixture
def settings() -> Settings:
    return Settings(app_env="test")


@pytest.fixture
def checks() -> dict[str, Check]:
    return {"postgres": ok, "redis": ok, "qdrant": ok}


@pytest.fixture
def client(settings: Settings, checks: dict[str, Check]) -> Iterator[TestClient]:
    app = create_app(settings, readiness_checks=checks)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
