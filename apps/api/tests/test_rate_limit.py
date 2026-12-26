"""Sliding-window rate limits and their headers (LLD §17.2, FR-ADM-03)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Annotated, Any

import fakeredis
import pytest
import redis.asyncio as aioredis
from auth_fakes import US, auth_app
from fastapi import Depends
from fastapi.testclient import TestClient

from app.api.deps import Caller, require
from app.core.config import Settings
from app.core.rate_limit import Decision, Limit, RateLimiter
from app.core.security.api_keys import ApiKeyAuthenticator, ApiKeyRecord, new_key
from app.main import API_PREFIX

# ---------------------------------------------------------------- the limiter


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_allows_up_to_the_limit_then_refuses_with_exact_retry_after() -> None:
    limiter = RateLimiter(fakeredis.FakeAsyncRedis())
    limit = Limit("t", 3, window_s=60)
    t0 = 1_000_000
    got = [run(limiter.hit(limit, "a", t0 + i * 1000)) for i in range(3)]
    assert [d.remaining for d in got] == [2, 1, 0] and all(d.allowed for d in got)
    over = run(limiter.hit(limit, "a", t0 + 10_000))
    assert over == Decision(False, 3, 0, 50)  # the first request leaves the window at t0 + 60s
    assert run(limiter.hit(limit, "b", t0 + 10_000)).allowed  # subjects are separate


def test_the_window_slides() -> None:
    limiter = RateLimiter(fakeredis.FakeAsyncRedis())
    limit = Limit("t", 2, window_s=10)
    run(limiter.hit(limit, "a", 0))
    run(limiter.hit(limit, "a", 5_000))
    assert not run(limiter.hit(limit, "a", 9_000)).allowed
    later = run(limiter.hit(limit, "a", 10_001))  # the first has left the window
    assert later.allowed and later.remaining == 0
    assert not run(limiter.hit(limit, "a", 10_002)).allowed


def test_refused_requests_are_not_recorded() -> None:
    limiter = RateLimiter(fakeredis.FakeAsyncRedis())
    limit = Limit("t", 1, window_s=10)
    run(limiter.hit(limit, "a", 0))
    for t in range(1_000, 9_000, 1_000):
        assert not run(limiter.hit(limit, "a", t)).allowed  # hammering does not extend it
    assert run(limiter.hit(limit, "a", 10_001)).allowed


def test_peek_does_not_record() -> None:
    limiter = RateLimiter(fakeredis.FakeAsyncRedis())
    limit = Limit("t", 1)
    for _ in range(3):
        assert run(limiter.peek(limit, "a")).allowed
    assert run(limiter.hit(limit, "a")).allowed
    assert not run(limiter.peek(limit, "a")).allowed


def test_keys_follow_the_lld_format_and_expire() -> None:
    redis = fakeredis.FakeAsyncRedis()
    limiter = RateLimiter(redis)
    run(limiter.hit(Limit("user", 5, window_s=60), "u1"))
    assert run(redis.keys("*")) == [b"rl:user:u1:60s"]
    assert 0 < run(redis.pttl("rl:user:u1:60s")) <= 60_000


def test_fails_open_when_redis_is_down() -> None:
    async def go() -> Any:
        client = aioredis.from_url("redis://127.0.0.1:1/0")  # nothing listens on port 1
        try:
            return await RateLimiter(client).hit(Limit("t", 1), "a")
        finally:
            await client.aclose()

    assert run(go()) is None


# ---------------------------------------------------------------- over HTTP


def limited_app(**limits: int) -> Any:
    a = auth_app(settings=Settings(app_env="test", cell_region="us", **limits))

    @a.app.get(f"{API_PREFIX}/_probe/read")
    async def read(c: Annotated[Caller, Depends(require("tickets:read"))]) -> dict[str, str]:
        return {"kind": c.kind}

    return a


def staff_token(a: Any, user: uuid.UUID | None = None) -> str:
    user = user or uuid.uuid4()
    fid, _ = run(a.app.state.sessions.start(user, US))
    token, _ = a.app.state.access_tokens.issue(
        user_id=user, tenant_id=US, roles=["agent"], perms_ver=0, family_id=fid
    )
    return str(token)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_staff_limit_with_headers() -> None:
    a = limited_app(rate_limit_staff_per_min=2)
    c = TestClient(a.app)
    token = staff_token(a)
    first = c.get(f"{API_PREFIX}/_probe/read", headers=bearer(token))
    assert first.headers["x-ratelimit-limit"] == "2"
    assert first.headers["x-ratelimit-remaining"] == "1"
    assert c.get(f"{API_PREFIX}/_probe/read", headers=bearer(token)).status_code == 200
    over = c.get(f"{API_PREFIX}/_probe/read", headers=bearer(token))
    assert over.status_code == 429
    assert over.headers["x-ratelimit-remaining"] == "0"
    assert 1 <= int(over.headers["retry-after"]) <= 60
    assert over.json()["status"] == 429
    # Another user has their own budget.
    assert c.get(f"{API_PREFIX}/_probe/read", headers=bearer(staff_token(a))).status_code == 200


def test_api_key_uses_its_own_limit() -> None:
    a = limited_app()
    key = new_key()
    record = ApiKeyRecord(uuid.uuid4(), US, key.key_hash, ("tickets:read",), 2, None, None)

    async def lookup(prefix: str) -> ApiKeyRecord | None:
        return record if prefix == key.prefix else None

    a.app.state.api_keys = ApiKeyAuthenticator(lookup)
    c = TestClient(a.app)
    codes = [
        c.get(f"{API_PREFIX}/_probe/read", headers=bearer(key.token)).status_code for _ in range(3)
    ]
    assert codes == [200, 200, 429]


def test_auth_endpoints_are_limited_per_ip_and_endpoint() -> None:
    a = limited_app(rate_limit_auth_ip_per_min=3)
    c = TestClient(a.app)
    codes = [c.post(f"{API_PREFIX}/auth/nonce").status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    # Another endpoint has its own budget: refresh without a cookie is 401, not 429.
    assert (
        c.post(f"{API_PREFIX}/auth/refresh", headers={"X-Requested-With": "x"}).status_code == 401
    )
    # Another IP has its own budget.
    other = TestClient(a.app, client=("203.0.113.9", 5000))
    assert other.post(f"{API_PREFIX}/auth/nonce").status_code == 200


def key_app(fail_limit: int, *records: tuple[Any, ApiKeyRecord], ttl: float = 300.0) -> Any:
    a = limited_app(rate_limit_auth_fail_ip_per_min=fail_limit)
    rows = {key.prefix: rec for key, rec in records}

    async def lookup(prefix: str) -> ApiKeyRecord | None:
        return rows.get(prefix)

    a.app.state.api_keys = ApiKeyAuthenticator(lookup, cache_ttl_s=ttl)
    return a


def a_key(**changes: Any) -> tuple[Any, ApiKeyRecord]:
    from dataclasses import replace

    key = new_key()
    rec = ApiKeyRecord(uuid.uuid4(), US, key.key_hash, ("tickets:read",), 600, None, None)
    return key, replace(rec, **changes)


URL = f"{API_PREFIX}/_probe/read"
OTHER_IP = ("203.0.113.9", 5000)


def test_bad_keys_lock_out_the_ip_before_the_lookup_but_not_staff() -> None:
    a = key_app(3)
    c = TestClient(a.app)
    for bad in ("acsrp_garbage", new_key().token, new_key().token):
        assert c.get(URL, headers=bearer(bad)).status_code == 401
    locked = c.get(URL, headers=bearer(new_key().token))
    assert locked.status_code == 429
    assert locked.json()["detail"] == "Too many failed authentications"
    # Staff tokens are not behind this guard, and other IPs are unaffected.
    assert c.get(URL, headers=bearer(staff_token(a))).status_code == 200
    other = TestClient(a.app, client=OTHER_IP)
    assert other.get(URL, headers=bearer(new_key().token)).status_code == 401


def test_bad_or_expired_staff_tokens_are_never_counted() -> None:
    known = a_key()
    a = key_app(1, known)
    c = TestClient(a.app)
    expired, _ = a.app.state.access_tokens.issue(
        user_id=uuid.uuid4(), tenant_id=US, roles=["agent"], perms_ver=0, family_id="f" * 32, now=0
    )
    for bad in ("not-a-jwt", expired, "a.b.c"):
        assert c.get(URL, headers=bearer(bad)).status_code == 401
    # A failure limit of 1 is untouched: the key still gets through from this IP.
    assert c.get(URL, headers=bearer(known[0].token)).status_code == 200


def test_revoked_and_expired_keys_are_not_counted() -> None:
    from datetime import UTC, datetime

    revoked = a_key(revoked_at=datetime(2026, 1, 1, tzinfo=UTC))
    expired = a_key(expires_at=datetime(2026, 1, 1, tzinfo=UTC))
    good = a_key()
    a = key_app(1, revoked, expired, good)
    c = TestClient(a.app)
    for _ in range(3):
        assert c.get(URL, headers=bearer(revoked[0].token)).status_code == 401
        assert c.get(URL, headers=bearer(expired[0].token)).status_code == 401
    assert c.get(URL, headers=bearer(good[0].token)).status_code == 200


def test_wrong_secrets_are_limited_per_key_and_ip() -> None:
    key, rec = a_key()
    a = key_app(3, (key, rec), ttl=0)  # no cache: every request runs argon2
    c = TestClient(a.app)
    wrong = f"acsrp_{key.prefix}_" + "A" * 43
    assert [c.get(URL, headers=bearer(wrong)).status_code for _ in range(3)] == [401] * 3
    # This IP is now refused for this key, even with the right secret; nothing else is.
    assert c.get(URL, headers=bearer(key.token)).status_code == 429
    assert TestClient(a.app, client=OTHER_IP).get(URL, headers=bearer(key.token)).status_code == 200
    assert c.get(URL, headers=bearer(staff_token(a))).status_code == 200


def test_correct_secrets_are_not_counted_even_uncached() -> None:
    key, rec = a_key()
    a = key_app(2, (key, rec), ttl=0)
    c = TestClient(a.app)
    assert [c.get(URL, headers=bearer(key.token)).status_code for _ in range(5)] == [200] * 5


def test_a_burst_of_wrong_secrets_cannot_outrun_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    import time as _time

    import httpx

    from app.core.security import api_keys as api_keys_module

    key, rec = a_key()
    a = key_app(3, (key, rec), ttl=0)
    calls: list[int] = []

    def slow_verify(h: str, s: str) -> bool:
        calls.append(1)
        _time.sleep(0.05)
        return False

    monkeypatch.setattr(api_keys_module, "_verify", slow_verify)
    wrong = f"acsrp_{key.prefix}_" + "A" * 43

    async def go() -> list[int]:
        transport = httpx.ASGITransport(app=a.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            rs = await asyncio.gather(*(client.get(URL, headers=bearer(wrong)) for _ in range(12)))
        return [r.status_code for r in rs]

    codes = run(go())
    assert len(calls) <= 3  # recorded before argon2, so the burst stops at the limit
    assert codes.count(429) >= 9


def test_logout_is_not_blocked_by_the_staff_limit() -> None:
    a = limited_app(rate_limit_staff_per_min=1)
    c = TestClient(a.app)
    token = staff_token(a)
    assert c.get(URL, headers=bearer(token)).status_code == 200
    assert c.get(URL, headers=bearer(token)).status_code == 429
    assert c.post(f"{API_PREFIX}/auth/logout", headers=bearer(token)).status_code == 204


def test_a_client_supplied_forwarded_for_does_not_change_the_ip() -> None:
    # The app trusts only the server's view of the peer (uvicorn applies FORWARDED_ALLOW_IPS).
    a = limited_app(rate_limit_auth_ip_per_min=1)
    c = TestClient(a.app)
    assert c.post(f"{API_PREFIX}/auth/nonce").status_code == 200
    spoofed = c.post(f"{API_PREFIX}/auth/nonce", headers={"X-Forwarded-For": "198.51.100.7"})
    assert spoofed.status_code == 429


def test_successful_requests_do_not_count_as_failures() -> None:
    a = limited_app(rate_limit_auth_fail_ip_per_min=1)
    c = TestClient(a.app)
    token = staff_token(a)
    for _ in range(3):
        assert c.get(f"{API_PREFIX}/_probe/read", headers=bearer(token)).status_code == 200


def test_requests_pass_when_the_limiter_is_down() -> None:
    a = limited_app(rate_limit_staff_per_min=1)

    class Down(RateLimiter):
        async def _run(self, *args: Any, **kwargs: Any) -> Decision | None:
            return None

    a.app.state.rate_limiter = Down(a.redis)
    c = TestClient(a.app)
    token = staff_token(a)
    for _ in range(3):
        r = c.get(f"{API_PREFIX}/_probe/read", headers=bearer(token))
        assert r.status_code == 200 and "x-ratelimit-limit" not in r.headers


@pytest.mark.parametrize("path", ["/healthz"])
def test_unlimited_routes_carry_no_headers(path: str) -> None:
    c = TestClient(limited_app().app)
    assert "x-ratelimit-limit" not in c.get(path).headers


def test_headers_reach_routes_that_return_a_response_directly() -> None:
    a = limited_app(rate_limit_auth_ip_per_min=5, rate_limit_staff_per_min=50)
    c = TestClient(a.app)
    r = c.post(f"{API_PREFIX}/auth/logout", headers=bearer(staff_token(a)))
    assert r.status_code == 204
    # The most restrictive of the request's limits is reported: the auth endpoint's 5/min.
    assert (r.headers["x-ratelimit-limit"], r.headers["x-ratelimit-remaining"]) == ("5", "4")
