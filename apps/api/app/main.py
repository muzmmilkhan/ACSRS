"""FastAPI application factory (LLD §3.1).

Run locally:  uv run uvicorn app.main:app --reload
In the image: gunicorn app.main:app -k uvicorn_worker.UvicornWorker (LLD §25.1)
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

import redis.asyncio as aioredis
from fastapi import FastAPI

from app import __version__
from app.api.deps import TenantRegions
from app.api.health import Check, ReadinessCache, default_checks
from app.api.health import router as health_router
from app.api.v1.admin_api_keys import router as admin_api_keys_router
from app.api.v1.audit import router as audit_router
from app.api.v1.auth import jwks_router
from app.api.v1.auth import router as auth_router
from app.api.v1.channels_email import router as email_router
from app.api.v1.tickets import router as tickets_router
from app.api.v1.widget import router as widget_router
from app.api.v1.widget import ws_router as widget_ws_router
from app.core.config import Settings, get_settings
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging, get_logger
from app.core.middleware import RequestContextMiddleware
from app.core.rate_limit import RateLimiter
from app.core.security.api_keys import ApiKeyAuthenticator
from app.core.security.keys import KeyConfigError, KeySet, load_keyset
from app.core.security.oidc import OidcVerifier
from app.core.security.sessions import SessionStore
from app.core.security.tokens import AccessTokens
from app.core.widget_cors import WidgetCorsMiddleware
from app.db.session import create_engine, session_factory
from app.services.api_keys import PostgresApiKeyDirectory
from app.services.audit import PostgresAuditRecorder
from app.services.auth import AuthService, PostgresStaffDirectory

API_PREFIX = "/api/v1"


def _configure_auth(app: FastAPI, settings: Settings, keyset: KeySet | None, log: Any) -> None:
    """Sets app.state.{keyset, access_tokens, sessions, api_keys, auth_service}; None where not
    configured.

    Verifying access tokens needs the keys and Redis; login also needs the IdP and Postgres.
    Endpoints whose parts are missing answer 503.
    """
    if keyset is None:
        try:
            keyset = load_keyset(settings)
        except KeyConfigError as exc:
            log.warning("auth.not_configured", reason=str(exc))
            keyset = None
    app.state.keyset = keyset
    app.state.access_tokens = (
        AccessTokens(
            keyset,
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            ttl_s=settings.access_token_ttl_s,
        )
        if keyset is not None
        else None
    )
    app.state.sessions = (
        SessionStore(app.state.redis, refresh_ttl_s=settings.refresh_token_ttl_s)
        if app.state.redis is not None
        else None
    )
    app.state.audit = (
        PostgresAuditRecorder(app.state.db_sessionmaker)
        if app.state.db_sessionmaker is not None
        else None
    )
    app.state.rate_limiter = RateLimiter(app.state.redis) if app.state.redis is not None else None
    app.state.api_keys = (
        ApiKeyAuthenticator(PostgresApiKeyDirectory(app.state.db_sessionmaker))
        if app.state.db_sessionmaker is not None
        else None
    )
    app.state.auth_service = None
    parts = (app.state.access_tokens, app.state.sessions, app.state.db_sessionmaker)
    if settings.oidc_issuer and settings.oidc_audience and all(p is not None for p in parts):
        app.state.auth_service = AuthService(
            oidc=OidcVerifier(
                settings.oidc_issuer,
                settings.oidc_audience,
                required_amr=settings.oidc_required_amr,
            ),
            directory=PostgresStaffDirectory(app.state.db_sessionmaker),
            tokens=app.state.access_tokens,
            sessions=app.state.sessions,
            regions=app.state.tenant_regions,
            cell_region=settings.cell_region,
            audit=app.state.audit,
        )


def create_app(
    settings: Settings | None = None,
    readiness_checks: Mapping[str, Check] | None = None,
    keyset: KeySet | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)
    log = get_logger("app")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        log.info("app.startup", version=settings.version, cell_region=settings.cell_region)
        yield
        if app.state.auth_service is not None:
            await app.state.auth_service.oidc.aclose()
        if app.state.redis is not None:
            await app.state.redis.aclose()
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
    app.state.redis = (
        aioredis.from_url(
            settings.redis_url.get_secret_value(), max_connections=settings.redis_max_connections
        )
        if settings.redis_url is not None
        else None
    )
    _configure_auth(app, settings, keyset, log)

    install_error_handlers(app, settings)
    app.add_middleware(RequestContextMiddleware, error_type_base=settings.error_type_base)
    # Outermost, so error responses and 429s carry the CORS headers too.
    app.add_middleware(WidgetCorsMiddleware, prefix=f"{API_PREFIX}/widget")
    app.include_router(health_router)
    app.include_router(jwks_router)
    app.include_router(auth_router, prefix=API_PREFIX)
    app.include_router(admin_api_keys_router, prefix=API_PREFIX)
    app.include_router(audit_router, prefix=API_PREFIX)
    app.include_router(tickets_router, prefix=API_PREFIX)
    app.include_router(widget_router, prefix=API_PREFIX)
    app.include_router(widget_ws_router, prefix=API_PREFIX)
    app.include_router(email_router, prefix=API_PREFIX)
    return app


app = create_app()
