"""Widget pieces that need no database: sessions, event filter, origins, CORS, WebSocket.

The REST endpoints run against Postgres in tests/integration/test_widget_stack.py.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import fakeredis
import pytest
from auth_fakes import auth_app
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core import events
from app.core.config import Settings
from app.main import API_PREFIX
from app.services.widget import (
    Site,
    WidgetSessions,
    customer_event,
    new_site_key,
    validate_origin,
)

ORIGIN = "https://shop.example"
TENANT = uuid.uuid4()


def site(**changes: Any) -> Site:
    base: dict[str, Any] = {
        "site_id": uuid.uuid4(),
        "tenant_id": TENANT,
        "allowed_origins": (ORIGIN,),
        "enabled": True,
    }
    return Site(**{**base, **changes})


# ---------------------------------------------------------------- sessions


def test_sessions_need_their_own_token_and_renew_on_use() -> None:
    redis = fakeredis.FakeAsyncRedis()
    store = WidgetSessions(redis, ttl_s=100)

    async def go() -> None:
        made, token = await store.create(site(), "HTTPS://Shop.Example/")
        assert made.origin == ORIGIN and made.ticket_id is None
        assert token.startswith("wst_") and token not in str(
            await redis.hgetall(f"session:widget:{made.sid}")
        )
        await redis.expire(f"session:widget:{made.sid}", 5)
        found = await store.authenticate(made.sid, token)
        assert found == made
        assert await redis.ttl(f"session:widget:{made.sid}") > 5  # renewed
        assert await store.authenticate(made.sid, token + "x") is None
        assert await store.authenticate(made.sid, "not-a-token") is None
        assert await store.authenticate("../../etc", token) is None
        other, other_token = await store.create(site(), ORIGIN)
        assert await store.authenticate(made.sid, other_token) is None

        ticket = uuid.uuid4()
        await store.set_ticket(made.sid, ticket)
        assert await store.ticket_of(made.sid) == ticket
        await redis.delete(f"session:widget:{other.sid}")
        await store.set_ticket(other.sid, ticket)  # expired: not recreated
        assert not await redis.exists(f"session:widget:{other.sid}")
        assert not await store.touch(other.sid)

    asyncio.run(go())


def test_site_keys_and_origins() -> None:
    assert new_site_key().startswith("wsk_") and new_site_key() != new_site_key()
    assert validate_origin("https://Shop.Example:8443/") == "https://shop.example:8443"
    assert validate_origin("http://localhost:3000") == "http://localhost:3000"
    for bad in ("http://shop.example", "https://shop.example/path", "shop.example", "*"):
        with pytest.raises(ValueError):
            validate_origin(bad)
    assert site().allows("https://SHOP.example")
    assert not site().allows("https://evil.example") and not site().allows(None)
    assert not site(enabled=False).allows(ORIGIN)


@pytest.mark.parametrize(
    ("event", "seen"),
    [
        ({"event": "token", "data": {"text": "Hi", "run_id": "r"}}, {"text": "Hi"}),
        (
            {
                "event": "message.completed",
                "data": {"message_id": "m", "body": "b", "model": "x", "sender_id": "u"},
            },
            {"message_id": "m", "body": "b"},
        ),
        ({"event": "message.completed", "data": {"body": "n", "visibility": "internal"}}, None),
        (
            {"event": "status", "data": {"status": "ai_processing", "run": 1}},
            {"status": "ai_processing"},
        ),
        ({"event": "status", "data": {"status": "escalated: fraud suspected"}}, None),
        ({"event": "escalated", "data": {"queue": "billing"}}, {}),
        ({"event": "approval.pending", "data": {"amount": 320}}, None),
        ({"event": "something.new", "data": {}}, None),
        ({"event": "token", "data": "not a dict"}, None),
    ],
)
def test_customers_see_only_safe_event_fields(event: dict[str, Any], seen: Any) -> None:
    out = customer_event(event)
    assert (out["data"] if out else None) == seen


# ---------------------------------------------------------------- HTTP


def widget_app(**settings: Any) -> tuple[TestClient, Any, fakeredis.FakeServer]:
    server = fakeredis.FakeServer()
    a = auth_app(settings=Settings(app_env="test", cell_region="us", **settings))
    a.app.state.redis = fakeredis.FakeAsyncRedis(server=server)
    return TestClient(a.app), a.app, server


def test_cors_preflight_and_headers_cover_only_the_widget() -> None:
    client, _, _ = widget_app()
    with client as c:
        pre = c.options(
            f"{API_PREFIX}/widget/sessions",
            headers={"Origin": ORIGIN, "Access-Control-Request-Method": "POST"},
        )
        assert pre.status_code == 204
        assert pre.headers["access-control-allow-origin"] == ORIGIN
        assert "authorization" in pre.headers["access-control-allow-headers"].lower()
        assert "access-control-allow-credentials" not in pre.headers
        denied = c.post(
            f"{API_PREFIX}/widget/sessions/{'a' * 32}/messages",
            json={"body": "hi"},
            headers={"Origin": ORIGIN},
        )
        assert denied.status_code == 401  # no token
        assert denied.headers["access-control-allow-origin"] == ORIGIN  # errors readable too
        staff = c.get(f"{API_PREFIX}/tickets", headers={"Origin": ORIGIN})
        assert "access-control-allow-origin" not in staff.headers


def test_widget_routes_need_a_valid_session() -> None:
    client, app, _ = widget_app()
    with client as c:
        store = WidgetSessions(app.state.redis, 100)
        made, token = asyncio.run(store.create(site(), ORIGIN))
        url = f"{API_PREFIX}/widget/sessions/{made.sid}/messages"
        assert c.get(url).status_code == 401
        assert c.get(url, headers={"Authorization": "Bearer wst_nope"}).status_code == 401
        wrong_origin = c.get(
            url, headers={"Authorization": f"Bearer {token}", "Origin": "https://evil.example"}
        )
        assert wrong_origin.status_code == 403


# ---------------------------------------------------------------- WebSocket


def publish(server: fakeredis.FakeServer, channel: str, event: str, data: dict[str, Any]) -> None:
    async def go() -> None:
        r = fakeredis.FakeAsyncRedis(server=server)
        await events.publish(r, channel, event, data)
        await r.aclose()

    asyncio.run(go())


def next_event(ws: Any) -> dict[str, Any]:
    while True:
        got: dict[str, Any] = ws.receive_json()
        if got["event"] != "ping":
            return got


def test_websocket_streams_filtered_events_and_follows_the_session() -> None:
    # A short heartbeat, so a wait for an event that was published too early ends quickly.
    client, app, server = widget_app(ws_heartbeat_s=0.1)
    with client as c:
        store = WidgetSessions(app.state.redis, 100)
        made, token = asyncio.run(store.create(site(), ORIGIN))
        first = uuid.uuid4()
        asyncio.run(store.set_ticket(made.sid, first))
        url = f"{API_PREFIX}/ws/widget/{made.sid}"
        with c.websocket_connect(url, headers={"Origin": ORIGIN}) as ws:
            ws.send_text(json.dumps({"type": "auth", "token": token}))
            assert next_event(ws)["event"] == "ready"
            publish(server, events.ticket_channel(first), "approval.pending", {"amount": 9})
            publish(server, events.ticket_channel(first), "token", {"text": "Hel", "run": "r"})
            assert next_event(ws) == {"event": "token", "data": {"text": "Hel"}}

            moved = uuid.uuid4()  # a follow-up ticket
            publish(
                server,
                events.session_channel(made.sid),
                events.SESSION_TICKET,
                {"ticket_id": str(moved)},
            )
            # Wait until the move is applied: events on the old ticket stop arriving.
            for _ in range(50):
                publish(server, events.ticket_channel(moved), "status", {"status": "new"})
                got = ws.receive_json()  # a ping when the publish came before the move
                if got["event"] == "status":
                    break
            assert got == {"event": "status", "data": {"status": "new"}}
            publish(server, events.ticket_channel(first), "token", {"text": "old"})
            publish(server, events.ticket_channel(moved), "token", {"text": "new"})
            while (got := next_event(ws))["event"] == "status":
                pass  # extra status events from the wait loop
            assert got == {"event": "token", "data": {"text": "new"}}


@pytest.mark.parametrize(
    ("first_frame", "origin", "code"),
    [
        ('{"type":"auth","token":"wst_wrong"}', ORIGIN, 4401),
        ("not json", ORIGIN, 4401),
        (None, "https://evil.example", 4403),  # right token, wrong page
    ],
)
def test_websocket_refuses_bad_auth_and_origins(
    first_frame: str | None, origin: str, code: int
) -> None:
    client, app, _ = widget_app()
    with client as c:
        made, token = asyncio.run(WidgetSessions(app.state.redis, 100).create(site(), ORIGIN))
        with c.websocket_connect(
            f"{API_PREFIX}/ws/widget/{made.sid}", headers={"Origin": origin}
        ) as ws:
            ws.send_text(first_frame or json.dumps({"type": "auth", "token": token}))
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_json()
    assert closed.value.code == code


def test_websocket_refuses_binary_and_oversized_auth_frames() -> None:
    client, app, _ = widget_app()
    with client as c:
        made, _ = asyncio.run(WidgetSessions(app.state.redis, 100).create(site(), ORIGIN))
        url = f"{API_PREFIX}/ws/widget/{made.sid}"
        frames: list[Any] = [
            lambda ws: ws.send_bytes(b"\x00\x01"),
            lambda ws: ws.send_text(json.dumps({"type": "auth", "token": "wst_" + "a" * 5000})),
        ]
        for send in frames:
            with c.websocket_connect(url, headers={"Origin": ORIGIN}) as ws:
                send(ws)
                with pytest.raises(WebSocketDisconnect) as closed:
                    ws.receive_json()
            assert closed.value.code == 4401


def test_websocket_caps_sockets_per_session_and_frees_them() -> None:
    client, app, _ = widget_app(ws_max_per_session=1, ws_heartbeat_s=30)
    with client as c:
        made, token = asyncio.run(WidgetSessions(app.state.redis, 100).create(site(), ORIGIN))
        url = f"{API_PREFIX}/ws/widget/{made.sid}"
        auth = json.dumps({"type": "auth", "token": token})
        with c.websocket_connect(url, headers={"Origin": ORIGIN}) as first:
            first.send_text(auth)
            assert first.receive_json()["event"] == "ready"
            with c.websocket_connect(url, headers={"Origin": ORIGIN}) as second:
                second.send_text(auth)
                with pytest.raises(WebSocketDisconnect) as closed:
                    second.receive_json()
            assert closed.value.code == 4429
        with c.websocket_connect(url, headers={"Origin": ORIGIN}) as again:  # slot freed
            again.send_text(auth)
            assert again.receive_json()["event"] == "ready"


def test_a_dead_sockets_lease_lapses() -> None:
    client, app, _ = widget_app(ws_max_per_session=1, ws_heartbeat_s=30)
    with client as c:
        made, token = asyncio.run(WidgetSessions(app.state.redis, 100).create(site(), ORIGIN))
        # A socket on a server that died: its lease expired and was never released.
        asyncio.run(app.state.redis.zadd(f"ws:conn:{made.sid}", {"dead": 1.0}))
        with c.websocket_connect(
            f"{API_PREFIX}/ws/widget/{made.sid}", headers={"Origin": ORIGIN}
        ) as ws:
            ws.send_text(json.dumps({"type": "auth", "token": token}))
            assert ws.receive_json()["event"] == "ready"


def test_websocket_connects_are_rate_limited_per_ip() -> None:
    client, app, _ = widget_app(rate_limit_widget_ws_ip_per_min=2)
    with client as c:
        made, _ = asyncio.run(WidgetSessions(app.state.redis, 100).create(site(), ORIGIN))
        url = f"{API_PREFIX}/ws/widget/{made.sid}"
        for _ in range(2):
            with c.websocket_connect(url, headers={"Origin": ORIGIN}) as ws:
                ws.send_text("{}")
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_json()
        with pytest.raises(WebSocketDisconnect) as refused:
            with c.websocket_connect(url, headers={"Origin": ORIGIN}):
                pass
    assert refused.value.code == 4429


def test_websocket_skips_malformed_events() -> None:
    client, app, server = widget_app(ws_heartbeat_s=30)
    with client as c:
        store = WidgetSessions(app.state.redis, 100)
        made, token = asyncio.run(store.create(site(), ORIGIN))
        ticket = uuid.uuid4()
        asyncio.run(store.set_ticket(made.sid, ticket))
        with c.websocket_connect(
            f"{API_PREFIX}/ws/widget/{made.sid}", headers={"Origin": ORIGIN}
        ) as ws:
            ws.send_text(json.dumps({"type": "auth", "token": token}))
            assert ws.receive_json()["event"] == "ready"

            async def junk() -> None:
                r = fakeredis.FakeAsyncRedis(server=server)
                session = events.session_channel(made.sid)
                await r.publish(events.ticket_channel(ticket), "[1, 2]")
                await r.publish(events.ticket_channel(ticket), "not json")
                await r.publish(session, '{"event":"session.ticket","data":{"ticket_id":"x"}}')
                await r.publish(session, '{"event":"session.ticket"}')
                await r.aclose()

            asyncio.run(junk())
            publish(server, events.ticket_channel(ticket), "token", {"text": "still here"})
            assert ws.receive_json() == {"event": "token", "data": {"text": "still here"}}


def test_failed_session_checks_are_rate_limited_per_ip() -> None:
    client, _, _ = widget_app(rate_limit_auth_fail_ip_per_min=3)
    with client as c:
        url = f"{API_PREFIX}/widget/sessions/{'b' * 32}/messages"
        bad = {"Authorization": "Bearer wst_x"}
        codes = [c.get(url, headers=bad).status_code for _ in range(5)]
    assert codes == [401, 401, 401, 429, 429]


def test_websocket_auth_times_out_and_heartbeats_until_the_session_expires() -> None:
    client, app, _ = widget_app(ws_auth_timeout_s=0.2, ws_heartbeat_s=0.2)
    with client as c:
        made, token = asyncio.run(WidgetSessions(app.state.redis, 100).create(site(), ORIGIN))
        url = f"{API_PREFIX}/ws/widget/{made.sid}"
        with c.websocket_connect(url, headers={"Origin": ORIGIN}) as ws:
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_json()  # never authenticated
        assert closed.value.code == 4401

        with c.websocket_connect(url, headers={"Origin": ORIGIN}) as ws:
            ws.send_text(json.dumps({"type": "auth", "token": token}))
            assert ws.receive_json()["event"] == "ready"
            assert ws.receive_json()["event"] == "ping"
            asyncio.run(app.state.redis.delete(f"session:widget:{made.sid}"))
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    ws.receive_json()
        assert closed.value.code == 4401
