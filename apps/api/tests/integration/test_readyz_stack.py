"""Readiness against the real local stack (infra/compose).

Run from apps/api with the stack up and the connection strings exported, for example:
  export DATABASE_URL=postgresql+asyncpg://acsrp:<pw>@localhost:5433/acsrp
  export REDIS_URL=redis://:<pw>@localhost:6379/0
  export QDRANT_API_KEY=<key>
  uv run pytest -m integration
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app

pytestmark = pytest.mark.integration


@pytest.mark.skipif(
    not (os.environ.get("DATABASE_URL") and os.environ.get("REDIS_URL")),
    reason="DATABASE_URL and REDIS_URL must point at the local stack",
)
def test_readyz_against_local_stack() -> None:
    app = create_app(Settings(app_env="test"))
    with TestClient(app) as c:
        r = c.get("/readyz")
    assert r.status_code == 200, r.json()
    assert {k: v["status"] for k, v in r.json()["checks"].items()} == {
        "postgres": "ok",
        "redis": "ok",
        "qdrant": "ok",
    }
