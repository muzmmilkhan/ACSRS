"""Email channel against the local Postgres (FR-INT-02, LLD §3.2, §17.3).

Run from apps/api with the stack up (owner URL, as for the other integration tests):
  export DATABASE_URL=postgresql+asyncpg://acsrp:<pw>@localhost:5433/acsrp
  uv run pytest -m integration tests/integration/test_email_stack.py

It downgrades to base at the end: use a database with no data you need.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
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
from app.cli import main
from app.core import webhooks
from app.core.config import Settings
from app.db.tenant import tenant_session
from app.main import API_PREFIX
from app.services import email_outbound, tickets
from app.services.audit import Actor
from app.services.tickets import NewMessage

OWNER_URL = os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not OWNER_URL, reason="DATABASE_URL must point at local Postgres"),
]

API_DIR = Path(__file__).resolve().parents[2]
US = uuid.uuid4()
APP_USER = f"acsrp_email_test_{secrets.token_hex(4)}"
APP_PASSWORD = secrets.token_urlsafe(24)
SECRET = secrets.token_urlsafe(16)
MAILBOX = "support@acme.example"
URL = f"{API_PREFIX}/channels/email/inbound"
STAFF: dict[str, uuid.UUID] = {}


def dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


def app_url() -> str:
    assert OWNER_URL
    url = make_url(OWNER_URL).set(username=APP_USER, password=APP_PASSWORD)
    return url.render_as_string(hide_password=False)


async def owner(
    sql: str, *args: Any, tenant: uuid.UUID | None = None, url: str | None = None
) -> Any:
    conn = await asyncpg.connect(dsn(url or OWNER_URL or ""))
    try:
        async with conn.transaction():
            if tenant is not None:
                await conn.execute("SELECT set_config('app.tenant_id', $1, true)", str(tenant))
            return await conn.fetch(sql, *args)
    finally:
        await conn.close()


@pytest.fixture(scope="module", autouse=True)
def migrated() -> Iterator[None]:
    cfg = Config(str(API_DIR / "alembic.ini"))
    command.upgrade(cfg, "head")

    async def seed() -> None:
        await owner("INSERT INTO tenants (id, name, region) VALUES ($1, 'mail-us', 'us')", US)
        rows = await owner(
            "INSERT INTO users (tenant_id, email) VALUES ($1, 'agent@acme.example') RETURNING id",
            US,
            tenant=US,
        )
        STAFF["agent"] = rows[0]["id"]
        await owner(f"CREATE ROLE {APP_USER} LOGIN PASSWORD '{APP_PASSWORD}' IN ROLE app_role")

    try:
        asyncio.run(seed())
        args = ["email-mailbox", "--tenant-id", str(US), "--address", MAILBOX]
        assert main([*args, "--display-name", "Acme Support"]) == 0
        yield
    finally:
        asyncio.run(owner(f"DROP ROLE IF EXISTS {APP_USER}"))
        command.downgrade(cfg, "base")


class Mail:
    def __init__(self, client: TestClient, factory: Any) -> None:
        self.c, self.factory = client, factory

    def post(self, **fields: Any) -> dict[str, Any]:
        payload = {
            "recipient": MAILBOX,
            "message_id": f"<{uuid.uuid4().hex}@client.example>",
            "from": "jane@example.com",
            "subject": "Charged twice",
            "text": "Hello",
            **fields,
        }
        body = json.dumps(payload).encode()
        ts = int(time.time())
        headers = {
            webhooks.TIMESTAMP_HEADER: str(ts),
            webhooks.SIGNATURE_HEADER: webhooks.sign(SECRET, ts, body),
            "Content-Type": "application/json",
        }
        r = self.c.post(URL, content=body, headers=headers)
        assert r.status_code == 200, r.json()
        return {**r.json(), "sent_id": payload["message_id"].strip("<>")}

    def run(self, fn: Any) -> Any:
        async def go() -> Any:
            async with tenant_session(self.factory, US) as db:
                return await fn(db)

        return self.c.portal.call(go)  # type: ignore[union-attr]


@pytest.fixture
def mail() -> Iterator[Mail]:
    a = auth_app(settings=Settings(app_env="test", cell_region="us", email_webhook_secret=SECRET))
    engine = create_async_engine(app_url())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    a.app.state.db_sessionmaker = factory
    a.app.state.tenant_regions = TenantRegions(factory)
    with TestClient(a.app) as c:
        yield Mail(c, factory)
    asyncio.run(engine.dispose())


def rows(sql: str, *args: Any) -> list[Any]:
    return list(asyncio.run(owner(sql, *args, tenant=US)))


def test_a_new_email_opens_a_ticket_once(mail: Mail) -> None:
    first = mail.post(message_id="<new-1@client.example>", text="I was charged twice.")
    assert first["status"] == "created" and first["ticket_id"]
    again = mail.post(message_id="<new-1@client.example>", text="I was charged twice.")
    assert again == {**first, "status": "duplicate"}  # a provider retry

    (t,) = rows(
        "SELECT channel, subject, customer_id FROM tickets WHERE id = $1",
        uuid.UUID(first["ticket_id"]),
    )
    assert t["channel"] == "email" and t["subject"] == "Charged twice"
    (c,) = rows("SELECT email::text AS email FROM customers WHERE id = $1", t["customer_id"])
    assert c["email"] == "jane@example.com"
    queued = rows("SELECT topic FROM outbox WHERE payload->>'ticket_id' = $1", first["ticket_id"])
    assert [q["topic"] for q in queued] == ["queue:agent"]


def test_replies_thread_only_from_the_ticket_customer(mail: Mail) -> None:
    root = mail.post(message_id="<root-2@client.example>")
    same = mail.post(in_reply_to="<root-2@client.example>", **{"from": "JANE@example.com"})
    assert same["status"] == "added" and same["ticket_id"] == root["ticket_id"]
    stranger = mail.post(in_reply_to="<root-2@client.example>", **{"from": "mallory@evil.example"})
    assert stranger["status"] == "created" and stranger["ticket_id"] != root["ticket_id"]

    (number,) = rows("SELECT number FROM tickets WHERE id = $1", uuid.UUID(root["ticket_id"]))
    tagged = mail.post(subject=f"Re: Charged twice [#{number['number']}]")  # headers lost
    assert tagged["status"] == "added" and tagged["ticket_id"] == root["ticket_id"]
    tag_other = mail.post(subject=f"[#{number['number']}]", **{"from": "mallory@evil.example"})
    assert tag_other["ticket_id"] != root["ticket_id"]


def test_auto_replies_unknown_mailboxes_and_empty_mails_are_ignored(mail: Mail) -> None:
    auto = mail.post(headers={"Auto-Submitted": "auto-replied"}, text="I am out of office")
    assert auto == {**auto, "status": "ignored", "reason": "auto_reply", "ticket_id": None}
    assert mail.post(recipient="nobody@acme.example")["reason"] == "unknown_mailbox"
    assert mail.post(text="", html=None)["reason"] == "empty"
    assert not rows("SELECT 1 FROM email_message_ids WHERE message_id = $1", auto["sent_id"])


def test_staff_replies_are_queued_with_threading_and_answers_come_back(mail: Mail) -> None:
    first = mail.post(message_id="<root-4@client.example>", subject="Refund?")
    tid = uuid.UUID(first["ticket_id"])
    actor = Actor("user", str(STAFF["agent"]))

    async def reply(db: Any) -> Any:
        await tickets.take_over(db, tid, user_id=STAFF["agent"], actor=actor)
        internal = NewMessage("agent", "note", sender_id=STAFF["agent"], visibility="internal")
        await tickets.add_message(db, tid, internal, actor=actor)
        public = NewMessage("agent", "Refund issued.", sender_id=STAFF["agent"])
        return await tickets.add_message(db, tid, public, actor=actor)

    added = mail.run(reply)
    queued = rows(
        "SELECT payload FROM outbox WHERE topic = 'queue:notify' AND payload->>'ticket_id' = $1",
        str(tid),
    )
    assert len(queued) == 1  # the public reply only, not the note
    payload = json.loads(queued[0]["payload"])
    assert payload["task"] == "send_email" and payload["message_id"] == str(added.message.id)

    sender = email_outbound.LogSender()
    assert mail.c.portal.call(email_outbound.deliver, mail.factory, US, payload, sender)  # type: ignore[union-attr]
    (sent,) = sender.sent
    assert sent.to == "jane@example.com" and sent.from_address == MAILBOX
    assert sent.from_name == "Acme Support" and sent.body == "Refund issued."
    assert sent.in_reply_to == "root-4@client.example"
    assert sent.references == ("root-4@client.example",)
    assert re.fullmatch(r"Re: Refund\? \[#\d+\]", sent.subject) and not sent.auto_generated

    # The customer answers our email: it threads back by our Message-ID.
    answer = mail.post(in_reply_to=f"<{sent.message_id}>", references=[f"<{sent.message_id}>"])
    assert answer["status"] == "added" and answer["ticket_id"] == str(tid)
    (t,) = rows("SELECT status FROM tickets WHERE id = $1", tid)
    assert t["status"] == "human_handling"  # a person owns it: back to them


def test_a_reply_to_a_closed_ticket_opens_a_follow_up(mail: Mail) -> None:
    first = mail.post(message_id="<root-5@client.example>")
    tid = uuid.UUID(first["ticket_id"])
    rows("UPDATE tickets SET status = 'closed', closed_at = now() WHERE id = $1", tid)
    again = mail.post(in_reply_to="<root-5@client.example>", text="Back again")
    assert again["status"] == "created"
    (t,) = rows(
        "SELECT follows_ticket_id, channel FROM tickets WHERE id = $1",
        uuid.UUID(again["ticket_id"]),
    )
    assert t["follows_ticket_id"] == tid and t["channel"] == "email"
    later = mail.post(in_reply_to="<root-5@client.example>", text="And again")
    assert later["ticket_id"] == again["ticket_id"]  # follows the link, no third ticket


def test_mailboxes_are_tenant_scoped_and_audited() -> None:
    async def go() -> tuple[Any, Any, Any]:
        unscoped = await owner("SELECT count(*) AS n FROM email_mailboxes", url=app_url())
        found = await owner(
            "SELECT * FROM email_find_mailbox($1)", "SUPPORT@acme.example", url=app_url()
        )
        audited = await owner(
            "SELECT actor_id FROM audit_log"
            " WHERE action = 'email_mailbox.created' AND tenant_id = $1",
            US,
            tenant=US,
        )
        return unscoped, found, audited

    unscoped, found, audited = asyncio.run(go())
    assert unscoped[0]["n"] == 0
    assert found[0]["tenant_id"] == US and found[0]["enabled"] is True  # citext match
    assert [r["actor_id"] for r in audited] == ["cli:email-mailbox"]
