"""Liveness and readiness probes."""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from app.api.health import NotConfigured
from app.core.config import Settings
from app.main import create_app


def test_healthz_is_ok_and_needs_no_dependencies(settings: Settings) -> None:
    async def broken() -> None:
        raise RuntimeError("db down")

    app = create_app(settings, readiness_checks={"postgres": broken})
    with TestClient(app) as c:
        r = c.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "version": settings.version}


def test_readyz_ok_when_all_checks_pass(client: TestClient) -> None:
    r = client.get("/readyz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ready"
    assert {k: v["status"] for k, v in body["checks"].items()} == {
        "postgres": "ok",
        "redis": "ok",
        "qdrant": "ok",
    }


def test_readyz_503_and_hides_error_text(settings: Settings) -> None:
    async def ok() -> None:
        return None

    async def broken() -> None:
        raise ConnectionError("password=hunter2 host=10.0.0.5")

    async def missing() -> None:
        raise NotConfigured

    app = create_app(
        settings, readiness_checks={"postgres": broken, "redis": missing, "qdrant": ok}
    )
    with TestClient(app) as c:
        r = c.get("/readyz")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["postgres"]["status"] == "error"
    assert body["checks"]["redis"]["status"] == "not_configured"
    assert body["checks"]["qdrant"]["status"] == "ok"
    assert "hunter2" not in r.text and "10.0.0.5" not in r.text


def test_readyz_times_out_slow_checks() -> None:
    async def slow() -> None:
        await asyncio.sleep(5)

    settings = Settings(app_env="test", readiness_timeout_s=0.05)
    app = create_app(settings, readiness_checks={"postgres": slow})
    with TestClient(app) as c:
        r = c.get("/readyz")
    assert r.status_code == 503
    assert r.json()["checks"]["postgres"]["status"] == "timeout"


def test_default_checks_report_not_configured_without_urls(settings: Settings) -> None:
    from app.api.health import default_checks, run_checks

    checks = default_checks(settings)
    results = asyncio.run(run_checks({k: checks[k] for k in ("postgres", "redis")}, 1.0))
    assert results["postgres"]["status"] == "not_configured"
    assert results["redis"]["status"] == "not_configured"


def test_readyz_reuses_a_recent_result(settings: Settings) -> None:
    calls = 0

    async def counted() -> None:
        nonlocal calls
        calls += 1

    app = create_app(settings, readiness_checks={"postgres": counted})
    with TestClient(app) as c:
        c.get("/readyz")
        c.get("/readyz")
    assert calls == 1
