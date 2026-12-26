"""FastAPI application factory (LLD §3.1).

Run locally:  uv run uvicorn app.main:app --reload
In the image: gunicorn app.main:app -k uvicorn_worker.UvicornWorker (LLD §25.1)
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import __version__
from app.api.deps import TenantRegions
from app.api.health import Check, ReadinessCache, default_checks
from app.api.health import router as health_router
from app.core.config import Settings, get_settings
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestContextMiddleware
from app.db.session import create_engine, session_factory

API_PREFIX = "/api/v1"


def create_app(
    settings: Settings | None = None,
    readiness_checks: Mapping[str, Check] | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)
    log = get_logger("app")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        log.info("app.startup", version=settings.version, cell_region=settings.cell_region)
        yield
        if engine is not None:
            await engine.dispose()
        log.info("app.shutdown")

    app = FastAPI(
        title="ACSRP API",
        version=__version__,
        lifespan=lifespan,
        openapi_url=None if settings.is_prod else f"{API_PREFIX}/openapi.json",
        docs_url=None if settings.is_prod else f"{API_PREFIX}/docs",
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.readiness_checks = (
        readiness_checks if readiness_checks is not None else default_checks(settings)
    )
    app.state.readiness_cache = ReadinessCache(settings.readiness_cache_s)

    # The engine connects lazily, so the app starts even when Postgres is not up yet.
    engine = create_engine(settings) if settings.database_url is not None else None
    app.state.db_engine = engine
    app.state.db_sessionmaker = session_factory(engine) if engine is not None else None
    app.state.tenant_regions = (
        TenantRegions(app.state.db_sessionmaker) if app.state.db_sessionmaker else None
    )

    install_error_handlers(app, settings)
    app.add_middleware(RequestContextMiddleware, error_type_base=settings.error_type_base)
    app.include_router(health_router)
    # Versioned routers (tickets, approvals, ...) are mounted under API_PREFIX from P1-09 on.
    return app


app = create_app()
