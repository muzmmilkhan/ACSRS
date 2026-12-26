"""Liveness and readiness probes (LLD §7.2).

- `/healthz`: the process is up. No dependency calls, so a slow database never
  gets a healthy pod restarted.
- `/readyz`: Postgres, Redis and Qdrant all answer within the timeout. Returns
  503 otherwise, so the load balancer stops sending traffic. The response names
  each check and its status, never connection strings or error text.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import asyncpg
import httpx
import redis.asyncio as aioredis
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.core.config import Settings
from app.core.logging import get_logger

Check = Callable[[], Awaitable[None]]
log = get_logger(__name__)
router = APIRouter(tags=["health"])


class NotConfigured(Exception):
    """The dependency has no connection settings."""


class UnsafeDatabaseRole(Exception):
    """The API's database role could get around row-level security (LLD §4.3)."""


# The local compose user is a superuser; anywhere else the API must connect as an app_role login.
_UNSAFE_ROLE_ALLOWED_ENVS = frozenset({"local", "test"})

# Unsafe: superuser, BYPASSRLS, not in app_role, or owner of tables (an owner skips any table
# that lacks FORCE ROW LEVEL SECURITY).
UNSAFE_ROLE_QUERY = """
SELECT r.rolsuper OR r.rolbypassrls
    OR NOT pg_has_role(current_user, 'app_role', 'MEMBER')
    OR EXISTS (SELECT 1 FROM pg_class c
               WHERE c.relowner = r.oid AND c.relnamespace = 'public'::regnamespace)
FROM pg_roles r WHERE r.rolname = current_user
"""


def default_checks(settings: Settings) -> dict[str, Check]:
    async def postgres() -> None:
        if settings.database_url is None:
            raise NotConfigured
        dsn = settings.database_url.get_secret_value().replace(
            "postgresql+asyncpg://", "postgresql://"
        )
        conn = await asyncpg.connect(dsn, timeout=settings.readiness_timeout_s)
        try:
            if settings.app_env in _UNSAFE_ROLE_ALLOWED_ENVS:
                await conn.fetchval("SELECT 1")
            elif await conn.fetchval(UNSAFE_ROLE_QUERY):
                raise UnsafeDatabaseRole
        finally:
            conn.terminate()  # synchronous, so it also runs when the check is cancelled

    async def redis() -> None:
        if settings.redis_url is None:
            raise NotConfigured
        client = aioredis.from_url(
            settings.redis_url.get_secret_value(),
            socket_connect_timeout=settings.readiness_timeout_s,
            socket_timeout=settings.readiness_timeout_s,
        )
        try:
            await client.ping()
        finally:
            await asyncio.shield(client.aclose())

    async def qdrant() -> None:
        headers = {}
        if settings.qdrant_api_key is not None:
            headers["api-key"] = settings.qdrant_api_key.get_secret_value()
        async with httpx.AsyncClient(timeout=settings.readiness_timeout_s) as client:
            response = await client.get(
                f"{settings.qdrant_url.rstrip('/')}/readyz", headers=headers
            )
            response.raise_for_status()

    return {"postgres": postgres, "redis": redis, "qdrant": qdrant}


async def run_checks(checks: Mapping[str, Check], timeout_s: float) -> dict[str, dict[str, Any]]:
    async def one(name: str, check: Check) -> tuple[str, dict[str, Any]]:
        start = time.perf_counter()
        try:
            await asyncio.wait_for(check(), timeout=timeout_s)
            status = "ok"
        except NotConfigured:
            status = "not_configured"
        except TimeoutError:
            status = "timeout"
        except Exception as exc:  # any failure means "not ready"; details go to the log only
            log.warning("readiness.check_failed", check=name, error_type=type(exc).__name__)
            status = "error"
        return name, {
            "status": status,
            "latency_ms": round((time.perf_counter() - start) * 1000, 1),
        }

    results = await asyncio.gather(*(one(n, c) for n, c in checks.items()))
    return dict(results)


@router.get("/healthz", include_in_schema=False)
async def healthz(request: Request) -> dict[str, str]:
    settings: Settings = request.app.state.settings
    return {"status": "ok", "version": settings.version}


class ReadinessCache:
    """Shares one run of the checks between concurrent probes and reuses it for a short time."""

    def __init__(self, ttl_s: float) -> None:
        self.ttl_s = ttl_s
        self._lock = asyncio.Lock()
        self._at = 0.0
        self._results: dict[str, dict[str, Any]] | None = None

    async def get(self, checks: Mapping[str, Check], timeout_s: float) -> dict[str, dict[str, Any]]:
        async with self._lock:
            now = time.monotonic()
            if self._results is None or now - self._at >= self.ttl_s:
                self._results = await run_checks(checks, timeout_s)
                self._at = time.monotonic()
            return self._results


@router.get("/readyz", include_in_schema=False)
async def readyz(request: Request) -> JSONResponse:
    settings: Settings = request.app.state.settings
    checks: Mapping[str, Check] = request.app.state.readiness_checks
    cache: ReadinessCache = request.app.state.readiness_cache
    results = await cache.get(checks, settings.readiness_timeout_s)
    ready = all(r["status"] == "ok" for r in results.values())
    return JSONResponse(
        {"status": "ready" if ready else "not_ready", "checks": results},
        status_code=200 if ready else 503,
    )
