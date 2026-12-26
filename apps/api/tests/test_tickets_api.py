"""Ticket API pieces that need no database: idempotency, cursors, schemas, permissions.

The routes themselves run against Postgres in tests/integration/test_tickets_api_stack.py.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

import fakeredis
import pytest
from fastapi import FastAPI, Header, Request, Response
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError
from test_rbac import _calls, api_routes, lld_section

from app.api import pagination
from app.api.deps import REQUIRED_PERMISSIONS
from app.core import idempotency
from app.core.config import Settings
from app.core.errors import AppError, Unprocessable, install_error_handlers
from app.main import API_PREFIX
from app.schemas.tickets import ReplyIn, TicketCreateIn, TicketUpdateIn

# ---------------------------------------------------------------- idempotency


class Body(BaseModel):
    text: str


class Out(BaseModel):
    n: int


def idem_app(redis: Any) -> tuple[FastAPI, dict[str, int]]:
    app = FastAPI()
    app.state.redis = redis
    install_error_handlers(app, Settings(app_env="test"))
    calls = {"n": 0}

    @app.post("/things")
    async def make(
        request: Request,
        body: Body,
        key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> Response:
        async def run() -> tuple[int, Out]:
            calls["n"] += 1
            if body.text == "fail":
                raise Unprocessable("no")
            if body.text == "slow":
                await asyncio.sleep(0.2)
            return 201, Out(n=calls["n"])

        return await idempotency.once(
            request, tenant_id="t", principal_id="p", key=key, payload=body, run=run
        )

    return app, calls


def test_a_retry_with_the_same_key_gets_the_first_response() -> None:
    app, calls = idem_app(fakeredis.FakeAsyncRedis())
    with TestClient(app) as c:
        first = c.post("/things", json={"text": "a"}, headers={"Idempotency-Key": "k1"})
        again = c.post("/things", json={"text": "a"}, headers={"Idempotency-Key": "k1"})
        other = c.post("/things", json={"text": "a"}, headers={"Idempotency-Key": "k2"})
        none = c.post("/things", json={"text": "a"})
    assert first.status_code == again.status_code == 201
    assert first.json() == again.json() == {"n": 1}
    assert again.headers["idempotent-replayed"] == "true"
    assert "idempotent-replayed" not in first.headers
    assert other.json() == {"n": 2} and none.json() == {"n": 3} and calls["n"] == 3


def test_the_same_key_with_another_body_is_refused() -> None:
    app, calls = idem_app(fakeredis.FakeAsyncRedis())
    with TestClient(app) as c:
        c.post("/things", json={"text": "a"}, headers={"Idempotency-Key": "k"})
        r = c.post("/things", json={"text": "b"}, headers={"Idempotency-Key": "k"})
    assert r.status_code == 422 and r.json()["type"].endswith("unprocessable")
    assert calls["n"] == 1


def test_a_failed_request_is_not_stored_and_can_be_retried() -> None:
    redis = fakeredis.FakeAsyncRedis()
    app, calls = idem_app(redis)
    with TestClient(app) as c:
        h = {"Idempotency-Key": "k"}
        assert c.post("/things", json={"text": "fail"}, headers=h).status_code == 422
        assert c.post("/things", json={"text": "fail"}, headers=h).status_code == 422
    assert calls["n"] == 2  # ran twice: errors are not replayed
    assert asyncio.run(redis.keys("idem:http:*")) == []


def test_a_retry_while_the_first_runs_gets_409() -> None:
    app, calls = idem_app(fakeredis.FakeAsyncRedis())

    async def go() -> list[int]:
        import httpx

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            h = {"Idempotency-Key": "k"}
            rs = await asyncio.gather(
                c.post("/things", json={"text": "slow"}, headers=h),
                c.post("/things", json={"text": "slow"}, headers=h),
            )
        return sorted(r.status_code for r in rs)

    assert asyncio.run(go()) == [201, 409]
    assert calls["n"] == 1


def test_stored_responses_expire_after_24_hours() -> None:
    redis = fakeredis.FakeAsyncRedis()
    app, _ = idem_app(redis)
    with TestClient(app) as c:
        c.post("/things", json={"text": "a"}, headers={"Idempotency-Key": "k"})
    (key,) = asyncio.run(redis.keys("idem:http:t:p:*"))
    assert 0 < asyncio.run(redis.ttl(key)) <= idempotency.TTL_S
    assert b"k" not in key.split(b":")[-1]  # the key is stored hashed


@pytest.mark.parametrize("key", ["", "has space", "x" * 256, "tab\tkey"])
def test_malformed_keys_are_refused(key: str) -> None:
    app, calls = idem_app(fakeredis.FakeAsyncRedis())
    with TestClient(app) as c:
        r = c.post("/things", json={"text": "a"}, headers={"Idempotency-Key": key})
    assert r.status_code == 422 and calls["n"] == 0


class BrokenRedis:
    def register_script(self, _: str) -> Any:
        async def script(**_: Any) -> Any:
            raise RedisConnectionError("down")

        return script


def test_redis_down_runs_the_request_without_the_check() -> None:
    app, calls = idem_app(BrokenRedis())
    with TestClient(app) as c:
        h = {"Idempotency-Key": "k"}
        assert c.post("/things", json={"text": "a"}, headers=h).status_code == 201
        assert c.post("/things", json={"text": "a"}, headers=h).status_code == 201
    assert calls["n"] == 2


def test_keys_are_scoped_by_tenant_and_principal() -> None:
    assert idempotency.redis_key("t1", "p", "k") != idempotency.redis_key("t2", "p", "k")
    assert idempotency.redis_key("t", "p1", "k") != idempotency.redis_key("t", "p2", "k")


# ---------------------------------------------------------------- cursors


def test_cursor_round_trip() -> None:
    at, row = datetime(2026, 12, 26, 3, 4, 5, 123456, tzinfo=UTC), uuid.uuid4()
    assert pagination.decode(pagination.encode(at, row)) == (at, row)


@pytest.mark.parametrize("bad", ["", "!!!", "bm90LWEtY3Vyc29y", "MjAyNi0xMi0yNnxub3BlCg"])
def test_bad_cursors_are_422(bad: str) -> None:
    with pytest.raises(AppError) as err:
        pagination.decode(bad)
    assert err.value.status == 422


# ---------------------------------------------------------------- schemas


def create(**changes: Any) -> dict[str, Any]:
    return {"message": {"body": "Charged twice"}, **changes}


def test_the_lld_sample_create_body_is_accepted() -> None:
    body = TicketCreateIn.model_validate(
        {
            "channel": "api",
            "customer": {"external_id": "CRM-88812", "email": "jane@example.com"},
            "subject": "Charged twice",
            "message": {"body": "I was charged twice for my October invoice.", "attachments": []},
            "metadata": {"source_system": "zendesk", "external_ref": "ZD-1029"},
        }
    )
    assert body.metadata.external_ref == "ZD-1029"
    assert body.metadata.extras() == {"source_system": "zendesk"}


@pytest.mark.parametrize(
    "changes",
    [
        {"channel": "email"},  # email and chat have their own channels
        {"message": {"body": "   "}},
        {"message": {"body": "x", "attachments": [{"url": "http://evil"}]}},
        {"message": {"body": "x" * 100_001}},
        {"customer": {"email": "not-an-email"}},
        {"metadata": {"external_ref": " "}},
        {"metadata": {"blob": "x" * 5000}},
        {"unknown": 1},
        {"message": {"body": "a\x00b"}},
        {"subject": "a\x00"},
        {"metadata": {"external_ref": "r\x00"}},
        {"metadata": {"nested": {"k\x00": "v"}}},
        {"metadata": {"list": ["ok", "x\x00"]}},
    ],
)
def test_bad_create_bodies_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        TicketCreateIn.model_validate(create(**changes))


def test_patch_tells_clearing_the_assignee_from_leaving_it() -> None:
    assert "assignee_id" in TicketUpdateIn.model_validate({"assignee_id": None}).model_fields_set
    assert (
        "assignee_id" not in TicketUpdateIn.model_validate({"status": "resolved"}).model_fields_set
    )
    with pytest.raises(ValidationError):
        TicketUpdateIn.model_validate({"mode": "autopilot"})  # mode: takeover only
    with pytest.raises(ValidationError):
        ReplyIn.model_validate({"body": "x", "visibility": "secret"})


# ---------------------------------------------------------------- permissions


def _normalise(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path.split("?")[0])


def lld_permissions() -> dict[tuple[str, str], set[str]]:
    table: dict[tuple[str, str], set[str]] = {}
    for line in lld_section("### 7.2 Endpoints", "### 7.3").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 4 or not cells[1].startswith("`/"):
            continue
        path = API_PREFIX + _normalise(cells[1].strip("`").split("`")[0])
        codes = set(re.findall(r"`([a-z_]+:[a-z_:{}]+)`", cells[3]))
        for method in cells[0].split("/"):
            table[(method, path)] = codes
    return table


def test_mounted_routes_require_the_permission_in_the_lld_table() -> None:
    documented = lld_permissions()
    found, _ = api_routes()
    checked = 0
    for (method, path), route in found.items():
        expected = documented.get((method, _normalise(path)))
        if not expected:
            continue  # public or authenticated-only routes (test_rbac checks those)
        required = {
            p for call in _calls(route) for p in getattr(call, REQUIRED_PERMISSIONS, None) or ()
        }
        assert required == expected, (method, path)
        checked += 1
    assert checked >= 11  # the ticket, API key and audit routes
