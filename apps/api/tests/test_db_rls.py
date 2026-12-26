"""RLS migration, tenant-scoped sessions and the tenant dependency, without a database.

Isolation against real Postgres is tested in tests/integration/test_rls.py.
"""

from __future__ import annotations

import asyncio
import importlib.util
import subprocess
import sys
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from auth_fakes import EU, US, auth_app, regions
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import health
from app.api.deps import TenantId
from app.core.config import Settings
from app.db.models import Base
from app.db.tenant import SET_TENANT, _scope_transaction, tenant_session

API_DIR = Path(__file__).resolve().parents[1]
VERSIONS = API_DIR / "app" / "db" / "migrations" / "versions"


def load_migration(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, VERSIONS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rls = load_migration("0002_row_level_security")
# Later migrations that add a reference between tenant tables add its trigger too.
LATER_REFS = (
    *load_migration("0007_ticket_threading").PARENT_REFS,
    *load_migration("0009_email_channel").PARENT_REFS,
)
LATER_TABLES = (
    *load_migration("0008_widget_sites").TENANT_TABLES,
    *load_migration("0009_email_channel").TENANT_TABLES,
)


def tenant_tables() -> set[str]:
    return {
        name
        for name, t in Base.metadata.tables.items()
        if "tenant_id" in t.c and not t.c.tenant_id.nullable
    }


def test_rls_covers_every_tenant_table() -> None:
    assert set(rls.TENANT_TABLES) | set(LATER_TABLES) == tenant_tables()


def test_triggers_cover_every_reference_between_tenant_tables() -> None:
    tables = tenant_tables()
    expected = {
        (name, fk.parent.name, fk.column.table.name)
        for name in tables
        for fk in Base.metadata.tables[name].foreign_keys
        if fk.column.table.name in tables
    }
    assert set(rls.PARENT_REFS) | set(LATER_REFS) == expected
    for child, column, _ in (*rls.PARENT_REFS, *LATER_REFS):
        (fk,) = Base.metadata.tables[child].c[column].foreign_keys
        assert fk.column.name == "id"


def test_append_only_and_global_tables_are_known() -> None:
    assert set(rls.APPEND_ONLY) <= set(rls.TENANT_TABLES)
    assert set(rls.READ_ONLY_GLOBAL) <= set(Base.metadata.tables)


def test_offline_sql_enables_and_forces_rls() -> None:
    sql = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "0001:0002", "--sql"],
        cwd=API_DIR,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    for table in (*rls.TENANT_TABLES, "user_roles"):
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY" in sql, table
        assert f"CREATE POLICY tenant_isolation ON {table} " in sql, table
    assert "CREATE POLICY platform_write ON eval_runs TO eval_writer" in sql
    assert "CREATE POLICY relay_read ON outbox FOR SELECT TO outbox_relay USING (true)" in sql
    assert "GRANT SELECT, INSERT ON audit_log TO app_role" in sql
    assert "BYPASSRLS" not in sql.upper()
    assert "NULLIF(current_setting('app.tenant_id', true), '')::uuid" in sql
    assert "current_setting('app.tenant_id', true)::uuid" not in sql  # every use has NULLIF
    assert "CREATE POLICY own_tenant ON tenants FOR SELECT TO app_role" in sql
    assert "GRANT SELECT, UPDATE (published_at) ON outbox TO outbox_relay" in sql
    for command in ("SELECT", "INSERT", "UPDATE"):
        assert f"ON eval_runs FOR {command} TO app_role" in sql
    assert "GRANT USAGE ON SEQUENCE" in sql


# ---------------------------------------------------------------- tenant sessions


def factory() -> async_sessionmaker[AsyncSession]:
    engine = create_async_engine("postgresql+asyncpg://u:p@127.0.0.1:1/x")  # never connects
    return async_sessionmaker(engine)


def test_tenant_session_requires_a_uuid() -> None:
    with pytest.raises(TypeError):
        tenant_session(factory(), "00000000-0000-0000-0000-000000000000")  # type: ignore[arg-type]


