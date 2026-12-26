"""Tenant isolation against the local Postgres (LLD §4.3, §27).

Run from apps/api with the stack up. The URL must be a role that can run migrations and create
roles (locally the compose superuser):
  export DATABASE_URL=postgresql+asyncpg://acsrp:<pw>@localhost:5433/acsrp
  uv run pytest -m integration tests/integration/test_rls.py

The module upgrades to head, seeds two tenants, and connects as a temporary login role IN ROLE
app_role (the compose superuser bypasses RLS, so it cannot test it). At the end it drops the
role and downgrades to base, which drops every ACSRP table: use a database with no data you need.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import uuid
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.deps import TenantRegions
from app.db.models import Ticket
from app.db.tenant import tenant_session

OWNER_URL = os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not OWNER_URL, reason="DATABASE_URL must point at the local Postgres"),
]

API_DIR = Path(__file__).resolve().parents[2]
A, B = uuid.uuid4(), uuid.uuid4()
APP_USER = f"acsrp_rls_test_{secrets.token_hex(4)}"
APP_PASSWORD = secrets.token_urlsafe(24)
RELAY_USER = f"acsrp_relay_test_{secrets.token_hex(4)}"

# Tables whose seeded rows are counted per tenant.
COUNTED = (
    "tenants", "users", "user_roles", "customers", "tickets", "messages", "audit_log", "outbox",
)  # fmt: skip
FORCED = (
    "users", "user_roles", "api_keys", "customers", "tickets", "messages", "agent_runs",
    "agent_steps", "proposed_actions", "approval_requests", "action_executions", "escalations",
    "ticket_summaries", "memory_facts", "memory_episodes", "kb_sources", "kb_documents",
    "kb_chunks", "feedback", "audit_log", "policies", "message_templates", "outbox",
    "widget_sites", "email_mailboxes", "email_message_ids",
)  # fmt: skip


def dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


def app_url(user: str = APP_USER) -> str:
    assert OWNER_URL
    return (
        make_url(OWNER_URL)
        .set(username=user, password=APP_PASSWORD)
        .render_as_string(hide_password=False)
    )


def run(fn: Callable[..., Awaitable[Any]], url: str | None = None) -> Any:
    async def go() -> Any:
        conn = await asyncpg.connect(dsn(url or app_url()))
        try:
            return await fn(conn)
        finally:
            await conn.close()

    return asyncio.run(go())


async def seed(conn: asyncpg.Connection) -> None:
    await conn.execute("INSERT INTO roles (name) VALUES ('agent') ON CONFLICT DO NOTHING")
    for tenant in (A, B):
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant))
            await conn.execute(
                "INSERT INTO tenants (id, name, region) VALUES ($1, $2, 'us')",
                tenant,
                f"t-{tenant}",
            )
            user = await conn.fetchval(
                "INSERT INTO users (tenant_id, email) VALUES ($1, 'a@example.test') RETURNING id",
                tenant,
            )
            await conn.execute(
                "INSERT INTO user_roles (user_id, role_id) "
                "SELECT $1, id FROM roles WHERE name = 'agent'",
                user,
            )
            customer = await conn.fetchval(
                "INSERT INTO customers (tenant_id) VALUES ($1) RETURNING id", tenant
            )
            ticket = await conn.fetchval(
                "INSERT INTO tickets (tenant_id, customer_id, channel) "
                "VALUES ($1, $2, 'chat') RETURNING id",
                tenant,
                customer,
            )
            await conn.execute(
                "INSERT INTO messages (tenant_id, ticket_id, sender_type, body) "
                "VALUES ($1, $2, 'customer', 'hello')",
                tenant,
                ticket,
            )
            await conn.execute(
                "INSERT INTO audit_log (tenant_id, actor_type, actor_id, action, resource, "
                "details, chain_seq, hash) VALUES ($1, 'system', 's', 'seed', 't', '{}', 1, 'h')",
                tenant,
            )
            await conn.execute(
                "INSERT INTO outbox (tenant_id, topic, payload) VALUES ($1, 'queue:agent', '{}')",
                tenant,
            )
            await conn.execute(
                "INSERT INTO eval_runs (tenant_id, dataset, git_sha, config, status) "
                "VALUES ($1, 'gold', 'sha', '{}', 'done')",
                tenant,
            )
    await conn.execute(
        "INSERT INTO eval_runs (tenant_id, dataset, git_sha, config, status) "
        "VALUES (NULL, 'gold', 'sha', '{}', 'done')"
    )
    await conn.execute(f"CREATE ROLE {APP_USER} LOGIN PASSWORD '{APP_PASSWORD}' IN ROLE app_role")
    await conn.execute(
        f"CREATE ROLE {RELAY_USER} LOGIN PASSWORD '{APP_PASSWORD}' IN ROLE outbox_relay"
    )


async def drop_app_user(conn: asyncpg.Connection) -> None:
    await conn.execute(f"DROP ROLE IF EXISTS {APP_USER}")
    await conn.execute(f"DROP ROLE IF EXISTS {RELAY_USER}")


@pytest.fixture(scope="module", autouse=True)
def database() -> Iterator[None]:
    assert OWNER_URL
    cfg = Config(str(API_DIR / "alembic.ini"))
    command.upgrade(cfg, "head")
    try:
        run(seed, OWNER_URL)
        yield
    finally:
        run(drop_app_user, OWNER_URL)
        command.downgrade(cfg, "base")


async def counts(conn: asyncpg.Connection, tenant: uuid.UUID | None) -> dict[str, int]:
    async with conn.transaction():
        if tenant is not None:
            await conn.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant))
        return {t: await conn.fetchval(f"SELECT count(*) FROM {t}") for t in COUNTED}  # noqa: S608


def as_tenant(tenant: uuid.UUID, body: Callable[[asyncpg.Connection], Awaitable[Any]]) -> Any:
    async def go(conn: asyncpg.Connection) -> Any:
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant))
            return await body(conn)

    return run(go)


# ---------------------------------------------------------------- catalog


def test_app_role_cannot_bypass_rls() -> None:
    async def attrs(conn: asyncpg.Connection) -> Any:
        return await conn.fetchrow(
            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
        )

    row = run(attrs)
    assert row["rolsuper"] is False
    assert row["rolbypassrls"] is False


def test_rls_is_forced_on_every_tenant_table() -> None:
    async def flags(conn: asyncpg.Connection) -> Any:
        rows = await conn.fetch(
            "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
            "WHERE relname = ANY($1::text[]) AND relnamespace = 'public'::regnamespace",
            list(FORCED),
        )
        return {r["relname"]: (r["relrowsecurity"], r["relforcerowsecurity"]) for r in rows}

    assert run(flags) == {t: (True, True) for t in FORCED}


# ---------------------------------------------------------------- isolation


def test_no_tenant_sees_nothing() -> None:
    assert run(lambda c: counts(c, None)) == dict.fromkeys(COUNTED, 0)


@pytest.mark.parametrize("tenant", [A, B])
def test_each_tenant_sees_only_its_rows(tenant: uuid.UUID) -> None:
    assert run(lambda c: counts(c, tenant)) == dict.fromkeys(COUNTED, 1)

    async def foreign(conn: asyncpg.Connection) -> int:
        return await conn.fetchval("SELECT count(*) FROM tickets WHERE tenant_id <> $1", tenant)

    assert as_tenant(tenant, foreign) == 0


def test_tenant_setting_is_transaction_local() -> None:
    async def go(conn: asyncpg.Connection) -> tuple[int, int]:
        async with conn.transaction():
            await conn.execute("SELECT set_config('app.tenant_id', $1, true)", str(A))
            inside = await conn.fetchval("SELECT count(*) FROM tickets")
        after = await conn.fetchval("SELECT count(*) FROM tickets")
        return inside, after

    assert run(go) == (1, 0)


def test_cannot_write_another_tenants_rows() -> None:
    async def insert_for_b(conn: asyncpg.Connection) -> None:
        await conn.execute("INSERT INTO tickets (tenant_id, channel) VALUES ($1, 'chat')", B)

    with pytest.raises(asyncpg.InsufficientPrivilegeError, match="row-level security"):
        as_tenant(A, insert_for_b)

    async def update_b(conn: asyncpg.Connection) -> str:
        return await conn.execute("UPDATE tickets SET subject = 'x' WHERE tenant_id = $1", B)

    assert as_tenant(A, update_b) == "UPDATE 0"


def test_cannot_reference_another_tenants_parent() -> None:
    async def message_on_b_ticket(conn: asyncpg.Connection) -> None:
        # The owner can see every ticket; the app role cannot, so look the id up first.
        await conn.execute(
            "INSERT INTO messages (tenant_id, ticket_id, sender_type, body) "
            "VALUES ($1, $2, 'customer', 'x')",
            A,
            b_ticket,
        )

    b_ticket = run(
        lambda c: c.fetchval("SELECT id FROM tickets WHERE tenant_id = $1", B), OWNER_URL
    )
    with pytest.raises(asyncpg.ForeignKeyViolationError, match="does not exist in this tenant"):
        as_tenant(A, message_on_b_ticket)


def test_trigger_rejects_a_child_claiming_another_tenant() -> None:
    async def go(conn: asyncpg.Connection) -> None:
        # The parent is A's (visible); the child claims B: only the mismatch branch can fire.
        a_ticket = await conn.fetchval("SELECT id FROM tickets")
        await conn.execute(
            "INSERT INTO messages (tenant_id, ticket_id, sender_type, body) "
            "VALUES ($1, $2, 'customer', 'x')",
            B,
            a_ticket,
        )

    with pytest.raises(asyncpg.CheckViolationError, match="differs from the tenant"):
        as_tenant(A, go)


def test_cannot_move_own_row_to_another_tenant() -> None:
    async def go(conn: asyncpg.Connection) -> None:
        await conn.execute("UPDATE outbox SET tenant_id = $1", B)  # outbox has no parent trigger

    with pytest.raises(asyncpg.InsufficientPrivilegeError, match="row-level security"):
        as_tenant(A, go)


def test_app_can_draw_sequence_numbers_but_not_read_counters() -> None:
    async def insert(conn: asyncpg.Connection) -> None:
        number = await conn.fetchval(
            "INSERT INTO tickets (tenant_id, channel) VALUES ($1, 'chat') RETURNING number", A
        )
        raise _Rollback(number)

    with pytest.raises(_Rollback) as info:
        as_tenant(A, insert)
    assert info.value.args[0] >= 1

    async def read_counter(conn: asyncpg.Connection) -> None:
        await conn.fetchval("SELECT last_value FROM tickets_number_seq")

    with pytest.raises(asyncpg.InsufficientPrivilegeError, match="permission denied"):
        run(read_counter)


def test_child_without_tenant_copies_the_parents() -> None:
    async def go(conn: asyncpg.Connection) -> Any:
        ticket = await conn.fetchval("SELECT id FROM tickets")
        tenant = await conn.fetchval(
            "INSERT INTO messages (ticket_id, sender_type, body) "
            "VALUES ($1, 'customer', 'x') RETURNING tenant_id",
            ticket,
        )
        raise _Rollback(tenant)

    with pytest.raises(_Rollback) as info:
        as_tenant(A, go)
    assert info.value.args[0] == A


def test_user_roles_are_scoped_through_users() -> None:
    b_user = run(lambda c: c.fetchval("SELECT id FROM users WHERE tenant_id = $1", B), OWNER_URL)

    async def grant_b_user(conn: asyncpg.Connection) -> None:
        await conn.execute(
            "INSERT INTO user_roles (user_id, role_id) SELECT $1, id FROM roles LIMIT 1", b_user
        )

    with pytest.raises(asyncpg.InsufficientPrivilegeError, match="row-level security"):
        as_tenant(A, grant_b_user)


def test_audit_log_is_append_only() -> None:
    for statement in ("UPDATE audit_log SET action = 'x'", "DELETE FROM audit_log"):

        async def go(conn: asyncpg.Connection, sql: str = statement) -> None:
            await conn.execute(sql)

        with pytest.raises(asyncpg.InsufficientPrivilegeError, match="permission denied"):
            as_tenant(A, go)


@pytest.mark.parametrize("partition", ["messages_default", "audit_log_default"])
def test_partitions_cannot_be_read_around_the_policy(partition: str) -> None:
    async def go(conn: asyncpg.Connection) -> None:
        await conn.fetchval(f"SELECT count(*) FROM {partition}")  # noqa: S608

    with pytest.raises(asyncpg.InsufficientPrivilegeError, match="permission denied"):
        run(go)


def test_eval_runs_platform_rows_are_shared_but_read_only() -> None:
    async def visible(conn: asyncpg.Connection) -> Any:
        return await conn.fetch("SELECT tenant_id FROM eval_runs")

    assert {r["tenant_id"] for r in as_tenant(A, visible)} == {None, A}

    async def write_platform_row(conn: asyncpg.Connection) -> None:
        await conn.execute(
            "INSERT INTO eval_runs (tenant_id, dataset, git_sha, config, status) "
            "VALUES (NULL, 'gold', 'sha', '{}', 'done')"
        )

    with pytest.raises(asyncpg.InsufficientPrivilegeError, match="row-level security"):
        as_tenant(A, write_platform_row)


def test_tenant_cannot_take_over_platform_eval_runs() -> None:
    async def steal(conn: asyncpg.Connection) -> str:
        return await conn.execute("UPDATE eval_runs SET tenant_id = $1 WHERE tenant_id IS NULL", A)

    assert as_tenant(A, steal) == "UPDATE 0"

    async def delete(conn: asyncpg.Connection) -> None:
        await conn.execute("DELETE FROM eval_runs")

    with pytest.raises(asyncpg.InsufficientPrivilegeError, match="permission denied"):
        as_tenant(A, delete)


def test_outbox_relay_marks_events_and_nothing_else() -> None:
    async def go(conn: asyncpg.Connection) -> tuple[int, str]:
        async with conn.transaction():
            seen = await conn.fetchval("SELECT count(*) FROM outbox")  # every tenant's events
            marked = await conn.execute("UPDATE outbox SET published_at = now()")
            raise _Rollback(seen, marked)

    with pytest.raises(_Rollback) as info:
        run(go, app_url(RELAY_USER))
    assert info.value.args == (2, "UPDATE 2")

    for sql in ("UPDATE outbox SET payload = '{}'", "SELECT count(*) FROM tickets"):

        async def denied(conn: asyncpg.Connection, statement: str = sql) -> None:
            await conn.execute(statement)

        with pytest.raises(asyncpg.InsufficientPrivilegeError, match="permission denied"):
            run(denied, app_url(RELAY_USER))


# ---------------------------------------------------------------- through the app


def test_tenant_session_scopes_every_transaction() -> None:
    async def go() -> tuple[list[int], str | None]:
        engine = create_async_engine(app_url())
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            seen = []
            async with tenant_session(factory, A) as session:
                for _ in range(2):  # a second transaction after commit is scoped too
                    async with session.begin():
                        seen.append(await session.scalar(select(func.count()).select_from(Ticket)))
                        foreign = await session.scalar(
                            select(func.count()).select_from(Ticket).where(Ticket.tenant_id == B)
                        )
                        assert foreign == 0
            region = await TenantRegions(factory)(A)
            return seen, region
        finally:
            await engine.dispose()

    assert asyncio.run(go()) == ([1, 1], "us")


class _Rollback(Exception):
    pass
