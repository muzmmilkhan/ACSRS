"""Ticket REST endpoints against the local Postgres (LLD §7.2, FR-INT-03).

Run from apps/api with the stack up (owner URL, as for the other integration tests):
  export DATABASE_URL=postgresql+asyncpg://acsrp:<pw>@localhost:5433/acsrp
  uv run pytest -m integration tests/integration/test_tickets_api_stack.py

Redis is fakeredis (auth_app), so idempotency runs without the local Redis.
It downgrades to base at the end: use a database with no data you need.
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
from alembic import command
from alembic.config import Config
from auth_fakes import auth_app
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.deps import TenantRegions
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
APP_USER = f"acsrp_tapi_test_{secrets.token_hex(4)}"
APP_PASSWORD = secrets.token_urlsafe(24)
USERS: dict[str, uuid.UUID] = {}  # name -> id; "agent", "senior" in T1, "other" in T2
TICKETS = f"{API_PREFIX}/tickets"
SAMPLE = {  # LLD §7.3
    "channel": "api",
    "customer": {"external_id": "CRM-88812", "email": "jane@example.com"},
    "subject": "Charged twice",
    "message": {"body": "I was charged twice for my October invoice.", "attachments": []},
    "metadata": {"source_system": "zendesk", "external_ref": "ZD-1029"},
}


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
            "INSERT INTO tenants (id, name, region) VALUES ($1, $2, 'us')", tenant, f"tapi-{i}"
        )
    for name, tenant, status in (
        ("agent", T1, "active"),
        ("senior", T1, "active"),
        ("gone", T1, "disabled"),
        ("other", T2, "active"),
    ):
        rows = await owner(
            "INSERT INTO users (tenant_id, email, status) VALUES ($1, $2, $3) RETURNING id",
            tenant,
            f"{name}@tapi.test",
            status,
            tenant=tenant,
        )
        USERS[name] = rows[0]["id"]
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


class Api:
    def __init__(self, client: TestClient, app: Any) -> None:
        self.c, self.app = client, app

    def staff(self, name: str, roles: list[str], tenant: uuid.UUID = T1) -> dict[str, str]:
        user = USERS[name]
        fid, _ = asyncio.run(self.app.state.sessions.start(user, tenant))
        token, _ = self.app.state.access_tokens.issue(
            user_id=user, tenant_id=tenant, roles=roles, perms_ver=0, family_id=fid
        )
        return {"Authorization": f"Bearer {token}"}

    def key(self, scopes: list[str]) -> dict[str, str]:
        made = self.c.post(
            f"{API_PREFIX}/admin/api-keys",
            json={"name": f"crm-{secrets.token_hex(2)}", "scopes": scopes},
            headers=self.staff("senior", ["admin"]),
        )
        assert made.status_code == 201, made.json()
        return {"Authorization": f"Bearer {made.json()['key']}"}


@pytest.fixture
def api() -> Iterator[Api]:
    a = auth_app(settings=Settings(app_env="test", cell_region="us"))
    engine = create_async_engine(app_url())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    a.app.state.db_sessionmaker = factory
    a.app.state.tenant_regions = TenantRegions(factory)
    a.app.state.api_keys = ApiKeyAuthenticator(PostgresApiKeyDirectory(factory))
    with TestClient(a.app) as c:
        yield Api(c, a.app)
    asyncio.run(engine.dispose())


ALL_TICKETS = ["tickets:create", "tickets:read", "tickets:reply", "tickets:update"]


def test_create_is_idempotent_and_threads_by_external_ref(api: Api) -> None:
    c, key = api.c, api.key(ALL_TICKETS)
    h = {**key, "Idempotency-Key": "zd-1029-1"}
    first = c.post(TICKETS, json=SAMPLE, headers=h)
    assert first.status_code == 201, first.json()
    body = first.json()
    assert body["status"] == "new" and body["run_queued"] and body["created"]
    assert body["number"] > 0

    again = c.post(TICKETS, json=SAMPLE, headers=h)
    assert again.status_code == 201 and again.json() == body
    assert again.headers["idempotent-replayed"] == "true"
    changed = c.post(TICKETS, json={**SAMPLE, "subject": "x"}, headers=h)
    assert changed.status_code == 422

    # A new key, same thread: joins the open ticket (200, not a second ticket).
    joined = c.post(TICKETS, json=SAMPLE, headers=key)
    assert joined.status_code == 200 and joined.json()["id"] == body["id"]
    assert not joined.json()["created"]

    agent = api.staff("agent", ["agent"])
    detail = c.get(f"{TICKETS}/{body['id']}", headers=agent).json()
    assert detail["external_ref"] == "ZD-1029" and detail["subject"] == "Charged twice"
    assert detail["customer_id"] and detail["summary"] is None
    found = c.get(TICKETS, params={"external_ref": "ZD-1029"}, headers=agent).json()
    assert [t["id"] for t in found["items"]] == [body["id"]]
    msgs = c.get(f"{TICKETS}/{body['id']}/messages", headers=agent).json()["items"]
    assert [m["sender_type"] for m in msgs] == ["customer", "customer"]


def test_staff_reply_notes_takeover_and_what_api_keys_see(api: Api) -> None:
    c, key = api.c, api.key(ALL_TICKETS)
    agent = api.staff("agent", ["agent"])
    tid = c.post(TICKETS, json={"message": {"body": "help"}}, headers=key).json()["id"]

    taken = c.post(f"{TICKETS}/{tid}/takeover", headers=agent)
    assert taken.status_code == 200, taken.json()
    assert (taken.json()["status"], taken.json()["mode"]) == ("human_handling", "human")
    assert taken.json()["assignee_id"] == str(USERS["agent"])

    reply = c.post(f"{TICKETS}/{tid}/messages", json={"body": "On it"}, headers=agent)
    assert reply.status_code == 201, reply.json()
    assert reply.json()["ticket_status"] == "awaiting_customer"
    assert reply.json()["message"]["sender_id"] == str(USERS["agent"])
    note = c.post(
        f"{TICKETS}/{tid}/messages",
        json={"body": "refund pending", "visibility": "internal"},
        headers=agent,
    )
    assert note.status_code == 201 and note.json()["ticket_status"] == "awaiting_customer"

    # The external system forwards the customer's answer: back to the human, no AI run.
    answer = c.post(f"{TICKETS}/{tid}/messages", json={"body": "thanks"}, headers=key)
    assert answer.status_code == 201, answer.json()
    assert answer.json()["message"]["sender_type"] == "customer"
    assert answer.json()["ticket_status"] == "human_handling"
    assert not answer.json()["run_queued"] and not answer.json()["created_ticket"]

    staff_view = c.get(f"{TICKETS}/{tid}/messages", headers=agent).json()["items"]
    key_view = c.get(f"{TICKETS}/{tid}/messages", headers=key).json()["items"]
    assert [m["body"] for m in staff_view] == ["help", "On it", "refund pending", "thanks"]
    assert [m["body"] for m in key_view] == ["help", "On it", "thanks"]

    internal = c.post(
        f"{TICKETS}/{tid}/messages", json={"body": "x", "visibility": "internal"}, headers=key
    )
    assert internal.status_code == 422
    assert c.post(f"{TICKETS}/{tid}/takeover", headers=key).status_code == 403

    audit = c.get(
        f"{API_PREFIX}/audit", params={"resource_id": tid}, headers=api.staff("senior", ["admin"])
    ).json()["items"]
    assert [i["action"] for i in reversed(audit)] == ["ticket.taken_over", "ticket.status_changed"]


def test_patch_is_atomic_and_keeps_the_rules(api: Api) -> None:
    c, key = api.c, api.key(ALL_TICKETS)
    senior = api.staff("senior", ["senior_agent"])
    tid = c.post(TICKETS, json={"message": {"body": "q"}}, headers=key).json()["id"]
    url = f"{TICKETS}/{tid}"

    assert c.patch(url, json={}, headers=senior).status_code == 422
    assert c.patch(url, json={"mode": "autopilot"}, headers=senior).status_code == 422
    assert c.patch(url, json={"status": "human_handling"}, headers=senior).status_code == 409
    assert c.patch(url, json={"status": "closed"}, headers=senior).status_code == 409  # new->closed

    # A disabled or other-tenant assignee fails the whole PATCH: the status does not change.
    for bad in (USERS["gone"], USERS["other"], uuid.uuid4()):
        r = c.patch(url, json={"status": "ai_processing", "assignee_id": str(bad)}, headers=senior)
        assert r.status_code == 422, r.json()
    assert c.get(url, headers=senior).json()["status"] == "new"

    both = c.patch(
        url,
        json={"status": "ai_processing", "assignee_id": str(USERS["agent"]), "reason": "triage"},
        headers=senior,
    )
    assert both.status_code == 200, both.json()
    assert (both.json()["status"], both.json()["assignee_id"]) == (
        "ai_processing",
        str(USERS["agent"]),
    )
    cleared = c.patch(url, json={"assignee_id": None}, headers=senior).json()
    assert cleared["assignee_id"] is None and cleared["status"] == "ai_processing"
    kept = c.patch(url, json={"status": "resolved"}, headers=senior).json()
    assert kept["status"] == "resolved" and kept["resolved_at"] is not None


def test_a_key_message_to_a_closed_ticket_opens_a_follow_up(api: Api) -> None:
    c, key = api.c, api.key(ALL_TICKETS)
    tid = c.post(TICKETS, json={"message": {"body": "q"}}, headers=key).json()["id"]
    asyncio.run(
        owner(
            "UPDATE tickets SET status = 'closed', closed_at = now() WHERE id = $1",
            uuid.UUID(tid),
            tenant=T1,
        )
    )
    agent = api.staff("agent", ["agent"])
    closed = c.post(f"{TICKETS}/{tid}/messages", json={"body": "hi"}, headers=agent)
    assert closed.status_code == 409  # staff cannot write on a closed ticket
    follow = c.post(f"{TICKETS}/{tid}/messages", json={"body": "again"}, headers=key)
    assert follow.status_code == 201, follow.json()
    assert follow.json()["created_ticket"] and follow.json()["ticket_id"] != tid
    detail = c.get(f"{TICKETS}/{follow.json()['ticket_id']}", headers=agent).json()
    assert detail["follows_ticket_id"] == tid


def test_permissions_tenants_and_pagination(api: Api) -> None:
    c, key = api.c, api.key(ALL_TICKETS)
    ids = [
        c.post(TICKETS, json={"message": {"body": f"p{i}"}}, headers=key).json()["id"]
        for i in range(3)
    ]
    auditor = api.staff("senior", ["auditor"])
    assert c.get(f"{TICKETS}/{ids[0]}", headers=auditor).status_code == 200
    assert (
        c.post(f"{TICKETS}/{ids[0]}/messages", json={"body": "x"}, headers=auditor).status_code
        == 403
    )
    assert (
        c.patch(
            f"{TICKETS}/{ids[0]}", json={"status": "ai_processing"}, headers=auditor
        ).status_code
        == 403
    )
    read_only = api.key(["tickets:read"])
    assert c.post(TICKETS, json={"message": {"body": "x"}}, headers=read_only).status_code == 403
    assert c.get(TICKETS, headers={}).status_code == 401

    other = api.staff("other", ["admin"], tenant=T2)
    assert c.get(f"{TICKETS}/{ids[0]}", headers=other).status_code == 404
    assert c.get(f"{TICKETS}/{ids[0]}/messages", headers=other).status_code == 404
    assert c.post(f"{TICKETS}/{ids[0]}/takeover", headers=other).status_code == 404
    assert ids[0] not in {t["id"] for t in c.get(TICKETS, headers=other).json()["items"]}
    assert c.get(f"{TICKETS}/{uuid.uuid4()}/messages", headers=auditor).status_code == 404

    agent = api.staff("agent", ["agent"])
    seen, cursor = [], None
    while True:
        params: dict[str, Any] = {"limit": 1, "status": "new"}
        if cursor:
            params["cursor"] = cursor
        page = c.get(TICKETS, params=params, headers=agent).json()
        seen += [t["id"] for t in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen[:3] == list(reversed(ids))  # newest first, no gaps or repeats
    assert len(seen) == len(set(seen))
    assert c.get(TICKETS, params={"cursor": "junk"}, headers=agent).status_code == 422
    assert c.get(TICKETS, params={"status": "bogus"}, headers=agent).status_code == 422
