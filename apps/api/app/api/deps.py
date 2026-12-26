"""Request dependencies: the principal, the tenant context and a tenant-scoped database session
(LLD §3.1, §4.3, §16).

`get_principal` verifies the Bearer access token, then checks Redis for revocation and a newer
perms_ver. The tenant is the token's `tid` claim. These are dependencies rather than ASGI
middleware so that only the routes that need a principal pay for the checks.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Annotated, Any

import structlog
from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AuthError, Forbidden, ServiceUnavailable
from app.core.logging import get_logger
from app.core.security import rbac
from app.core.security.sessions import SessionStore
from app.core.security.tokens import AccessClaims, AccessTokens, InvalidToken
from app.db.models import Tenant
from app.db.tenant import tenant_session

# Looks up a tenant's home region; None if the tenant does not exist.
RegionLookup = Callable[[uuid.UUID], Awaitable[str | None]]
log = get_logger(__name__)


@dataclass(frozen=True)
class Principal(AccessClaims):
    """The verified caller: token claims plus the permissions its roles grant (§16.3)."""

    permissions: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def from_claims(cls, claims: AccessClaims) -> Principal:
        fields = {name: getattr(claims, name) for name in AccessClaims.__dataclass_fields__}
        return cls(**fields, permissions=rbac.permissions_for(claims.roles))


def _unauthorized() -> AuthError:
    return AuthError(headers={"WWW-Authenticate": "Bearer"})


async def get_principal(request: Request) -> Principal:
    tokens: AccessTokens | None = request.app.state.access_tokens
    sessions: SessionStore | None = request.app.state.sessions
    if tokens is None or sessions is None:
        raise ServiceUnavailable("Authentication is not configured")
    scheme, _, credentials = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not credentials:
        raise _unauthorized()
    try:
        claims = tokens.verify(credentials.strip())
    except InvalidToken as exc:
        log.info("auth.access_token_rejected", reason=str(exc))
        raise _unauthorized() from exc
    try:
        revoked, perms_ver = await sessions.access_state(
            claims.jti, claims.user_id, claims.family_id
        )
    except Exception as exc:  # Redis down: fail closed
        log.warning("auth.session_store_unavailable", error_type=type(exc).__name__)
        raise ServiceUnavailable("Authentication is unavailable") from exc
    # Logged out, session revoked or ended, or roles changed since issue.
    if revoked or claims.perms_ver < perms_ver:
        raise _unauthorized()
    principal = Principal.from_claims(claims)
    request.state.principal = principal
    structlog.contextvars.bind_contextvars(user_id=str(claims.user_id))
    return principal


REQUIRED_PERMISSIONS = "__acsrp_permissions__"


def require(*perms: str) -> Callable[..., Awaitable[Principal]]:
    """Route dependency: the principal must hold every permission in `perms` (§16.4).

    @router.get("/tickets", dependencies=[Depends(require("tickets:read"))])
    async def list_tickets(p: Annotated[Principal, Depends(require("tickets:read"))]): ...
    """
    if not perms:
        raise ValueError("require() needs at least one permission")
    rbac.missing(frozenset(), *perms)  # unknown codes fail at import time, not per request

    async def dependency(
        principal: Annotated[Principal, Depends(get_principal)],
    ) -> Principal:
        rbac.ensure(principal.permissions, *perms)
        return principal

    marked: Any = dependency
    setattr(marked, REQUIRED_PERMISSIONS, perms)  # read by the route coverage test
    return dependency


def sessionmaker_from(request: Request) -> async_sessionmaker[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] | None = request.app.state.db_sessionmaker
    if factory is None:
        raise ServiceUnavailable("The database is not configured")
    return factory


class TenantRegions:
    """Caches tenant regions. A tenant's region is immutable (HLD §14.4), so entries never go
    stale; unknown tenants are not cached, so a tenant created later is found."""

    def __init__(self, factory: async_sessionmaker[AsyncSession], max_size: int = 10_000) -> None:
        self._factory = factory
        self._max_size = max_size
        self._regions: dict[uuid.UUID, str] = {}

    async def __call__(self, tenant_id: uuid.UUID) -> str | None:
        if (region := self._regions.get(tenant_id)) is not None:
            return region
        # RLS on tenants shows the app only the row of the tenant its transaction is scoped to.
        async with tenant_session(self._factory, tenant_id) as session:
            region = await session.scalar(select(Tenant.region).where(Tenant.id == tenant_id))
        if region is not None and len(self._regions) < self._max_size:
            self._regions[tenant_id] = region
        return region


def region_lookup(request: Request) -> RegionLookup:
    lookup: RegionLookup | None = request.app.state.tenant_regions
    if lookup is None:
        raise ServiceUnavailable("The database is not configured")
    return lookup


async def current_tenant(
    request: Request,
    principal: Annotated[Principal, Depends(get_principal)],
    regions: Annotated[RegionLookup, Depends(region_lookup)],
) -> uuid.UUID:
    """The caller's tenant, checked against this cell's region. Binds it to the log context."""
    tenant_id = principal.tenant_id
    settings: Settings = request.app.state.settings
    region = await regions(tenant_id)
    if region is None:
        raise _unauthorized()
    if region != settings.cell_region:
        # Residency: a tenant's data lives only in its home cell (HLD §14.4).
        raise Forbidden("This tenant is served from another region")
    structlog.contextvars.bind_contextvars(tenant_id=str(tenant_id))
    return tenant_id


async def tenant_db(
    tenant_id: Annotated[uuid.UUID, Depends(current_tenant)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(sessionmaker_from)],
) -> AsyncIterator[AsyncSession]:
    """A session scoped to the caller's tenant. Services own the transactions (§3.1)."""
    async with tenant_session(factory, tenant_id) as session:
        yield session


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]
TenantId = Annotated[uuid.UUID, Depends(current_tenant)]
TenantDB = Annotated[AsyncSession, Depends(tenant_db)]
