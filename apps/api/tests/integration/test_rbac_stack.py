"""Seeded RBAC data and the bootstrap command against the local Postgres (LLD §16.3, §16.1).

Run from apps/api with the stack up (owner URL, as for the other integration tests):
  export DATABASE_URL=postgresql+asyncpg://acsrp:<pw>@localhost:5433/acsrp
  uv run pytest -m integration tests/integration/test_rbac_stack.py

It downgrades to base at the end: use a database with no data you need.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.cli import bootstrap, main
from app.core.security import rbac

OWNER_URL = os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not OWNER_URL, reason="DATABASE_URL must point at local Postgres"),
]

API_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module", autouse=True)
def migrated() -> Iterator[None]:
    cfg = Config(str(API_DIR / "alembic.ini"))
    command.upgrade(cfg, "head")
    try:
        yield
    finally:
        command.downgrade(cfg, "base")


def with_factory(fn: Any) -> Any:
    async def go() -> Any:
        assert OWNER_URL
        engine = create_async_engine(OWNER_URL)
        try:
            return await fn(async_sessionmaker(engine, expire_on_commit=False))
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_seeded_matrix_matches_the_code() -> None:
    async def grants(factory: Any) -> set[tuple[str, str]]:
        async with factory() as s:
            rows = await s.execute(
                text(
                    "SELECT r.name, p.code FROM role_permissions rp "
                    "JOIN roles r ON r.id = rp.role_id "
                    "JOIN permissions p ON p.id = rp.permission_id"
                )
            )
            return {(r.name, r.code) for r in rows}

    expected = {(r, p) for r in rbac.ROLES for p in rbac.ROLE_PERMISSIONS[r]}
    assert with_factory(grants) == expected


def test_bootstrap_creates_tenant_and_first_admin_once() -> None:
    async def go(factory: Any) -> Any:
        first = await bootstrap(
            factory, tenant_name="Boot Co", region="us", admin_email="Root@Boot.test"
        )
        again = await bootstrap(
            factory, tenant_name="boot co", region="us", admin_email="root@boot.test"
        )  # names match case-insensitively
        async with factory() as s:
            found = (
                await s.execute(
                    text(
                        "SELECT user_id, tenant_id, bound "
                        "FROM auth_find_staff('x', 'root@boot.test')"
                    )
                )
            ).all()
            await s.execute(
                text("SELECT set_config('app.tenant_id', :t, false)"), {"t": str(first.tenant_id)}
            )
            roles = (
                (
                    await s.execute(
                        text(
                            "SELECT r.name FROM user_roles ur JOIN roles r ON r.id = ur.role_id "
                            "WHERE ur.user_id = :u"
                        ),
                        {"u": first.user_id},
                    )
                )
                .scalars()
                .all()
            )
        return first, again, found, roles

    first, again, found, roles = with_factory(go)
    assert first.created is True and again.created is False
    assert first.promoted is False and again.promoted is False
    assert (again.tenant_id, again.user_id) == (first.tenant_id, first.user_id)
    assert [(r.user_id, r.tenant_id, r.bound) for r in found] == [
        (first.user_id, first.tenant_id, False)  # an invitation, bound at first login
    ]
    assert roles == ["admin"]


def test_bootstrap_cli_reports_errors() -> None:
    assert main(["bootstrap", "--tenant-name", "CLI Co", "--admin-email", "no-at-sign"]) == 1
    assert main(["bootstrap", "--tenant-name", "CLI Co", "--admin-email", "a@cli.test"]) == 0
    # Same name, different admin: refused rather than creating a second tenant silently.
    assert main(["bootstrap", "--tenant-name", "CLI Co", "--admin-email", "b@cli.test"]) == 1


def test_bootstrap_promotes_an_existing_user_and_refuses_a_disabled_one() -> None:
    async def go(factory: Any) -> Any:
        first = await bootstrap(
            factory, tenant_name="Promo Co", region="us", admin_email="lead@promo.test"
        )

        async def as_tenant(sql: str) -> None:
            async with factory() as s, s.begin():
                await s.execute(
                    text("SELECT set_config('app.tenant_id', :t, true)"),
                    {"t": str(first.tenant_id)},
                )
                await s.execute(text(sql), {"u": first.user_id})

        await as_tenant("DELETE FROM user_roles WHERE user_id = :u")
        promoted = await bootstrap(
            factory, tenant_name="Promo Co", region="us", admin_email="lead@promo.test"
        )
        await as_tenant("UPDATE users SET status = 'disabled' WHERE id = :u")
        with pytest.raises(ValueError, match="disabled"):
            await bootstrap(
                factory, tenant_name="Promo Co", region="us", admin_email="lead@promo.test"
            )
        with pytest.raises(ValueError, match="region"):
            await bootstrap(
                factory, tenant_name="Promo Co", region="eu", admin_email="lead@promo.test"
            )
        return first, promoted

    first, promoted = with_factory(go)
    assert promoted.created is False and promoted.promoted is True
    assert promoted.user_id == first.user_id