class RecordingConnection:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, Any]] = []

    def execute(self, statement: Any, params: Any = None) -> None:
        self.calls.append((statement, params))


def test_each_transaction_sets_the_tenant() -> None:
    tid = uuid.uuid4()
    session = tenant_session(factory(), tid)
    conn = RecordingConnection()
    _scope_transaction(session.sync_session, None, conn)  # type: ignore[arg-type]
    assert conn.calls == [(SET_TENANT, {"tenant_id": str(tid)})]
    assert "true)" in str(SET_TENANT)  # transaction-local (is_local = true)


def test_session_without_tenant_sets_nothing() -> None:
    session = factory()()
    conn = RecordingConnection()
    _scope_transaction(session.sync_session, None, conn)  # type: ignore[arg-type]
    assert conn.calls == []


# ---------------------------------------------------------------- tenant dependency

UNKNOWN = uuid.uuid4()


def tenant_app(lookup: Any = regions) -> tuple[TestClient, Any]:
    """An app with real access tokens (P1-04); returns the client and a token factory."""
    a = auth_app()
    a.app.state.tenant_regions = lookup

    @a.app.get("/whoami")
    async def whoami(tenant_id: TenantId) -> dict[str, str]:
        return {"tenant_id": str(tenant_id)}

    def headers(tenant: uuid.UUID) -> dict[str, str]:
        user = uuid.uuid4()
        fid, _ = asyncio.run(a.app.state.sessions.start(user, tenant))
        token, _ = a.app.state.access_tokens.issue(
            user_id=user, tenant_id=tenant, roles=[], perms_ver=0, family_id=fid
        )
        return {"Authorization": f"Bearer {token}"}

    return TestClient(a.app), headers


def test_tenant_from_principal_in_this_region() -> None:
    c, headers = tenant_app()
    r = c.get("/whoami", headers=headers(US))
    assert r.status_code == 200
    assert r.json() == {"tenant_id": str(US)}


def test_no_principal_is_401() -> None:
    c, _ = tenant_app()
    r = c.get("/whoami")
    assert r.status_code == 401
    assert r.headers["content-type"].startswith("application/problem+json")


def test_unknown_tenant_is_401() -> None:
    c, headers = tenant_app()
    assert c.get("/whoami", headers=headers(UNKNOWN)).status_code == 401


def test_tenant_from_another_region_is_403() -> None:
    c, headers = tenant_app()
    r = c.get("/whoami", headers=headers(EU))
    assert r.status_code == 403
    assert "another region" in r.json()["detail"]


def test_no_database_is_503() -> None:
    c, headers = tenant_app(lookup=None)
    assert c.get("/whoami", headers=headers(US)).status_code == 503


# ---------------------------------------------------------------- readiness guard


class FakeConn:
    def __init__(self, bypasses: bool) -> None:
        self.bypasses = bypasses

    async def fetchval(self, query: str) -> bool:
        if query == "SELECT 1":
            return True
        assert query == health.UNSAFE_ROLE_QUERY
        return self.bypasses

    def terminate(self) -> None:
        pass


@pytest.mark.parametrize(
    ("env", "bypasses", "ok"),
    [("prod", True, False), ("prod", False, True), ("staging", True, False), ("local", True, True)],
)
def test_readiness_rejects_unsafe_role(
    monkeypatch: pytest.MonkeyPatch, env: str, bypasses: bool, ok: bool
) -> None:
    async def connect(*_: Any, **__: Any) -> FakeConn:
        return FakeConn(bypasses)

    monkeypatch.setattr(health.asyncpg, "connect", connect)
    settings = Settings(app_env=env, database_url="postgresql+asyncpg://u:p@h/db")  # type: ignore[arg-type]
    check = health.default_checks(settings)["postgres"]
    if ok:
        asyncio.run(check())
    else:
        with pytest.raises(health.UnsafeDatabaseRole):
            asyncio.run(check())
