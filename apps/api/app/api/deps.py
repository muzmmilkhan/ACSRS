"""Request dependencies: the tenant context and a tenant-scoped database session (LLD §3.1, §4.3).

The tenant comes from the authenticated principal: from P1-04 on, authentication sets
`request.state.tenant_id` from the access JWT `tid` claim (§16.1). It is a dependency rather than
ASGI middleware because authentication itself runs as a dependency, after middleware.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated

import structlog
from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AuthError, Forbidden, ServiceUnavailable
from app.db.models import Tenant
from app.db.tenant import tenant_session

# Looks up a tenant's home region; None if the tenant does not exist.
RegionLookup = Callable[[uuid.UUID], Awaitable[str | None]]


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
    request: Request, regions: Annotated[RegionLookup, Depends(region_lookup)]
) -> uuid.UUID:
    """The caller's tenant, checked against this cell's region. Binds it to the log context."""
    tenant_id = getattr(request.state, "tenant_id", None)
    if not isinstance(tenant_id, uuid.UUID):
        raise AuthError()
    settings: Settings = request.app.state.settings
    region = await regions(tenant_id)
    if region is None:
        raise AuthError()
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


TenantId = Annotated[uuid.UUID, Depends(current_tenant)]
TenantDB = Annotated[AsyncSession, Depends(tenant_db)]
