"""Chat widget against the local Postgres (LLD §7.2, §16.2, §19, FR-INT-01).

Run from apps/api with the stack up (owner URL, as for the other integration tests):
  export DATABASE_URL=postgresql+asyncpg://acsrp:<pw>@localhost:5433/acsrp
  uv run pytest -m integration tests/integration/test_widget_stack.py

Redis is fakeredis (auth_app). It downgrades to base at the end: use a database with no
data you need.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import asyncpg
import fakeredis
import pytest
from alembic import command
from alembic.config import Config
from auth_fakes import auth_app
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.deps import TenantRegions
from app.cli import main
from app.core.config import Settings
from app.main import API_PREFIX

OWNER_URL = os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not OWNER_URL, reason="DATABASE_URL must point at local Postgres"),
]

API_DIR = Path(__file__).resolve().parents[2]
US, EU = uuid.uuid4(), uuid.uuid4()
APP_USER = f"acsrp_widget_test_{secrets.token_hex(4)}"
APP_PASSWORD = secrets.token_urlsafe(24)
ORIGIN = "https://shop.example"
KEYS: dict[str, str] = {}
STAFF: dict[str, uuid.UUID] = {}
SESSIONS = f"{API_PREFIX}/widget/sessions"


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


def site_key(capsys: pytest.CaptureFixture[str], tenant: uuid.UUID, *origins: str) -> str:
    args = ["widget-site", "--tenant-id", str(tenant), "--name", "Shop"]
    for o in origins:
        args += ["--origin", o]
    assert main(args) == 0
    out = capsys.readouterr().out
    match = re.search(r"site key: (wsk_\S+)", out)
    assert match, out
    return match.group(1)


@pytest.fixture(scope="module", autouse=True)
def migrated() -> Iterator[None]:
    cfg = Config(str(API_DIR / "alembic.ini"))
    command.upgrade(cfg, "head")

    async def seed() -> None:
        await owner("INSERT INTO tenants (id, name, region) VALUES ($1, 'w-us', 'us')", US)
        await owner("INSERT INTO tenants (id, name, region) VALUES ($1, 'w-eu', 'eu')", EU)
        rows = await owner(
            "INSERT INTO users (tenant_id, email) VALUES ($1, 'agent@w.test') RETURNING id",
            US,
            tenant=US,
        )
        STAFF["agent"] = rows[0]["id"]
        await owner(f"CREATE ROLE {APP_USER} LOGIN PASSWORD '{APP_PASSWORD}' IN ROLE app_role")

    try:
        asyncio.run(seed())
        yield
    finally:
        asyncio.run(owner(f"DROP ROLE IF EXISTS {APP_USER}"))
        command.downgrade(cfg, "base")


@pytest.fixture(autouse=True)
def _sites(capsys: pytest.CaptureFixture[str]) -> None:
    if not KEYS:
        KEYS["us"] = site_key(capsys, US, ORIGIN, "http://localhost:3000")
        KEYS["eu"] = site_key(capsys, EU, "https://eu.example")
        KEYS["off"] = site_key(capsys, US, ORIGIN)
        asyncio.run(
            owner(
                "UPDATE widget_sites SET enabled = false WHERE site_key = $1",
                KEYS["off"],
                tenant=US,
            )
        )


class Widget:
    def __init__(self, client: TestClient, app: Any, server: fakeredis.FakeServer) -> None:
        self.c, self.app, self.server = client, app, server

    def start(self, key: str | None = None, origin: str = ORIGIN) -> tuple[str, dict[str, str]]:
        r = self.c.post(SESSIONS, json={"site_key": key or KEYS["us"]}, headers={"Origin": origin})
        assert r.status_code == 201, r.json()
        body = r.json()
        return body["session_id"], {"Authorization": f"Bearer {body['token']}", "Origin": origin}

    def say(self, sid: str, h: dict[str, str], text: str, **headers: str) -> Any:
        return self.c.post(
            f"{SESSIONS}/{sid}/messages", json={"body": text}, headers={**h, **headers}
        )

    def staff(self) -> dict[str, str]:
        user = STAFF["agent"]
        fid, _ = asyncio.run(self.app.state.sessions.start(user, US))
        token, _ = self.app.state.access_tokens.issue(
            user_id=user, tenant_id=US, roles=["agent"], perms_ver=0, family_id=fid
        )
        return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def widget() -> Iterator[Widget]:
    server = fakeredis.FakeServer()
    a = auth_app(
        settings=Settings(
            app_env="test",
            cell_region="us",
            rate_limit_widget_session_per_min=6,
            ws_heartbeat_s=0.2,
        )
    )
    redis = fakeredis.FakeAsyncRedis(server=server)
    a.app.state.redis = redis
    from app.core.rate_limit import RateLimiter

    a.app.state.rate_limiter = RateLimiter(redis)
    engine = create_async_engine(app_url())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    a.app.state.db_sessionmaker = factory
    a.app.state.tenant_regions = TenantRegions(factory)
    with TestClient(a.app) as c:
        yield Widget(c, a.app, server)
    asyncio.run(engine.dispose())


def test_sessions_need_an_enabled_site_from_an_allowed_origin_in_this_region(
    widget: Widget,
) -> None:
    c = widget.c
    for key, headers in (
        (KEYS["us"], {"Origin": "https://evil.example"}),
        (KEYS["us"], {}),  # no Origin
        ("wsk_" + "x" * 30, {"Origin": ORIGIN}),  # unknown
        ("junk", {"Origin": ORIGIN}),
        (KEYS["off"], {"Origin": ORIGIN}),  # disabled
        (KEYS["eu"], {"Origin": "https://eu.example"}),  # another cell's tenant
    ):
        r = c.post(SESSIONS, json={"site_key": key}, headers=headers)
        assert r.status_code == 403, (key, headers, r.json())
    sid, _ = widget.start()
    assert re.fullmatch(r"[0-9a-f]{32}", sid)
    widget.start(origin="http://localhost:3000")


def test_a_conversation_is_one_ticket_with_history_and_idempotent_sends(widget: Widget) -> None:
    sid, h = widget.start()
    url = f"{SESSIONS}/{sid}/messages"
    assert widget.c.get(url, headers=h).json() == {"items": [], "next_cursor": None}

    # Concurrent first messages open one ticket (the thread lock on widget:{sid}).
    with ThreadPoolExecutor(3) as pool:
        sent = list(pool.map(lambda i: widget.say(sid, h, f"m{i}"), range(3)))
    assert [r.status_code for r in sent] == [201, 201, 201], [r.json() for r in sent]
    rows = asyncio.run(
        owner(
            "SELECT id, channel, status FROM tickets WHERE external_ref = $1",
            f"widget:{sid}",
            tenant=US,
        )
    )
    assert len(rows) == 1 and rows[0]["channel"] == "chat"
    ticket = rows[0]["id"]

    again = widget.say(sid, h, "dup", **{"Idempotency-Key": "k1"})
    replay = widget.say(sid, h, "dup", **{"Idempotency-Key": "k1"})
    assert replay.headers.get("idempotent-replayed") == "true" and replay.json() == again.json()
    assert set(again.json()) == {"id", "sender_type", "body", "created_at"}  # no internals

    staff = widget.staff()
    tickets = f"{API_PREFIX}/tickets/{ticket}"
    assert widget.c.post(f"{tickets}/takeover", headers=staff).status_code == 200
    widget.c.post(
        f"{tickets}/messages", json={"body": "note", "visibility": "internal"}, headers=staff
    )
    widget.c.post(f"{tickets}/messages", json={"body": "Hello from Sam"}, headers=staff)
    seen = widget.c.get(url, headers=h).json()["items"]
    assert sorted(m["body"] for m in seen[:3]) == ["m0", "m1", "m2"]
    assert [m["body"] for m in seen[3:]] == ["dup", "Hello from Sam"]
    assert seen[-1]["sender_type"] == "agent"

    # Another session cannot read this one.
    _, other_h = widget.start()
    assert widget.c.get(url, headers=other_h).status_code == 401


def test_a_closed_conversation_continues_on_a_follow_up(widget: Widget) -> None:
    sid, h = widget.start()
    assert widget.say(sid, h, "first").status_code == 201
    (row,) = asyncio.run(
        owner("SELECT id FROM tickets WHERE external_ref = $1", f"widget:{sid}", tenant=US)
    )
    asyncio.run(
        owner(
            "UPDATE tickets SET status = 'closed', closed_at = now() WHERE id = $1",
            row["id"],
            tenant=US,
        )
    )
    assert widget.say(sid, h, "back again").status_code == 201
    rows = asyncio.run(
        owner(
            "SELECT id, follows_ticket_id FROM tickets WHERE external_ref = $1 ORDER BY created_at",
            f"widget:{sid}",
            tenant=US,
        )
    )
    assert len(rows) == 2 and rows[1]["follows_ticket_id"] == row["id"]
    history = widget.c.get(f"{SESSIONS}/{sid}/messages", headers=h).json()["items"]
    # The whole conversation: the closed ticket's messages and the follow-up's.
    assert [m["body"] for m in history] == ["first", "back again"]


def test_staff_replies_reach_the_widget_live(widget: Widget) -> None:
    sid, h = widget.start()
    assert widget.say(sid, h, "is anyone there?").status_code == 201
    (row,) = asyncio.run(
        owner("SELECT id FROM tickets WHERE external_ref = $1", f"widget:{sid}", tenant=US)
    )
    staff = widget.staff()
    with widget.c.websocket_connect(
        f"{API_PREFIX}/ws/widget/{sid}", headers={"Origin": ORIGIN}
    ) as ws:
        ws.send_text(json.dumps({"type": "auth", "token": h["Authorization"].split()[1]}))
        assert ws.receive_json()["event"] == "ready"
        r = widget.c.post(
            f"{API_PREFIX}/tickets/{row['id']}/messages",
            json={"body": "Yes, Sam here"},
            headers=staff,
        )
        assert r.status_code == 201, r.json()
        while (got := ws.receive_json())["event"] == "ping":
            pass
    assert got["event"] == "message.completed"
    assert got["data"]["body"] == "Yes, Sam here" and got["data"]["sender_type"] == "agent"
    assert "sender_id" not in got["data"] and "visibility" not in got["data"]


def test_message_rate_limit_per_session(widget: Widget) -> None:
    sid, h = widget.start()
    codes = [widget.say(sid, h, f"spam {i}").status_code for i in range(7)]
    assert codes == [201] * 6 + [429]


def test_sites_are_tenant_scoped_and_creation_is_audited() -> None:
    async def go() -> tuple[int, int, list[Any]]:
        unscoped = await owner("SELECT count(*) AS n FROM widget_sites", url=app_url())
        scoped = await owner("SELECT count(*) AS n FROM widget_sites", tenant=US, url=app_url())
        found = await owner("SELECT * FROM widget_find_site($1)", KEYS["us"], url=app_url())
        audited = await owner(
            # Explicit tenant filter: the local owner role may bypass RLS (superuser).
            "SELECT actor_id, details FROM audit_log "
            "WHERE action = 'widget_site.created' AND tenant_id = $1",
            US,
            tenant=US,
        )
        return unscoped[0]["n"], scoped[0]["n"], [found, audited]

    unscoped, scoped, (found, audited) = asyncio.run(go())
    assert unscoped == 0 and scoped == 2  # "us" and "off"
    assert found[0]["tenant_id"] == US and list(found[0]["allowed_origins"]) == [
        "http://localhost:3000",
        ORIGIN,
    ]
    assert {r["actor_id"] for r in audited} == {"cli:widget-site"} and len(audited) == 2
    assert "site_key" not in json.loads(audited[0]["details"])
