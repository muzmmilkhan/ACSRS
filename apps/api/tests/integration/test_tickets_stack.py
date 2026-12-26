"""Tickets, messages and channel ingestion against the local Postgres (LLD §3.3, FR-INT-04).

Run from apps/api with the stack up (owner URL, as for the other integration tests):
  export DATABASE_URL=postgresql+asyncpg://acsrp:<pw>@localhost:5433/acsrp
  uv run pytest -m integration tests/integration/test_tickets_stack.py

The services run as a throwaway login in app_role, so RLS and grants apply as in production.
It downgrades to base at the end: use a database with no data you need.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.errors import NotFound
from app.db.tenant import tenant_session
from app.services import tickets
from app.services.audit import Actor
from app.services.channels import InboundMessage, ingest
from app.services.tickets import CustomerRef, InvalidTransition, NewMessage, TicketClosed

OWNER_URL = os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not OWNER_URL, reason="DATABASE_URL must point at local Postgres"),
]

API_DIR = Path(__file__).resolve().parents[2]
T1, T2 = uuid.uuid4(), uuid.uuid4()
APP_USER = f"acsrp_tickets_test_{secrets.token_hex(4)}"
APP_PASSWORD = secrets.token_urlsafe(24)
STAFF: dict[uuid.UUID, uuid.UUID] = {}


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
    for i, tenant in enumerate((T1, T2)):
        await owner(
            "INSERT INTO tenants (id, name, region) VALUES ($1, $2, 'us')", tenant, f"tk-{i}"
        )
        rows = await owner(
            "INSERT INTO users (tenant_id, email) VALUES ($1, $2) RETURNING id",
            tenant,
            f"agent{i}@tickets.test",
            tenant=tenant,
        )
        STAFF[tenant] = rows[0]["id"]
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


def run(fn: Any) -> Any:
    async def go() -> Any:
        engine = create_async_engine(app_url())
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            return await fn(lambda tenant=T1: tenant_session(factory, tenant))
        finally:
            await engine.dispose()

    return asyncio.run(go())


def staff(tenant: uuid.UUID = T1) -> Actor:
    return Actor("user", str(STAFF[tenant]), "203.0.113.9", "req-t")


async def outbox(ticket_id: uuid.UUID, tenant: uuid.UUID = T1) -> list[Any]:
    rows = await owner(
        "SELECT topic, payload FROM outbox WHERE payload->>'ticket_id' = $1 ORDER BY id",
        str(ticket_id),
        tenant=tenant,
    )
    return [(r["topic"], json.loads(r["payload"])) for r in rows]  # asyncpg: jsonb is text


async def audit_actions(ticket_id: uuid.UUID, tenant: uuid.UUID = T1) -> list[str]:
    rows = await owner(
        "SELECT action FROM audit_log WHERE resource = 'ticket' AND resource_id = $1 "
        "ORDER BY chain_seq",
        str(ticket_id),
        tenant=tenant,
    )
    return [r["action"] for r in rows]


def customer_msg(body: str = "hello") -> NewMessage:
    return NewMessage("customer", body)


def test_ingest_opens_a_ticket_with_customer_message_and_queued_run() -> None:
    async def go(s: Any) -> Any:
        first = await ingest(
            s(),
            T1,
            InboundMessage(
                "api",
                "Charged twice",
                customer=CustomerRef(external_id="CRM-1", email="Jane@Example.test"),
                subject="Billing",
            ),
        )
        again = await ingest(
            s(),
            T1,
            InboundMessage("api", "Another", customer=CustomerRef(email="jane@example.test")),
        )
        return first, again, await outbox(first.ticket.id)

    first, again, queued = run(go)
    t = first.ticket
    assert first.created and t.status == "new" and t.channel == "api" and t.subject == "Billing"
    assert t.number > 0 and t.created_at is not None and t.mode == "copilot"
    assert first.message.sender_type == "customer" and first.message.ticket_id == t.id
    assert queued == [
        ("queue:agent", {"task": "run_agent", "ticket_id": str(t.id), "trigger": "new_message"})
    ]
    assert again.ticket.customer_id == t.customer_id  # same customer, by email (citext)


def test_an_email_only_customer_gains_its_crm_id() -> None:
    async def go(s: Any) -> Any:
        a = await ingest(
            s(), T1, InboundMessage("api", "a", customer=CustomerRef(email="o@x.test"))
        )
        b = await ingest(
            s(), T1, InboundMessage("api", "b", customer=CustomerRef("CRM-O", "O@x.test"))
        )
        c = await ingest(s(), T1, InboundMessage("api", "c", customer=CustomerRef("CRM-O")))
        rows = await owner(
            "SELECT external_id FROM customers WHERE id = $1", a.ticket.customer_id, tenant=T1
        )
        return a, b, c, rows[0]["external_id"]

    a, b, c, crm = run(go)
    assert a.ticket.customer_id == b.ticket.customer_id == c.ticket.customer_id
    assert crm == "CRM-O"


def test_customer_with_another_crm_id_is_not_merged() -> None:
    async def go(s: Any) -> Any:
        a = await ingest(
            s(), T1, InboundMessage("api", "a", customer=CustomerRef("CRM-A", "same@x.test"))
        )
        b = await ingest(
            s(), T1, InboundMessage("api", "b", customer=CustomerRef("CRM-B", "same@x.test"))
        )
        rows = await owner(
            "SELECT external_id, email::text AS email FROM customers WHERE id = ANY($1)",
            [a.ticket.customer_id, b.ticket.customer_id],
            tenant=T1,
        )
        return a, b, {r["external_id"]: r["email"] for r in rows}

    a, b, by_crm = run(go)
    assert a.ticket.customer_id != b.ticket.customer_id
    assert by_crm == {"CRM-A": "same@x.test", "CRM-B": None}


def test_the_state_machine_and_customer_replies() -> None:
    async def go(s: Any) -> Any:
        opened = await ingest(s(), T1, InboundMessage("chat", "help"))
        tid = opened.ticket.id
        steps = []
        await tickets.change_status(s(), tid, "ai_processing")  # the worker starts the run
        await tickets.change_status(s(), tid, "awaiting_customer")
        reply = await tickets.add_message(s(), tid, customer_msg("here is my order id"))
        steps.append((reply.ticket.status, reply.run_queued))
        with pytest.raises(InvalidTransition):
            await tickets.change_status(s(), tid, "closed")
        resolved = await tickets.change_status(s(), tid, "resolved")
        steps.append((resolved.status, resolved.resolved_at is not None, resolved.clarify_rounds))
        reopened = await tickets.add_message(s(), tid, customer_msg("still broken"))
        steps.append((reopened.ticket.status, reopened.run_queued, reopened.ticket.resolved_at))
        # A message while the AI works is only stored.
        during = await tickets.add_message(s(), tid, customer_msg("also this"))
        steps.append((during.ticket.status, during.run_queued))
        return steps, len(await outbox(tid)), await audit_actions(tid)

    steps, queued, audited = run(go)
    assert steps == [
        ("ai_processing", True),
        ("resolved", True, 0),
        ("ai_processing", True, None),
        ("ai_processing", False),
    ]
    assert queued == 3  # first message, the reply, the reopen
    assert audited == []  # nothing here was done by staff


def test_takeover_assign_and_human_mode() -> None:
    async def go(s: Any) -> Any:
        tid = (await ingest(s(), T1, InboundMessage("email", "refund?"))).ticket.id
        await tickets.change_status(s(), tid, "ai_processing")
        taken = await tickets.take_over(s(), tid, user_id=STAFF[T1], actor=staff())
        state = (taken.status, taken.mode, taken.assignee_id)
        replied = await tickets.add_message(
            s(), tid, NewMessage("agent", "On it", sender_id=STAFF[T1]), actor=staff()
        )
        back = await tickets.add_message(s(), tid, customer_msg("thanks, also..."))
        note = await tickets.add_message(
            s(), tid, NewMessage("agent", "internal note", visibility="internal"), actor=staff()
        )
        cleared = await tickets.assign(s(), tid, None, actor=staff())
        done = await tickets.change_status(s(), tid, "resolved", actor=staff(), reason="fixed")
        public = await tickets.list_messages(s(), tid, include_internal=False)
        everything = await tickets.list_messages(s(), tid, include_internal=True)
        return (
            state,
            replied.ticket.status,
            (back.ticket.status, back.run_queued),
            note.ticket.status,
            cleared.assignee_id,
            done.status,
            [m.body for m in public],
            len(everything),
            len(await outbox(tid)),
            await audit_actions(tid),
        )

    state, replied, back, note, cleared, done, public, total, queued, audited = run(go)
    assert state == ("human_handling", "human", STAFF[T1])
    assert replied == "awaiting_customer"
    assert back == ("human_handling", False)  # a person owns it: no AI run
    assert note == "human_handling"  # internal notes change nothing
    assert cleared is None and done == "resolved"
    assert public == ["refund?", "On it", "thanks, also..."] and total == 4
    assert queued == 1  # only the first message
    assert audited == [
        "ticket.taken_over",
        "ticket.status_changed",  # the agent's reply: human_handling -> awaiting_customer
        "ticket.assigned",
        "ticket.status_changed",  # resolved by staff
    ]


def test_closed_tickets_take_no_messages_and_threads_continue_on_a_new_ticket() -> None:
    later = datetime.now(UTC) + timedelta(hours=49)

    async def go(s: Any) -> Any:
        first = await ingest(s(), T1, InboundMessage("email", "q1", external_ref="<m1@x>"))
        tid = first.ticket.id
        same = await ingest(s(), T1, InboundMessage("email", "q1 again", external_ref="<m1@x>"))
        await tickets.change_status(s(), tid, "ai_processing")
        await tickets.change_status(s(), tid, "resolved")
        assert await tickets.close_resolved(s(), now=datetime.now(UTC)) == 0  # not 48 h yet
        closed = await tickets.close_resolved(s(), now=later)
        with pytest.raises(TicketClosed):
            await tickets.add_message(s(), tid, customer_msg("hello?"))
        follow = await ingest(s(), T1, InboundMessage("email", "q2", external_ref="<m1@x>"))
        next_msg = await ingest(s(), T1, InboundMessage("email", "q3", external_ref="<m1@x>"))
        old = await tickets.get_ticket(s(), tid)
        return same, closed, old, follow, next_msg

    same, closed, old, follow, next_msg = run(go)
    assert not same.created and same.ticket.id == old.id
    # >= 1: other tests' resolved tickets of this tenant are closed by the same sweep.
    assert closed >= 1 and old.status == "closed" and old.closed_at is not None
    assert follow.created and follow.ticket.id != old.id
    assert follow.ticket.follows_ticket_id == old.id and follow.message.metadata_ == {}
    assert follow.ticket.external_ref == "<m1@x>"
    assert not next_msg.created and next_msg.ticket.id == follow.ticket.id


def test_messages_to_a_closed_ticket_id_follow_its_follow_up_chain() -> None:
    async def go(s: Any) -> Any:
        async def close(tid: uuid.UUID) -> None:
            await tickets.change_status(s(), tid, "ai_processing")
            await tickets.change_status(s(), tid, "resolved")
            await tickets.close_resolved(s(), now=datetime.now(UTC) + timedelta(days=3))

        opened = await ingest(
            s(), T1, InboundMessage("chat", "first", customer=CustomerRef("CRM-CHAIN"))
        )
        old, who = opened.ticket.id, opened.ticket.customer_id
        await close(old)
        racing = await asyncio.gather(
            *(ingest(s(), T1, InboundMessage("chat", f"r{i}", ticket_id=old)) for i in range(5))
        )
        follow = racing[0].ticket.id
        await close(follow)
        chained = await ingest(s(), T1, InboundMessage("chat", "again", ticket_id=old))
        later = await ingest(s(), T1, InboundMessage("chat", "and again", ticket_id=old))
        mine = await ingest(
            s(),
            T1,
            InboundMessage("chat", "owner", ticket_id=chained.ticket.id, expect_customer=who),
        )
        return old, racing, follow, chained, later, who, mine

    old, racing, follow, chained, later, who, mine = run(go)
    assert {r.ticket.id for r in racing} == {follow} and sum(r.created for r in racing) == 1
    assert racing[0].ticket.follows_ticket_id == old
    # The follow-up closed too: the next message opens a follow-up of the follow-up.
    assert chained.created and chained.ticket.follows_ticket_id == follow
    assert not later.created and later.ticket.id == chained.ticket.id
    # Follow-ups keep the customer, so the widget's ownership check still passes on them.
    assert racing[0].ticket.customer_id == chained.ticket.customer_id == who
    assert not mine.created and mine.ticket.id == chained.ticket.id


def test_ingest_by_ticket_id_checks_the_expected_customer() -> None:
    async def go(s: Any) -> Any:
        mine = await ingest(s(), T1, InboundMessage("chat", "x", customer=CustomerRef("CRM-OWN")))
        tid, owner_id = mine.ticket.id, mine.ticket.customer_id
        with pytest.raises(NotFound):
            await ingest(
                s(), T1, InboundMessage("chat", "y", ticket_id=tid, expect_customer=uuid.uuid4())
            )
        ok = await ingest(
            s(), T1, InboundMessage("chat", "z", ticket_id=tid, expect_customer=owner_id)
        )
        return tid, ok

    tid, ok = run(go)
    assert not ok.created and ok.ticket.id == tid


OPEN_PATHS: dict[str, tuple[str, ...]] = {
    "new": (),
    "ai_processing": ("ai_processing",),
    "awaiting_customer": ("ai_processing", "awaiting_customer"),
    "awaiting_approval": ("ai_processing", "awaiting_approval"),
    "escalated": ("ai_processing", "escalated"),
    "resolved": ("ai_processing", "resolved"),
}


@pytest.mark.parametrize("status", [*OPEN_PATHS, "human_handling"])
def test_takeover_works_from_every_open_status(status: str) -> None:
    async def go(s: Any) -> Any:
        tid = (await ingest(s(), T1, InboundMessage("chat", status))).ticket.id
        for step in OPEN_PATHS.get(status, ()):
            await tickets.change_status(s(), tid, step)  # type: ignore[arg-type]
        if status == "human_handling":
            await tickets.take_over(s(), tid, user_id=STAFF[T1], actor=staff())
        before = (await tickets.get_ticket(s(), tid)).status
        taken = await tickets.take_over(s(), tid, user_id=STAFF[T1], actor=staff())
        return before, taken

    before, taken = run(go)
    assert before == status
    assert (taken.status, taken.mode, taken.assignee_id) == ("human_handling", "human", STAFF[T1])
    assert taken.resolved_at is None and taken.clarify_rounds == 0


def test_a_human_owned_ticket_reopens_to_the_human() -> None:
    async def go(s: Any) -> Any:
        tid = (await ingest(s(), T1, InboundMessage("chat", "q"))).ticket.id
        await tickets.take_over(s(), tid, user_id=STAFF[T1], actor=staff())
        resolved = await tickets.change_status(s(), tid, "resolved", actor=staff())
        reopened = await tickets.add_message(s(), tid, customer_msg("not fixed"))
        return resolved, reopened, len(await outbox(tid))

    resolved, reopened, queued = run(go)
    assert resolved.resolved_at is not None
    assert reopened.ticket.status == "human_handling" and reopened.ticket.resolved_at is None
    assert not reopened.run_queued and queued == 1  # only the first message


def test_human_handling_only_through_takeover_and_staff_messages_name_the_sender() -> None:
    async def go(s: Any) -> Any:
        tid = (await ingest(s(), T1, InboundMessage("chat", "q"))).ticket.id
        with pytest.raises(InvalidTransition):
            await tickets.change_status(s(), tid, "human_handling", actor=staff())
        with pytest.raises(ValueError, match="actor"):
            await tickets.add_message(s(), tid, NewMessage("agent", "hi"))
        return await tickets.get_ticket(s(), tid)

    ticket = run(go)
    assert ticket.status == "new" and ticket.mode == "copilot"


def test_a_new_thread_racing_with_itself_opens_one_ticket() -> None:
    async def go(s: Any) -> Any:
        results = await asyncio.gather(
            *(
                ingest(s(), T1, InboundMessage("email", f"m{i}", external_ref="<race@x>"))
                for i in range(6)
            )
        )
        return {r.ticket.id for r in results}, sum(r.created for r in results)

    ids, created = run(go)
    assert len(ids) == 1 and created == 1


def test_takeover_of_a_closed_ticket_and_other_tenants_are_refused() -> None:
    async def go(s: Any) -> Any:
        tid = (await ingest(s(), T1, InboundMessage("chat", "x"))).ticket.id
        with pytest.raises(NotFound):
            await tickets.get_ticket(s(T2), tid)  # RLS: invisible to another tenant
        with pytest.raises(NotFound):
            await tickets.add_message(s(T2), tid, customer_msg())
        with pytest.raises(NotFound):
            await ingest(s(T2), T2, InboundMessage("chat", "x", ticket_id=tid))
        await tickets.change_status(s(), tid, "ai_processing")
        await tickets.change_status(s(), tid, "resolved")
        await tickets.close_resolved(s(), now=datetime.now(UTC) + timedelta(days=3))
        with pytest.raises(InvalidTransition):
            await tickets.take_over(s(), tid, user_id=STAFF[T1], actor=staff())

    run(go)
