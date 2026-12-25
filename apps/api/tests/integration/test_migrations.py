"""The initial migration against the local Postgres (infra/compose).

Run from apps/api with the stack up:
  export DATABASE_URL=postgresql+asyncpg://acsrp:<pw>@localhost:5433/acsrp
  uv run pytest -m integration tests/integration/test_migrations.py

It upgrades to head, checks the models match the database, then downgrades to base.
Use a database with no ACSRP tables in it: the test drops them at the end.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.models import Base
from app.db.schema_filter import include_name

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL")),
        reason="DATABASE_URL must point at the local Postgres",
    ),
]

API_DIR = Path(__file__).resolve().parents[2]


def url() -> str:
    return os.environ.get("MIGRATION_DATABASE_URL") or os.environ["DATABASE_URL"]


def alembic_config() -> Config:
    return Config(str(API_DIR / "alembic.ini"))


def run_sync(fn: Any) -> Any:
    async def go() -> Any:
        engine = create_async_engine(url())
        try:
            async with engine.connect() as conn:
                return await conn.run_sync(fn)
        finally:
            await engine.dispose()

    return asyncio.run(go())


@pytest.fixture
def migrated() -> Iterator[None]:
    cfg = alembic_config()
    command.upgrade(cfg, "head")
    try:
        yield
    finally:
        command.downgrade(cfg, "base")


def diff(conn: Connection) -> list[Any]:
    ctx = MigrationContext.configure(conn, opts={"include_name": include_name})
    return compare_metadata(ctx, Base.metadata)


def tables_and_partitions(conn: Connection) -> tuple[set[str], set[str]]:
    insp = inspect(conn)
    names = set(insp.get_table_names())
    return names, {n for n in names if n.endswith("_default")}


@pytest.mark.usefixtures("migrated")
def test_models_match_migrated_schema() -> None:
    assert run_sync(diff) == []


@pytest.mark.usefixtures("migrated")
def test_partitions_exist() -> None:
    names, partitions = run_sync(tables_and_partitions)
    assert set(Base.metadata.tables) <= names
    assert partitions == {"messages_default", "audit_log_default"}


def test_downgrade_removes_every_table() -> None:
    cfg = alembic_config()
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    names, _ = run_sync(tables_and_partitions)
    assert names.isdisjoint(Base.metadata.tables)
