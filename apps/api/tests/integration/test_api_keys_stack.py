"""API keys against the local Postgres: endpoints, lookup function, RLS (LLD §17.1).

Run from apps/api with the stack up (owner URL, as for the other integration tests):
  export DATABASE_URL=postgresql+asyncpg://acsrp:<pw>@localhost:5433/acsrp
  uv run pytest -m integration tests/integration/test_api_keys_stack.py

The app connects as a throwaway login in app_role, so RLS applies as in production. Redis is
faked. It downgrades to base at the end: use a database with no data you need.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from auth_fakes import auth_app
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.deps import Caller, TenantDB, TenantRegions, require
from app.core.config import Settings
from app.core.security.api_keys import ApiKeyAuthenticator
from app.main import API_PREFIX
from app.services.api_keys import PostgresApiKeyDirectory

OWNER_URL = os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not OWNER_URL, reason="DATABASE_URL must point at local Postgres"),
]

API_DIR = Path(__file__).resolve().parents[2]
T1, T2 = uuid.uuid4(), uuid.uuid4()
APP_USER = f"acsrp_keys_test_{secrets.token_hex(4)}"
APP_PASSWORD = secrets.token_urlsafe(24)
KEYS = f"{API_PREFIX}/admin/api-keys"


def dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


def app_url() -> str:
    assert OWNER_URL
    return (
        make_url(OWNER_URL)
        .set(username=APP_USER, password=APP_PASSWORD)
        .render_as_string(hide_password=False)
    )


async def owner(sql: str, *args: Any) -> Any:
    assert OWNER_URL
    conn = await asyncpg.connect(dsn(OWNER_URL))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def seed() -> None:
    assert OWNER_URL
    conn = await asyncpg.connect(dsn(OWNER_URL))
    try:
        for name, tenant in (("k1", T1), ("k2", T2)):
            await conn.execute(
                "INSERT INTO tenants (id, name, region) VALUES ($1, $2, 'us')",
                tenant,
                f"keys-{name}",
            )
        await conn.execute(
            f"CREATE ROLE {APP_USER} LOGIN PASSWORD '{APP_PASSWORD}' IN ROLE app_role"
        )
    finally:
        await conn.close()


@pytest.fixture(scope="module", autouse=True)
def migrated() -> Iterator[None]:
    cfg = Config(str(API_DIR / "alembic.ini"))
    command.upgrade(cfg, "head")
    try:
        asyncio.run(seed())
        yield
    finally:
        asyncio.run(owner(f"DROP ROLE IF EXISTS {APP_USER}"))
        command.downgrade(cfg, "base")


@pytest.fixture
def client() -> Iterator[tuple[TestClient, Any]]:
    a = auth_app(settings=Settings(app_env="test", cell_region="us"))
    engine = create_async_engine(app_url())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    a.app.state.db_sessionmaker = factory
    a.app.state.tenant_regions = TenantRegions(factory)
    a.app.state.api_keys = ApiKeyAuthenticator(PostgresApiKeyDirectory(factory))

    @a.app.get(f"{API_PREFIX}/_probe/tickets")
    async def tickets(
        c: Annotated[Caller, Depends(require("tickets:read"))], db: TenantDB
    ) -> dict[str, Any]:
        return {"tenant": str(c.tenant_id), "key": str(c.api_key_id)}

    def admin(tenant: uuid.UUID) -> dict[str, str]:
        user = uuid.uuid4()
        fid, _ = asyncio.run(a.app.state.sessions.start(user, tenant))
        token, _ = a.app.state.access_tokens.issue(
            user_id=user, tenant_id=tenant, roles=["admin"], perms_ver=0, family_id=fid
        )
        return {"Authorization": f"Bearer {token}"}

    with TestClient(a.app) as c:
        yield c, admin
    asyncio.run(engine.dispose())


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_create_use_list_and_revoke(client: tuple[TestClient, Any]) -> None:
    c, admin = client
    body = {"name": "CRM sync", "scopes": ["tickets:read"], "rate_limit_per_min": 60}
    created = c.post(KEYS, json=body, headers=admin(T1))
    assert created.status_code == 201, created.json()
    key = created.json()
    assert key["key"].startswith(f"acsrp_{key['key_prefix']}_")

    used = c.get(f"{API_PREFIX}/_probe/tickets", headers=bearer(key["key"]))
    assert used.status_code == 200, used.json()
    assert used.json() == {"tenant": str(T1), "key": key["id"]}

    listed = c.get(KEYS, headers=admin(T1)).json()
    assert [k["id"] for k in listed] == [key["id"]]
    assert "key" not in listed[0] and "key_hash" not in listed[0]
    assert c.get(KEYS, headers=admin(T2)).json() == []  # RLS: the other tenant sees nothing

    # The other tenant cannot revoke it; its own admin can, and the key stops at once.
    assert c.delete(f"{KEYS}/{key['id']}", headers=admin(T2)).status_code == 404
    assert c.delete(f"{KEYS}/{key['id']}", headers=admin(T1)).status_code == 204
    assert c.delete(f"{KEYS}/{key['id']}", headers=admin(T1)).status_code == 204  # idempotent
    assert c.get(f"{API_PREFIX}/_probe/tickets", headers=bearer(key["key"])).status_code == 401
    assert c.get(KEYS, headers=admin(T1)).json()[0]["revoked_at"] is not None


def test_creation_is_refused_for_bad_scopes_and_non_admins(client: tuple[TestClient, Any]) -> None:
    c, admin = client
    bad = c.post(KEYS, json={"name": "x", "scopes": ["admin:users"]}, headers=admin(T1))
    assert bad.status_code == 422
    created = c.post(KEYS, json={"name": "x", "scopes": ["tickets:read"]}, headers=admin(T1))
    # A key cannot manage keys (admin:api_keys is not a service permission).
    assert c.get(KEYS, headers=bearer(created.json()["key"])).status_code == 403


def test_lookup_function_is_the_only_way_in() -> None:
    async def go() -> tuple[int, list[str]]:
        conn = await asyncpg.connect(dsn(app_url()))
        try:
            visible = await conn.fetchval("SELECT count(*) FROM api_keys")  # RLS, no tenant
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute("SET ROLE auth_lookup")
        finally:
            await conn.close()
        cols = await owner(
            "SELECT column_name FROM information_schema.column_privileges "
            "WHERE grantee = 'auth_lookup' AND table_name = 'api_keys' ORDER BY 1"
        )
        return visible, [r["column_name"] for r in cols]

    visible, cols = asyncio.run(go())
    assert visible == 0
    assert "name" not in cols and "created_at" not in cols
