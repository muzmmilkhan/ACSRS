"""Staff login against the local Postgres and Redis (LLD §16.1).

Run from apps/api with the stack up. DATABASE_URL must be a role that can run migrations and
create roles (locally the compose superuser); REDIS_URL enables the Redis test:
  export DATABASE_URL=postgresql+asyncpg://acsrp:<pw>@localhost:5433/acsrp
  export REDIS_URL=redis://:<pw>@localhost:6379/0
  uv run pytest -m integration tests/integration/test_auth_stack.py

Like test_rls.py, it downgrades to base at the end: use a database with no data you need.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
import redis.asyncio as aioredis
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.security.sessions import RefreshRejected, SessionStore
from app.services.audit import Actor, AuditEvent, InvalidAuditEvent
from app.services.auth import Candidate, PostgresStaffDirectory

OWNER_URL = os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL")
REDIS_URL = os.environ.get("REDIS_URL")

pytestmark = pytest.mark.integration
needs_db = pytest.mark.skipif(not OWNER_URL, reason="DATABASE_URL must point at local Postgres")

API_DIR = Path(__file__).resolve().parents[2]
T1, T2 = uuid.uuid4(), uuid.uuid4()
APP_USER = f"acsrp_auth_test_{secrets.token_hex(4)}"
APP_PASSWORD = secrets.token_urlsafe(24)


def dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


def app_url() -> str:
    assert OWNER_URL
    url = make_url(OWNER_URL).set(username=APP_USER, password=APP_PASSWORD)
    return url.render_as_string(hide_password=False)


async def owner(sql: str, *args: Any) -> Any:
    assert OWNER_URL
    conn = await asyncpg.connect(dsn(OWNER_URL))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def seed() -> dict[str, uuid.UUID]:
    assert OWNER_URL
    conn = await asyncpg.connect(dsn(OWNER_URL))
    ids: dict[str, uuid.UUID] = {}
    try:
        await conn.execute("INSERT INTO roles (name) VALUES ('agent') ON CONFLICT DO NOTHING")
        for name, tenant in (("t1", T1), ("t2", T2)):
            async with conn.transaction():
                await conn.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant))
                await conn.execute(
                    "INSERT INTO tenants (id, name) VALUES ($1, $2)", tenant, f"auth-{name}"
                )
                ids[name] = await conn.fetchval(
                    "INSERT INTO users (tenant_id, email) VALUES ($1, 'Shared@Example.test') "
                    "RETURNING id",
                    tenant,
                )
                await conn.execute(
                    "INSERT INTO user_roles (user_id, role_id) "
                    "SELECT $1, id FROM roles WHERE name = 'agent'",
                    ids[name],
                )
        await conn.execute(
            f"CREATE ROLE {APP_USER} LOGIN PASSWORD '{APP_PASSWORD}' IN ROLE app_role"
        )
    finally:
        await conn.close()
    return ids


@pytest.fixture(scope="module")
def users() -> Iterator[dict[str, uuid.UUID]]:
    if not OWNER_URL:
        pytest.skip("DATABASE_URL must point at local Postgres")
    cfg = Config(str(API_DIR / "alembic.ini"))
    command.upgrade(cfg, "head")
    try:
        yield asyncio.run(seed())
    finally:
        asyncio.run(owner(f"DROP ROLE IF EXISTS {APP_USER}"))
        command.downgrade(cfg, "base")


def with_directory(fn: Any) -> Any:
    async def go() -> Any:
        engine = create_async_engine(app_url())
        try:
            return await fn(PostgresStaffDirectory(async_sessionmaker(engine)))
        finally:
            await engine.dispose()

    return asyncio.run(go())


@needs_db
def test_lookup_finds_invitations_across_tenants_by_email(users: dict[str, uuid.UUID]) -> None:
    # citext: the IdP's lower-case email matches the invitation's mixed case.
    found = with_directory(lambda d: d.find("idp|nobody", "shared@example.test"))
    assert {(c.user_id, c.tenant_id, c.bound) for c in found} == {
        (users["t1"], T1, False),
        (users["t2"], T2, False),
    }


@needs_db
def test_app_role_still_sees_no_users_directly(users: dict[str, uuid.UUID]) -> None:
    async def go() -> Any:
        conn = await asyncpg.connect(dsn(app_url()))
        try:
            visible = await conn.fetchval("SELECT count(*) FROM users")
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute("SET ROLE auth_lookup")
            return visible
        finally:
            await conn.close()

    assert asyncio.run(go()) == 0


def login_event(user: Any) -> AuditEvent:
    return Actor("user", str(user.user_id)).event("auth.login", "user", str(user.user_id))


@needs_db
def test_a_failed_login_audit_rolls_the_binding_back(users: dict[str, uuid.UUID]) -> None:
    candidate = Candidate(users["t2"], T2, "active", bound=False)

    def broken(user: Any) -> AuditEvent:
        return Actor("user", "x").event("auth.login", "user", details={"bad": float("nan")})

    async def go(d: PostgresStaffDirectory) -> Any:
        with pytest.raises(InvalidAuditEvent):
            await d.activate(candidate, subject="idp|bob", name=None, login_event=broken)
        return await d.find("idp|bob", None)

    assert with_directory(go) == []  # not bound: the binding rolled back with the audit row


@needs_db
def test_first_login_binds_subject_and_loads_roles(users: dict[str, uuid.UUID]) -> None:
    candidate = Candidate(users["t1"], T1, "active", bound=False)

    async def go(d: PostgresStaffDirectory) -> Any:
        user = await d.activate(
            candidate, subject="idp|alice", name="Alice", login_event=login_event
        )
        by_subject = await d.find("idp|alice", "shared@example.test")
        rebind = await d.activate(
            candidate, subject="idp|mallory", name=None, login_event=login_event
        )
        loaded = await d.load(users["t1"], T1)
        wrong_tenant = await d.load(users["t1"], T2)
        return user, by_subject, rebind, loaded, wrong_tenant

    user, by_subject, rebind, loaded, wrong_tenant = with_directory(go)
    assert user is not None and user.roles == ["agent"] and user.status == "active"
    # Now bound: found by subject; the t2 invitation (still unbound) is found by email.
    assert {(c.tenant_id, c.bound) for c in by_subject} == {(T1, True), (T2, False)}
    assert rebind is None  # another subject cannot take over a bound user
    assert loaded is not None and loaded.user_id == users["t1"]
    assert wrong_tenant is None  # RLS: the user is not in T2

    name = asyncio.run(owner("SELECT display_name FROM users WHERE id = $1", users["t1"]))
    assert name[0]["display_name"] == "Alice"


@pytest.mark.skipif(not REDIS_URL, reason="REDIS_URL must point at the local Redis")
def test_refresh_rotation_on_real_redis() -> None:
    async def go() -> None:
        assert REDIS_URL
        client = aioredis.from_url(REDIS_URL)
        try:
            store = SessionStore(client, refresh_ttl_s=60)
            user, tenant = uuid.uuid4(), uuid.uuid4()
            _, first = await store.start(user, tenant)
            second, session = await store.rotate(first)
            assert (session.user_id, session.tenant_id) == (user, tenant)
            with pytest.raises(RefreshRejected) as reuse:
                await store.rotate(first)
            assert reuse.value.outcome == "reuse"
            with pytest.raises(RefreshRejected):
                await store.rotate(second)
            await client.delete(
                *[k async for k in client.scan_iter(f"refresh:{{{session.family_id}}}:*")]
            )
        finally:
            await client.aclose()

    asyncio.run(go())


@needs_db
def test_temp_table_cannot_shadow_users_in_the_lookup(users: dict[str, uuid.UUID]) -> None:
    async def go() -> Any:
        conn = await asyncpg.connect(dsn(app_url()))
        try:
            await conn.execute(
                "CREATE TEMP TABLE users (id uuid, tenant_id uuid, email citext, "
                "idp_subject text, status text)"
            )
            await conn.execute(
                "INSERT INTO pg_temp.users "
                "VALUES ($1, $1, 'evil@example.test', 'idp|evil', 'active')",
                uuid.uuid4(),
            )
            return await conn.fetch(
                "SELECT * FROM auth_find_staff('idp|evil', 'evil@example.test')"
            )
        finally:
            await conn.close()

    assert asyncio.run(go()) == []  # the function read public.users, not the temp table


@pytest.mark.skipif(not REDIS_URL, reason="REDIS_URL must point at the local Redis")
def test_simultaneous_refreshes_of_one_token() -> None:
    async def go() -> list[Any]:
        assert REDIS_URL
        client = aioredis.from_url(REDIS_URL)
        try:
            store = SessionStore(client, refresh_ttl_s=60)
            fid, token = await store.start(uuid.uuid4(), uuid.uuid4())
            results = await asyncio.gather(
                store.rotate(token), store.rotate(token), return_exceptions=True
            )
            await client.delete(*[k async for k in client.scan_iter(f"refresh:{{{fid}}}:*")])
            return results
        finally:
            await client.aclose()

    results = asyncio.run(go())
    ok = [r for r in results if isinstance(r, tuple)]
    rejected = [r for r in results if isinstance(r, RefreshRejected)]
    # Exactly one wins; the other is a replay and revokes the family (the documented two-tab case).
    assert len(ok) == 1
    assert [r.outcome for r in rejected] == ["reuse"]
