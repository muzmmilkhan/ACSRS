"""Async engine and session factory.

One engine per process, built from Settings.database_url (postgresql+asyncpg://...).
Tenant scoping (SET LOCAL app.tenant_id) and the RLS roles come with P1-03 (LLD §4.3).
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings


def create_engine(settings: Settings) -> AsyncEngine:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not set")
    return create_async_engine(settings.database_url.get_secret_value(), pool_pre_ping=True)


def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: objects stay readable after commit, as async code cannot lazy-load.
    return async_sessionmaker(engine, expire_on_commit=False)
