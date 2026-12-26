"""The audit chain against the local Postgres (LLD §4.2, BR-23).

Run from apps/api with the stack up (owner URL, as for the other integration tests; locally the
compose superuser, which the tampering test needs to switch triggers off):
  export DATABASE_URL=postgresql+asyncpg://acsrp:<pw>@localhost:5433/acsrp
  uv run pytest -m integration tests/integration/test_audit_stack.py

Writers connect as a throwaway login in app_role, so RLS and grants apply as in production.
It downgrades to base at the end: use a database with no data you need.
"""

from __future__ import annotations

import asyncio
import itertools
import os
import secrets
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from auth_fakes import auth_app
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.deps import TenantRegions
from app.cli import bootstrap, main
from app.core.config import Settings
from app.db.tenant import tenant_session
from app.main import API_PREFIX
from app.services import audit
from app.services.audit import Actor, PostgresAuditRecorder

OWNER_URL = os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not OWNER_URL, reason="DATABASE_URL must point at local Postgres"),
]

API_DIR = Path(__file__).resolve().parents[2]
T1, T2, T3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
APP_USER = f"acsrp_audit_test_{secrets.token_hex(4)}"
APP_PASSWORD = secrets.token_urlsafe(24)
ACTOR = Actor("user", "u-1", "203.0.113.9", "req-1")


def dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


def app_url() -> str:
    assert OWNER_URL
    url = make_url(OWNER_URL).set(username=APP_USER, password=APP_PASSWORD)
    return url.render_as_string(hide_password=False)


async def owner(sql: str, *args: Any, tenant: uuid.UUID | None = None) -> Any:
    assert OWNER_URL
    conn = await asyncpg.connect(dsn(OWNER_URL))
    try:
        async with conn.transaction():
            if tenant is not None:
                await conn.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant))
            return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def seed() -> None:
    for i, tenant in enumerate((T1, T2, T3)):
        await owner(
            "INSERT INTO tenants (id, name, region) VALUES ($1, $2, 'us')", tenant, f"audit-{i}"
        )
    await owner(f"CREATE ROLE {APP_USER} LOGIN PASSWORD '{APP_PASSWORD}' IN ROLE app_role")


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


def as_app(fn: Any) -> Any:
    async def go() -> Any:
        engine = create_async_engine(app_url())
        try:
            return await fn(async_sessionmaker(engine, expire_on_commit=False))
        finally:
            await engine.dispose()

    return asyncio.run(go())


async def verify(factory: Any, tenant: uuid.UUID) -> audit.ChainReport:
    async with tenant_session(factory, tenant) as s, s.begin():
        return await audit.verify_chain(s, tenant)


def test_concurrent_appends_form_one_unbroken_chain() -> None:
    async def go(factory: Any) -> tuple[audit.ChainReport, list[Any]]:
        record = PostgresAuditRecorder(factory)
        await asyncio.gather(
            *(record(T1, ACTOR.event("test.event", "thing", str(i), {"i": i})) for i in range(25))
        )
        rows = await owner(
            "SELECT chain_seq, prev_hash, hash, ip::text AS ip FROM audit_log "
            "WHERE tenant_id = $1 ORDER BY chain_seq",
            T1,
            tenant=T1,
        )
        return await verify(factory, T1), rows

    report, rows = as_app(go)
    assert report.ok and report.checked == 25 and report.first_seq == 1
    assert [r["chain_seq"] for r in rows] == list(range(1, 26))
    assert rows[0]["prev_hash"] is None
    assert all(b["prev_hash"] == a["hash"] for a, b in itertools.pairwise(rows))
    assert rows[0]["ip"] == "203.0.113.9/32"  # INET's text form; the hash uses the address


def test_audit_rows_roll_back_with_the_change() -> None:
    async def go(factory: Any) -> int:
        class Boom(Exception):
            pass

        with pytest.raises(Boom):
            async with tenant_session(factory, T3) as s, s.begin():
                await audit.append(s, T3, ACTOR.event("test.rolled_back", "thing"))
                raise Boom
        return len(await owner("SELECT 1 FROM audit_log WHERE tenant_id = $1", T3, tenant=T3))

    assert as_app(go) == 0


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_log SET action = 'x'",
        "DELETE FROM audit_log",
        "TRUNCATE audit_log",
        "TRUNCATE audit_log_default",
    ],
)
def test_even_the_owner_cannot_change_audit_rows(statement: str) -> None:
    with pytest.raises(asyncpg.InsufficientPrivilegeError, match="append-only"):
        asyncio.run(owner(statement, tenant=T1))


def test_tampering_is_detected_by_audit_verify() -> None:
    async def go(factory: Any) -> None:
        record = PostgresAuditRecorder(factory)
        for i in range(3):
            await record(T2, ACTOR.event("test.event", "thing", str(i), {"amount": 10 * i}))

    as_app(go)
    assert main(["audit-verify", "--tenant-id", str(T2)]) == 0
    assert main(["audit-verify", "--tenant-id", "not-a-uuid"]) == 1

    # A superuser switches triggers off for one session and edits a row.
    async def tamper() -> None:
        assert OWNER_URL
        conn = await asyncpg.connect(dsn(OWNER_URL))
        try:
            async with conn.transaction():
                await conn.execute("SET LOCAL session_replication_role = replica")
                await conn.execute("SELECT set_config('app.tenant_id', $1, true)", str(T2))
                await conn.execute(
                    "UPDATE audit_log SET details = '{\"amount\": 0}' "
                    "WHERE tenant_id = $1 AND chain_seq = 2",
                    T2,
                )
        finally:
            await conn.close()

    asyncio.run(tamper())
    report = as_app(lambda f: verify(f, T2))
    assert (report.ok, report.broken_at, report.reason) == (False, 2, "hash does not match")
    assert main(["audit-verify", "--tenant-id", str(T2)]) == 3


