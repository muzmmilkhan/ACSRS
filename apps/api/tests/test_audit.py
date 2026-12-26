"""Audit log: canonical hashing, input rules and the audited auth events (LLD §4.2, BR-23).

The chain against Postgres (locking, verification, tampering, immutability, GET /audit) is in
tests/integration/test_audit_stack.py.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from auth_fakes import US, auth_app
from test_auth import REFRESH, bearer, login, post_with_cookie, with_probe

from app.db.models import AuditLog
from app.services import audit
from app.services.audit import (
    Actor,
    InvalidAuditEvent,
    canonical,
    chain_hash,
    normalise_ip,
    row_hash,
)

T = uuid.UUID("11111111-1111-1111-1111-111111111111")
WHEN = datetime(2026, 12, 26, 1, 2, 3, 456789, tzinfo=UTC)


def fields(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "tenant_id": T,
        "chain_seq": 1,
        "actor_type": "user",
        "actor_id": "u1",
        "action": "api_key.created",
        "resource": "api_key",
        "resource_id": "k1",
        "details": {"b": 1, "a": [1, 2]},
        "ip": "203.0.113.9",
        "trace_id": "req-1",
        "created_at": WHEN,
    }
    return {**base, **changes}


# ---------------------------------------------------------------- canonical form and hash


def test_canonical_row_is_sorted_compact_json_in_utc() -> None:
    row = json.loads(canonical(**fields()))
    assert list(row) == sorted(row)
    assert row["created_at"] == "2026-12-26T01:02:03.456789Z"
    assert row["tenant_id"] == str(T) and "id" not in row
    assert " " not in canonical(**fields())
    # The same instant in another zone gives the same text.
    from datetime import timedelta, timezone

    shifted = WHEN.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert canonical(**fields(created_at=shifted)) == canonical(**fields())


def test_chain_hash_is_sha256_of_prev_and_row() -> None:
    text = canonical(**fields())
    assert chain_hash(None, text) == hashlib.sha256(text.encode()).hexdigest()
    assert chain_hash("abc", text) == hashlib.sha256(("abc" + text).encode()).hexdigest()


@pytest.mark.parametrize(
    "change",
    [
        {"actor_id": "u2"},
        {"action": "api_key.revoked"},
        {"details": {"b": 2, "a": [1, 2]}},
        {"chain_seq": 2},
        {"ip": None},
        {"created_at": WHEN.replace(microsecond=0)},
        {"tenant_id": uuid.uuid4()},
    ],
)
def test_any_change_changes_the_hash(change: dict[str, Any]) -> None:
    assert chain_hash(None, canonical(**fields(**change))) != chain_hash(
        None, canonical(**fields())
    )


def test_row_hash_matches_what_append_computes() -> None:
    f = fields(chain_seq=2)
    row = AuditLog(**{k: v for k, v in f.items()}, prev_hash="p" * 64, hash="")
    assert row_hash(row) == chain_hash("p" * 64, canonical(**f))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("203.0.113.9", "203.0.113.9"),
        ("2001:DB8::1", "2001:db8::1"),
        ("203.0.113.9/32", "203.0.113.9"),  # INET may come back with a mask
        (None, None),
        ("unknown", None),
        ("testclient", None),
        ("fe80::1%eth0", "fe80::1"),  # INET has no zone ids
    ],
)
def test_ip_is_normalised_as_inet_returns_it(value: str | None, expected: str | None) -> None:
    import ipaddress

    assert normalise_ip(value) == expected
    if expected and "%" not in str(value):
        assert normalise_ip(ipaddress.ip_interface(value)) == expected


@pytest.mark.parametrize(
    "details",
    [
        {"x": float("nan")},
        {"x": float("inf")},
        {"x": {1, 2}},
        {"x": "a\x00b"},
        {"x": b"raw"},
        {"x": 1e22},  # JSONB returns it as an integer: the hash would no longer match
        {"x": [{"y": 0.5}]},
        {"x": "\ud800"},  # a lone surrogate cannot be stored
    ],
)
def test_details_must_be_plain_json(details: dict[str, Any]) -> None:
    with pytest.raises(InvalidAuditEvent):
        audit._details(details)


def test_details_come_back_as_jsonb_would_return_them() -> None:
    assert audit._details({"t": (1, 2), "n": None}) == {"t": [1, 2], "n": None}


def test_append_needs_an_open_transaction() -> None:
    class NoTransaction:
        def in_transaction(self) -> bool:
            return False

    event = Actor("system", "x").event("a", "r")
    with pytest.raises(RuntimeError, match="open transaction"):
        asyncio.run(audit.append(NoTransaction(), T, event))  # type: ignore[arg-type]


# ---------------------------------------------------------------- audited auth events


def test_login_is_audited_with_ip_and_request_id() -> None:
    a = auth_app()
    user = a.directory.invite(US, roles=["supervisor"])
    c = with_probe(a)
    r = login(c, a)
    assert r.status_code == 200
    [(tenant, event)] = a.audit.events
    assert tenant == US
    assert (event.action, event.actor_type, event.actor_id) == ("auth.login", "user", str(user))
    assert event.details == {"first_login": True, "roles": ["supervisor"]}
    assert event.ip == "testclient" and event.trace_id == r.headers["x-request-id"]


def test_login_is_refused_when_it_cannot_be_audited() -> None:
    a = auth_app()
    a.directory.invite(US)
    a.audit.fail = True
    c = with_probe(a)
    r = login(c, a)
    assert r.status_code == 503
    assert "acsrp_refresh" not in r.headers.get("set-cookie", "")
    assert asyncio.run(a.redis.keys("refresh:*")) == []  # no session was started


def test_logout_is_audited() -> None:
    a = auth_app()
    user = a.directory.invite(US)
    c = with_probe(a)
    r = login(c, a)
    family = a.app.state.access_tokens.verify(r.json()["access_token"]).family_id
    out = c.post("/api/v1/auth/logout", headers=bearer(r.json()["access_token"]))
    assert out.status_code == 204
    assert a.audit.actions() == ["auth.login", "auth.logout"]
    logout = a.audit.events[1][1]
    assert (logout.actor_id, logout.resource, logout.resource_id) == (str(user), "session", family)


def test_refresh_reuse_is_audited() -> None:
    a = auth_app()
    user = a.directory.invite(US)
    c = with_probe(a)
    cookie = login(c, a).cookies["acsrp_refresh"]
    assert post_with_cookie(c, "/api/v1/auth/refresh", cookie, headers=REFRESH).status_code == 200
    replay = post_with_cookie(c, "/api/v1/auth/refresh", cookie, headers=REFRESH)
    assert replay.status_code == 401
    assert a.audit.actions() == ["auth.login", "auth.refresh_reuse_detected"]
    tenant, reuse = a.audit.events[1]
    assert tenant == US and reuse.actor_id == str(user) and reuse.resource == "session"
    assert reuse.trace_id == replay.headers["x-request-id"]


def test_logout_still_works_when_the_audit_store_is_down() -> None:
    a = auth_app()
    a.directory.invite(US)
    c = with_probe(a)
    token = login(c, a).json()["access_token"]
    a.audit.fail = True
    assert c.post("/api/v1/auth/logout", headers=bearer(token)).status_code == 204
    assert c.get("/probe", headers=bearer(token)).status_code == 401  # still logged out


# ---------------------------------------------------------------- verify_chain


class Rows:
    """Stands in for a session: stream_scalars yields the given rows."""

    def __init__(self, rows: list[AuditLog]) -> None:
        self.rows = rows

    async def stream_scalars(self, _query: Any) -> Any:
        async def gen() -> Any:
            for r in self.rows:
                yield r

        return gen()


def chain(n: int, start: int = 1, prev: str | None = None) -> list[AuditLog]:
    rows = []
    for seq in range(start, start + n):
        f = fields(chain_seq=seq, details={"i": seq})
        h = chain_hash(prev, canonical(**f))
        rows.append(AuditLog(**f, prev_hash=prev, hash=h))
        prev = h
    return rows


def check(rows: list[AuditLog], **kw: Any) -> Any:
    return asyncio.run(audit.verify_chain(Rows(rows), T, **kw))  # type: ignore[arg-type]


def test_verify_accepts_an_intact_chain_and_reports_its_head() -> None:
    rows = chain(4)
    r = check(rows)
    assert (r.ok, r.checked, r.first_seq) == (True, 4, 1)
    assert (r.head_seq, r.head_hash) == (4, rows[-1].hash)
    assert check([]).ok and check([]).head_seq is None


@pytest.mark.parametrize(
    ("damage", "at", "reason"),
    [
        (lambda rows: rows.pop(1), 3, "gap after 1"),
        (lambda rows: setattr(rows[2], "details", {"i": 99}), 3, "hash does not match"),
        (lambda rows: setattr(rows[2], "prev_hash", "0" * 64), 3, "prev_hash does not match"),
        (lambda rows: setattr(rows[0], "prev_hash", "0" * 64), 1, "first row has a prev_hash"),
        (lambda rows: setattr(rows[1], "actor_id", "someone-else"), 2, "hash does not match"),
    ],
)
def test_verify_finds_the_first_broken_link(damage: Any, at: int, reason: str) -> None:
    rows = chain(4)
    damage(rows)
    r = check(rows)
    assert (r.ok, r.broken_at, r.reason) == (False, at, reason)


def test_removing_the_tail_is_only_seen_with_a_pinned_head() -> None:
    rows = chain(5)
    pinned = (5, rows[-1].hash)
    assert check(rows, expected_head=pinned).ok
    truncated = rows[:3]
    assert check(truncated).ok  # the rows alone cannot show it
    r = check(truncated, expected_head=pinned)
    assert (r.ok, r.reason) == (False, "rows after it were removed")
    # A rewritten last row with a valid hash still differs from the pinned head.
    forged = chain(5)
    f = fields(chain_seq=5, details={"i": 5, "edited": True})
    forged[4].details = f["details"]
    forged[4].hash = chain_hash(forged[3].hash, canonical(**f))
    assert check(forged).ok
    r = check(forged, expected_head=pinned)
    assert (r.ok, r.reason) == (False, "differs from the expected head")


def test_retention_starts_later_and_is_reported() -> None:
    rows = chain(6)[3:]
    r = check(rows)
    assert (r.ok, r.first_seq) == (True, 4)
    assert not check(rows, expected_head=(2, chain(6)[1].hash)).ok  # head was removed


def test_a_failed_login_writes_no_audit_row() -> None:
    a = auth_app()
    a.directory.invite(US, status="disabled")
    c = with_probe(a)
    assert login(c, a).status_code == 403
    assert a.audit.events == []


def test_refresh_reuse_is_audited_once_per_session() -> None:
    a = auth_app()
    a.directory.invite(US)
    c = with_probe(a)
    cookie = login(c, a).cookies["acsrp_refresh"]
    assert post_with_cookie(c, "/api/v1/auth/refresh", cookie, headers=REFRESH).status_code == 200
    for _ in range(3):
        post_with_cookie(c, "/api/v1/auth/refresh", cookie, headers=REFRESH)
    assert a.audit.actions().count("auth.refresh_reuse_detected") == 1


def test_a_failed_login_audit_rolls_back_the_binding() -> None:
    a = auth_app()
    user = a.directory.invite(US)
    a.audit.fail = True
    c = with_probe(a)
    assert login(c, a).status_code == 503
    assert a.directory.users[user]["subject"] is None  # not bound
