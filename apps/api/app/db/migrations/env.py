"""Alembic environment (async, asyncpg).

The URL comes from MIGRATION_DATABASE_URL (the owner role that runs migrations, LLD §4.3),
else DATABASE_URL. `alembic upgrade head --sql` renders the SQL without a database.
"""

from __future__ import annotations

import asyncio
import os

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.models import Base
from app.db.schema_filter import include_name

config = context.config
target_metadata = Base.metadata

OFFLINE_URL = "postgresql+asyncpg://offline/acsrp"  # only names the dialect for --sql


def database_url() -> str:
    url = os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("Set MIGRATION_DATABASE_URL or DATABASE_URL to run migrations")
    return url


def run_migrations_offline() -> None:
    context.configure(
        url=os.environ.get("MIGRATION_DATABASE_URL") or OFFLINE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_name=include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_name=include_name,
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(database_url())
    try:
        async with engine.connect() as connection:
            await connection.run_sync(_run)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
