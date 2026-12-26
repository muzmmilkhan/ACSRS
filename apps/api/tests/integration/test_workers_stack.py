"""Workers against the local Postgres: outbox relay, NOTIFY, run gating, fallback (LLD §18).

Run from apps/api with the stack up (owner URL, as for the other integration tests):
  export DATABASE_URL=postgresql+asyncpg://acsrp:<pw>@localhost:5433/acsrp
  uv run pytest -m integration tests/integration/test_workers_stack.py

Redis and the broker are fakes. It downgrades to base at the end: use a database with no data
you need.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import asyncpg
import fakeredis
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.db.tenant import tenant_session
from app.services import tickets
from app.services.audit import Actor
from app.services.channels import InboundMessage, ingest
from app.services.email_outbound import LogSender
from app.services.tickets import CustomerRef
from app.workers import dlq, jobs
from app.workers.relay import OutboxRelay, Publisher
from app.workers.runtime import Resources

OWNER_URL = os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not OWNER_URL, reason="DATABASE_URL must point at local Postgres"),
]

API_DIR = Path(__file__).resolve().parents[2]
T1, T2 = uuid.uuid4(), uuid.uuid4()
SUFFIX = secrets.token_hex(4)
APP_USER, RELAY_USER = f"acsrp_worker_test_{SUFFIX}", f"acsrp_relay_test_{SUFFIX}"
PASSWORD = secrets.token_urlsafe(24)
STAFF: dict[uuid.UUID, uuid.UUID] = {}


def dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


def login_url(user: str) -> str:
    assert OWNER_URL
    url = make_url(OWNER_URL).set(username=user, password=PASSWORD)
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
    for i, tenant in enumerate((T1, T2)):
        await owner(
            "INSERT INTO tenants (id, name, region) VALUES ($1, $2, 'us')", tenant, f"wk-{i}"
        )
        rows = await owner(
            "INSERT INTO users (tenant_id, email) VALUES ($1, $2) RETURNING id",
            tenant,
            f"agent{i}@workers.test",
            tenant=tenant,
        )
        STAFF[tenant] = rows[0]["id"]
    await owner(f"CREATE ROLE {APP_USER} LOGIN PASSWORD '{PASSWORD}' IN ROLE app_role")
    await owner(f"CREATE ROLE {RELAY_USER} LOGIN PASSWORD '{PASSWORD}' IN ROLE outbox_relay")


@pytest.fixture(scope="module", autouse=True)
def migrated() -> Iterator[None]:
    cfg = Config(str(API_DIR / "alembic.ini"))
    command.upgrade(cfg, "head")
    try:
        asyncio.run(seed())
        yield
    finally:
        asyncio.run(owner(f"DROP ROLE IF EXISTS {APP_USER}"))
        asyncio.run(owner(f"DROP ROLE IF EXISTS {RELAY_USER}"))
        command.downgrade(cfg, "base")


@asynccontextmanager
async def worker() -> AsyncIterator[Resources]:
    """What a worker process holds: app-role sessions, (fake) Redis, the log sender."""
    engine = create_async_engine(login_url(APP_USER))
    try:
        yield Resources(
            settings=Settings(app_env="test"),
            factory=async_sessionmaker(engine, expire_on_commit=False),
            redis=fakeredis.FakeAsyncRedis(),
            sender=LogSender(),
            engine=engine,
        )
    finally:
        await engine.dispose()


async def new_ticket(r: Resources, tenant: uuid.UUID, body: str = "hello") -> uuid.UUID:
    async with tenant_session(r.factory, tenant) as db:
        done = await ingest(
            db, tenant, InboundMessage("api", body, customer=CustomerRef(email="c@workers.test"))
        )
    return done.ticket.id


class FakeSender:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send_task(self, name: str, **options: Any) -> None:
        self.sent.append({"name": name, **options})


def relay(sender: FakeSender, redis: Any, batch: int = 100) -> OutboxRelay:
    return OutboxRelay(dsn(login_url(RELAY_USER)), Publisher(sender, redis), redis, batch=batch)


async def unpublished(*ticket_ids: uuid.UUID) -> int:
    rows = await owner(
        "SELECT count(*) AS n FROM outbox WHERE published_at IS NULL "
        "AND payload->>'ticket_id' = ANY($1::text[])",
        [str(t) for t in ticket_ids],
    )
    return int(rows[0]["n"])


def test_relay_publishes_every_tenants_rows_once_and_dead_letters_unknown_tasks() -> None:
    async def go() -> None:
        async with worker() as r:
            a, b = await new_ticket(r, T1), await new_ticket(r, T2)
            bogus = uuid.uuid4()
            await owner(
                "INSERT INTO outbox (tenant_id, topic, payload) VALUES ($1, 'queue:agent', $2)",
                T1,
                json.dumps({"task": "drop_tables", "ticket_id": str(bogus)}),
                tenant=T1,
            )
            server = fakeredis.FakeServer()
            sender, redis = FakeSender(), fakeredis.FakeAsyncRedis(server=server)
            conn = await asyncpg.connect(dsn(login_url(RELAY_USER)))
            try:
                while await relay(sender, redis, batch=2).drain_once(conn):
                    pass
            finally:
                await conn.close()
            assert await unpublished(a, b, bogus) == 0
            ours = {s["kwargs"]["ticket_id"]: s for s in sender.sent}
            for ticket, tenant in ((a, T1), (b, T2)):
                sent = ours[str(ticket)]
                assert sent["name"] == "run_agent" and sent["queue"] == "agent"
                assert sent["kwargs"]["tenant_id"] == str(tenant)  # the row's, not the payload's
                assert sent["task_id"].startswith("outbox-")
            assert str(bogus) not in ours
            client = fakeredis.FakeRedis(server=server)
            dead = [job for _, job in dlq.entries(client, 100) if job.task == "drop_tables"]
            assert len(dead) == 1 and dead[0].error == "Unroutable"
            assert dead[0].kwargs == {"ticket_id": str(bogus)} and dead[0].tenant_id == str(T1)

    asyncio.run(go())


def test_concurrent_relays_skip_rows_another_has_claimed() -> None:
    async def go() -> None:
        async with worker() as r:
            ticket = await new_ticket(r, T1)
        held = await asyncpg.connect(dsn(login_url(RELAY_USER)))
        other = await asyncpg.connect(dsn(login_url(RELAY_USER)))
        try:
            tx = held.transaction()
            await tx.start()
            await held.fetch(
                "SELECT id FROM outbox WHERE published_at IS NULL FOR UPDATE SKIP LOCKED"
            )
            sender = FakeSender()
            assert await relay(sender, fakeredis.FakeAsyncRedis()).drain_once(other) == 0
            await tx.rollback()
            assert await relay(sender, fakeredis.FakeAsyncRedis()).drain_once(other) >= 1
            assert str(ticket) in {s["kwargs"]["ticket_id"] for s in sender.sent}
        finally:
            await held.close()
            await other.close()

    asyncio.run(go())


def test_commits_notify_the_relay_and_its_role_sees_only_the_outbox() -> None:
    async def go() -> None:
        conn = await asyncpg.connect(dsn(login_url(RELAY_USER)))
        woke = asyncio.Event()
        try:
            await conn.add_listener("outbox", lambda *_: woke.set())
            async with worker() as r:
                await new_ticket(r, T2)
            await asyncio.wait_for(woke.wait(), timeout=5)
            for sql in (
                "SELECT 1 FROM tickets",
                "DELETE FROM outbox",
                "UPDATE outbox SET topic = 'x'",
            ):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.execute(sql)
        finally:
            await conn.close()

    asyncio.run(go())


def test_queued_runs_start_only_for_ai_owned_tickets() -> None:
    async def go() -> None:
        async with worker() as r:
            ticket = await new_ticket(r, T1)
            assert await jobs.run_agent(r, str(T1), str(ticket)) == "pending"
            assert await jobs.run_agent(r, str(T2), str(ticket)) == "missing"  # RLS: other tenant
            assert await jobs.run_agent(r, str(T1), str(uuid.uuid4())) == "missing"
            assert not await r.redis.keys("lock:ticket:*")  # released
            actor = Actor("user", str(STAFF[T1]))
            async with tenant_session(r.factory, T1) as db:
                await tickets.take_over(db, ticket, user_id=STAFF[T1], actor=actor)
            assert await jobs.run_agent(r, str(T1), str(ticket)) == "skipped"

    asyncio.run(go())


def test_a_failed_ai_job_hands_the_ticket_to_people_once() -> None:
    async def go() -> None:
        async with worker() as r:
            ticket = await new_ticket(r, T2)
            # The job a dead-lettered run_agent queues on `system`.
            assert await jobs.ticket_fallback(r, str(T2), str(ticket), "run_agent") == "escalated"
            async with tenant_session(r.factory, T2) as db:
                assert not await tickets.fall_back_to_human(db, ticket, reason="again")
            assert await jobs.run_agent(r, str(T2), str(ticket)) == "skipped"
        (t,) = await owner(
            "SELECT mode, status, assignee_id FROM tickets WHERE id = $1", ticket, tenant=T2
        )
        assert (t["mode"], t["status"], t["assignee_id"]) == ("human", "escalated", None)
        events = await owner(
            "SELECT topic, payload FROM outbox WHERE payload->>'ticket_id' = $1 "
            "AND topic LIKE 'ws:%'",
            str(ticket),
            tenant=T2,
        )
        assert [(e["topic"], json.loads(e["payload"])) for e in events] == [
            (
                f"ws:tenant:{T2}:events",
                {"type": "ticket.escalated", "ticket_id": str(ticket), "reason": "ai_failed"},
            )
        ]
        audited = await owner(
            "SELECT actor_type, actor_id, details FROM audit_log "
            "WHERE action = 'ticket.ai_failed' AND tenant_id = $1",
            T2,
            tenant=T2,
        )
        assert [(a["actor_type"], a["actor_id"]) for a in audited] == [("system", "worker")]
        details = json.loads(audited[0]["details"])
        assert details == {
            "reason": "run_agent_failed",
            "from_status": "new",
            "status": "escalated",
        }

    asyncio.run(go())