def test_bootstrap_and_api_keys_are_audited_and_readable() -> None:
    async def boot(factory: Any) -> Any:
        return await bootstrap(
            factory, tenant_name="Audit Boot Co", region="us", admin_email="root@audit.test"
        )

    assert OWNER_URL
    boot_engine_url = OWNER_URL

    async def run_boot() -> Any:
        engine = create_async_engine(boot_engine_url)
        try:
            return await boot(async_sessionmaker(engine, expire_on_commit=False))
        finally:
            await engine.dispose()

    booted = asyncio.run(run_boot())

    a = auth_app(settings=Settings(app_env="test", cell_region="us"))
    engine = create_async_engine(app_url())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    a.app.state.db_sessionmaker = factory
    a.app.state.tenant_regions = TenantRegions(factory)
    user = booted.user_id

    def as_user(roles: list[str]) -> dict[str, str]:
        fid, _ = asyncio.run(a.app.state.sessions.start(user, booted.tenant_id))
        token, _ = a.app.state.access_tokens.issue(
            user_id=user, tenant_id=booted.tenant_id, roles=roles, perms_ver=0, family_id=fid
        )
        return {"Authorization": f"Bearer {token}"}

    try:
        with TestClient(a.app) as c:
            admin = as_user(["admin"])
            keys = f"{API_PREFIX}/admin/api-keys"
            created = c.post(keys, json={"name": "CRM", "scopes": ["tickets:read"]}, headers=admin)
            assert created.status_code == 201, created.json()
            key_id = created.json()["id"]
            assert c.delete(f"{keys}/{key_id}", headers=admin).status_code == 204
            assert c.delete(f"{keys}/{key_id}", headers=admin).status_code == 204  # no 2nd row

            page = c.get(f"{API_PREFIX}/audit", headers=admin)
            assert page.status_code == 200, page.json()
            items = page.json()["items"]
            assert [i["action"] for i in items] == [
                "api_key.revoked",
                "api_key.created",
                "tenant.bootstrapped",
            ]
            revoked, made, boot_row = items
            assert made["actor_type"] == "user" and made["actor_id"] == str(user)
            assert made["details"]["scopes"] == ["tickets:read"]
            assert "key" not in made["details"] and created.json()["key"] not in str(made)
            assert made["trace_id"] == created.headers["x-request-id"]
            assert boot_row["actor_id"] == "cli:bootstrap" and boot_row["chain_seq"] == 1
            assert revoked["prev_hash"] == made["hash"]

            # Pagination and filters.
            first = c.get(f"{API_PREFIX}/audit?limit=2", headers=admin).json()
            assert len(first["items"]) == 2 and first["next_cursor"] == made["chain_seq"]
            rest = c.get(
                f"{API_PREFIX}/audit?limit=2&cursor={first['next_cursor']}", headers=admin
            ).json()
            assert [i["action"] for i in rest["items"]] == ["tenant.bootstrapped"]
            assert rest["next_cursor"] is None
            only = c.get(f"{API_PREFIX}/audit?action=api_key.created", headers=admin).json()
            assert [i["action"] for i in only["items"]] == ["api_key.created"]

            for bad in ("limit=0", "limit=201", "cursor=0"):
                assert c.get(f"{API_PREFIX}/audit?{bad}", headers=admin).status_code == 422

            # Needs audit:read; an agent does not have it.
            assert c.get(f"{API_PREFIX}/audit", headers=as_user(["agent"])).status_code == 403
            assert c.get(f"{API_PREFIX}/audit", headers=as_user(["auditor"])).status_code == 200
    finally:
        asyncio.run(engine.dispose())

    assert main(["audit-verify", "--tenant-id", str(booted.tenant_id)]) == 0
    # RLS: T1's rows are not visible to this tenant, nor this tenant's to T1.
    assert as_app(lambda f: verify(f, T1)).checked == 25


def test_new_monthly_partitions_refuse_truncate_too() -> None:
    name = asyncio.run(owner("SELECT audit_log_add_partition('2030-01-15')"))[0][0]
    assert name == "audit_log_2030_01"
    with pytest.raises(asyncpg.InsufficientPrivilegeError, match="append-only"):
        asyncio.run(owner(f"TRUNCATE {name}"))
    # Every partition, however made, must carry the TRUNCATE trigger.
    missing = asyncio.run(
        owner(
            "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "WHERE i.inhparent = 'audit_log'::regclass AND NOT EXISTS ("
            "  SELECT 1 FROM pg_trigger t WHERE t.tgrelid = c.oid "
            "  AND t.tgname = 'audit_log_no_truncate')"
        )
    )
    assert missing == []
    with pytest.raises(asyncpg.InsufficientPrivilegeError):  # app_role cannot make partitions
        asyncio.run(_as_app_role("SELECT audit_log_add_partition('2031-01-01')"))


async def _as_app_role(sql: str) -> Any:
    conn = await asyncpg.connect(dsn(app_url()))
    try:
        return await conn.fetch(sql)
    finally:
        await conn.close()


def test_audit_verify_prints_the_head_and_checks_a_pinned_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["audit-verify", "--tenant-id", str(T1)]) == 0
    head = capsys.readouterr().out.strip().splitlines()[-1].removeprefix("head: ")
    assert main(["audit-verify", "--tenant-id", str(T1), "--expect-head", head]) == 0
    seq, digest = head.split(":")
    later = f"{int(seq) + 5}:{digest}"  # a head the chain no longer reaches
    assert main(["audit-verify", "--tenant-id", str(T1), "--expect-head", later]) == 3
    assert main(["audit-verify", "--tenant-id", str(T1), "--expect-head", "nope"]) == 1
