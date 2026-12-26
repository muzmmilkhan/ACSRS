"""RFC 7807 problem responses (LLD §7.1, §26)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core.config import Settings
from app.core.errors import Conflict, Forbidden, NotFound, RateLimited
from app.main import create_app


class Item(BaseModel):
    name: str
    qty: int


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    app = create_app(settings, readiness_checks={})

    @app.get("/boom/not-found")
    async def not_found() -> None:
        raise NotFound("Ticket not found")

    @app.get("/boom/forbidden")
    async def forbidden() -> None:
        raise Forbidden("Missing permission approvals:decide:high")

    @app.get("/boom/conflict")
    async def conflict() -> None:
        raise Conflict("Ticket locked by an active run", retry_after_s=5)

    @app.get("/boom/rate")
    async def rate() -> None:
        raise RateLimited(retry_after_s=30)

    @app.get("/boom/crash")
    async def crash() -> None:
        raise RuntimeError("secret internals: dsn=postgresql://u:p@db")

    @app.post("/boom/items")
    async def items(item: Item) -> Item:
        return item

    return app


@pytest.fixture
def c(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def assert_problem(r: Any, status: int, slug: str) -> dict[str, Any]:
    assert r.status_code == status
    assert r.headers["content-type"].startswith("application/problem+json")
    body = r.json()
    assert body["type"] == f"https://acsrp.dev/errors/{slug}"
    assert body["status"] == status
    assert body["instance"] == r.request.url.path
    assert body["trace_id"] == r.headers["x-request-id"] or status == 500
    return dict(body)


def test_not_found(c: TestClient) -> None:
    body = assert_problem(c.get("/boom/not-found"), 404, "not-found")
    assert body["detail"] == "Ticket not found"


def test_forbidden(c: TestClient) -> None:
    body = assert_problem(c.get("/boom/forbidden"), 403, "forbidden")
    assert body["title"] == "Forbidden"


def test_conflict_has_retry_hint(c: TestClient) -> None:
    r = c.get("/boom/conflict")
    assert_problem(r, 409, "conflict")
    assert r.headers["retry-after"] == "5"


def test_rate_limited_has_retry_after(c: TestClient) -> None:
    r = c.get("/boom/rate")
    assert_problem(r, 429, "rate-limited")
    assert r.headers["retry-after"] == "30"


def test_validation_errors_list_fields_without_echoing_input(c: TestClient) -> None:
    r = c.post("/boom/items", json={"name": "x", "qty": "not-a-number-SECRET"})
    body = assert_problem(r, 422, "validation")
    errors = body["errors"]
    assert isinstance(errors, list) and errors[0]["loc"] == ["body", "qty"]
    assert "SECRET" not in r.text


def test_unknown_route_is_a_problem(c: TestClient) -> None:
    assert_problem(c.get("/nope"), 404, "not-found")


def test_unhandled_exception_is_500_without_internals(c: TestClient) -> None:
    r = c.get("/boom/crash")
    assert r.status_code == 500
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["type"] == "https://acsrp.dev/errors/internal"
    assert "secret" not in r.text and "postgresql" not in r.text


def test_request_id_is_kept_when_valid_and_replaced_when_not(c: TestClient) -> None:
    r = c.get("/healthz", headers={"X-Request-ID": "abc12345-req"})
    assert r.headers["x-request-id"] == "abc12345-req"
    r = c.get("/healthz", headers={"X-Request-ID": "bad id\nwith newline"})
    assert r.headers["x-request-id"] != "bad id\nwith newline"
    assert len(r.headers["x-request-id"]) == 32


def test_500_keeps_request_id_header(c: TestClient) -> None:
    r = c.get("/boom/crash", headers={"X-Request-ID": "req-500-abcdef"})
    assert r.status_code == 500
    assert r.headers.get("x-request-id") == "req-500-abcdef"
    assert r.json()["trace_id"] == "req-500-abcdef"


def test_500_is_logged_once_with_request_id(
    c: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    capsys.readouterr()
    c.get("/boom/crash", headers={"X-Request-ID": "req-log-500-x"})
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    errors = [x for x in lines if x.get("event") == "unhandled_error"]
    assert len(errors) == 1
    assert errors[0]["request_id"] == "req-log-500-x"
    assert "postgresql://u:p@" not in errors[0]["exception"]


def test_request_id_with_trailing_newline_is_replaced(c: TestClient) -> None:
    from app.core.middleware import _VALID_ID

    assert _VALID_ID.fullmatch("abcdefgh\n") is None
    assert _VALID_ID.fullmatch("abcdefgh") is not None


def test_unmatched_paths_are_not_logged_raw(
    c: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    capsys.readouterr()
    c.get("/api/v1/no-such-thing/jo@mail.com")
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    access = [x for x in lines if x.get("event") == "http.request"]
    assert access and access[-1]["path"] == "unmatched"


def test_matched_paths_are_logged_as_their_full_template(
    c: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    capsys.readouterr()
    c.get(f"/api/v1/tickets/{uuid.uuid4()}")  # 401, but the route matched
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    access = [x for x in lines if x.get("event") == "http.request"]
    assert access and access[-1]["path"] == "/api/v1/tickets/{ticket_id}"
