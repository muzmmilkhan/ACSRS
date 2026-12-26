"""API keys: format, verification, caching and the API key path of require() (LLD §17.1)."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import pytest
from auth_fakes import US, auth_app
from fastapi import Depends
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.deps import Caller, require
from app.core.security import api_keys, rbac
from app.core.security.api_keys import (
    ApiKeyAuthenticator,
    ApiKeyRecord,
    InvalidApiKey,
    new_key,
    parse,
)
from app.main import API_PREFIX
from app.schemas.api_keys import ApiKeyIn

NOW = datetime(2026, 12, 26, tzinfo=UTC)


def record_for(key_hash: str, **changes: Any) -> ApiKeyRecord:
    base = ApiKeyRecord(
        key_id=uuid.uuid4(),
        tenant_id=US,
        key_hash=key_hash,
        scopes=("tickets:read", "tickets:create"),
        rate_limit_per_min=120,
        expires_at=None,
        revoked_at=None,
    )
    return replace(base, **changes)


class Directory:
    def __init__(self) -> None:
        self.rows: dict[str, ApiKeyRecord] = {}
        self.lookups = 0

    def add(self, **changes: Any) -> tuple[str, ApiKeyRecord]:
        key = new_key()
        self.rows[key.prefix] = record_for(key.key_hash, **changes)
        return key.token, self.rows[key.prefix]

    async def __call__(self, prefix: str) -> ApiKeyRecord | None:
        self.lookups += 1
        return self.rows.get(prefix)


# ---------------------------------------------------------------- format


def test_new_key_format_and_hash() -> None:
    key = new_key()
    assert key.token.startswith(f"acsrp_{key.prefix}_")
    assert parse(key.token) == (key.prefix, key.token.split("_", 2)[2])
    assert key.key_hash.startswith("$argon2id$")
    assert key.token.split("_", 2)[2] not in key.key_hash
    assert new_key().token != key.token


@pytest.mark.parametrize(
    "token",
    [
        "",
        "acsrp_",
        "acsrp_abcdefgh",
        "acsrp_abcdefgh_short",
        "acsrp_ABCDEFGH_" + "a" * 43,  # prefix is lower-case base32
        "acsrp_abcdefg1_" + "a" * 43,  # 1 is not in base32
        "acsrp_abcdefgh_" + "a" * 44,
        "xacsrp_abcdefgh_" + "a" * 43,
        "acsrp_abcdefgh_" + "a" * 42 + "=",
    ],
)
def test_parse_rejects_malformed_tokens(token: str) -> None:
    assert parse(token) is None


# ---------------------------------------------------------------- authenticator


def authenticate(auth: ApiKeyAuthenticator, token: str, now: datetime = NOW) -> ApiKeyRecord:
    return asyncio.run(auth.authenticate(token, now))


def test_authenticates_a_valid_key() -> None:
    d = Directory()
    token, record = d.add()
    assert authenticate(ApiKeyAuthenticator(d), token) == record


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"revoked_at": NOW - timedelta(seconds=1)}, "revoked"),
        ({"expires_at": NOW}, "expired"),
        ({"expires_at": NOW - timedelta(days=1)}, "expired"),
    ],
)
def test_rejects_revoked_and_expired_keys(changes: dict[str, Any], reason: str) -> None:
    d = Directory()
    token, _ = d.add(**changes)
    with pytest.raises(InvalidApiKey, match=reason):
        authenticate(ApiKeyAuthenticator(d), token)


def test_rejects_unknown_malformed_and_wrong_keys() -> None:
    d = Directory()
    token, _ = d.add()
    auth = ApiKeyAuthenticator(d)
    with pytest.raises(InvalidApiKey, match="malformed"):
        authenticate(auth, "acsrp_nope")
    with pytest.raises(InvalidApiKey, match="unknown"):
        authenticate(auth, new_key().token)
    prefix = token.split("_")[1]
    with pytest.raises(InvalidApiKey, match="wrong secret"):
        authenticate(auth, f"acsrp_{prefix}_" + "A" * 43)


def test_a_verified_key_is_cached_but_revocation_is_still_seen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = Directory()
    token, record = d.add()
    calls: list[str] = []
    real = api_keys._verify
    monkeypatch.setattr(api_keys, "_verify", lambda h, s: calls.append(s) or real(h, s))
    auth = ApiKeyAuthenticator(d)
    for _ in range(3):
        authenticate(auth, token)
    assert len(calls) == 1 and d.lookups == 3  # argon2 once; the DB row every time

    prefix = token.split("_")[1]
    d.rows[prefix] = replace(record, revoked_at=NOW)
    with pytest.raises(InvalidApiKey, match="revoked"):
        authenticate(auth, token)


def test_cache_does_not_accept_a_different_secret_or_a_rehashed_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = Directory()
    token, record = d.add()
    auth = ApiKeyAuthenticator(d)
    authenticate(auth, token)
    prefix = token.split("_")[1]
    with pytest.raises(InvalidApiKey, match="wrong secret"):
        authenticate(auth, f"acsrp_{prefix}_" + "B" * 43)
    # The stored hash changed (key re-issued under the same prefix): the cache entry is unused.
    other = new_key()
    d.rows[prefix] = replace(record, key_hash=other.key_hash)
    with pytest.raises(InvalidApiKey, match="wrong secret"):
        authenticate(auth, token)


def test_cache_entries_expire_and_the_cache_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    d = Directory()
    tokens = [d.add()[0] for _ in range(3)]
    calls: list[str] = []
    real = api_keys._verify
    monkeypatch.setattr(api_keys, "_verify", lambda h, s: calls.append(s) or real(h, s))
    auth = ApiKeyAuthenticator(d, cache_size=2, cache_ttl_s=0)
    authenticate(auth, tokens[0])
    authenticate(auth, tokens[0])  # ttl 0: verified again
    assert len(calls) == 2
    auth = ApiKeyAuthenticator(d, cache_size=2)
    for t in tokens:
        authenticate(auth, t)
    assert len(auth._verified) == 2


# ---------------------------------------------------------------- creation rules


def test_scopes_are_limited_to_the_service_role() -> None:
    ok = ApiKeyIn(name=" CRM sync ", scopes=["tickets:create", "tickets:read", "tickets:read"])
    assert ok.name == "CRM sync" and ok.scopes == ["tickets:create", "tickets:read"]
    for scope in ("admin:api_keys", "approvals:decide:high", "privacy:erase", "nope"):
        with pytest.raises(ValidationError, match="not allowed"):
            ApiKeyIn(name="x", scopes=[scope])
    for bad in (
        {"name": "x", "scopes": []},
        {"name": "  ", "scopes": ["tickets:read"]},
        {"name": "x", "scopes": ["tickets:read"], "rate_limit_per_min": 0},
        {"name": "x", "scopes": ["tickets:read"], "expires_at": "2020-01-01T00:00:00Z"},
        {"name": "x", "scopes": ["tickets:read"], "expires_at": "2030-01-01T00:00:00"},  # naive
    ):
        with pytest.raises(ValidationError):
            ApiKeyIn(**bad)


# ---------------------------------------------------------------- require() with a key


def key_client() -> tuple[TestClient, Directory, Any]:
    a = auth_app()
    d = Directory()
    a.app.state.api_keys = ApiKeyAuthenticator(d)

    @a.app.get(f"{API_PREFIX}/_probe/read")
    async def read(c: Annotated[Caller, Depends(require("tickets:read"))]) -> dict[str, Any]:
        return {
            "kind": c.kind,
            "perms": sorted(c.permissions),
            "roles": list(c.roles),
            "user": c.user_id and str(c.user_id),
            "limit": c.rate_limit_per_min,
        }

    @a.app.get(f"{API_PREFIX}/_probe/reply", dependencies=[Depends(require("tickets:reply"))])
    async def reply() -> dict[str, str]:
        return {"ok": "yes"}

    return TestClient(a.app), d, a


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_a_key_passes_require_for_its_scopes_only() -> None:
    c, d, _ = key_client()
    token, _ = d.add()
    r = c.get(f"{API_PREFIX}/_probe/read", headers=bearer(token))
    assert r.status_code == 200
    assert r.json() == {
        "kind": "api_key",
        "perms": ["tickets:create", "tickets:read"],
        "roles": ["service"],
        "user": None,
        "limit": 120,
    }
    assert c.get(f"{API_PREFIX}/_probe/reply", headers=bearer(token)).status_code == 403


def test_a_scope_the_service_role_lost_is_not_granted() -> None:
    c, d, _ = key_client()
    token, _ = d.add(scopes=("tickets:read", "admin:api_keys"))  # e.g. edited in the DB
    r = c.get(f"{API_PREFIX}/_probe/read", headers=bearer(token))
    assert r.json()["perms"] == ["tickets:read"]


def test_bad_keys_get_401_and_keys_cannot_use_staff_routes() -> None:
    c, d, _ = key_client()
    token, _ = d.add()
    revoked, _ = d.add(revoked_at=NOW)
    for t in (revoked, new_key().token, "acsrp_garbage"):
        r = c.get(f"{API_PREFIX}/_probe/read", headers=bearer(t))
        assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert c.get(f"{API_PREFIX}/me", headers=bearer(token)).status_code == 401


def test_key_auth_fails_closed() -> None:
    c, d, a = key_client()
    token, _ = d.add()
    a.app.state.api_keys = None
    assert c.get(f"{API_PREFIX}/_probe/read", headers=bearer(token)).status_code == 503

    async def broken(prefix: str) -> ApiKeyRecord | None:
        raise ConnectionError("db down")

    a.app.state.api_keys = ApiKeyAuthenticator(broken)
    assert c.get(f"{API_PREFIX}/_probe/read", headers=bearer(token)).status_code == 503


def test_staff_tokens_still_work_alongside_keys() -> None:
    c, _, a = key_client()
    user = uuid.uuid4()
    fid, _ = asyncio.run(a.app.state.sessions.start(user, US))
    token, _ = a.app.state.access_tokens.issue(
        user_id=user, tenant_id=US, roles=[rbac.AGENT], perms_ver=0, family_id=fid
    )
    r = c.get(f"{API_PREFIX}/_probe/read", headers=bearer(token))
    assert r.status_code == 200
    assert r.json()["kind"] == "user" and r.json()["user"] == str(user)
    assert r.json()["limit"] is None


def test_unknown_prefixes_are_remembered_briefly() -> None:
    d = Directory()
    auth = ApiKeyAuthenticator(d, unknown_ttl_s=60)
    stray = new_key().token
    for _ in range(3):
        with pytest.raises(InvalidApiKey, match="unknown"):
            authenticate(auth, stray)
    assert d.lookups == 1
    auth = ApiKeyAuthenticator(d, unknown_ttl_s=0)
    for _ in range(2):
        with pytest.raises(InvalidApiKey):
            authenticate(auth, stray)
    assert d.lookups == 3  # ttl 0: looked up again


def test_a_flood_of_verifications_is_refused_not_queued(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from app.core.security.api_keys import VerifierBusy

    d = Directory()
    token, _ = d.add()
    release = threading.Event()
    monkeypatch.setattr(api_keys, "_verify", lambda h, s: release.wait(5) or True)
    auth = ApiKeyAuthenticator(d, max_concurrent_verifications=1, verify_wait_s=0.05)

    async def go() -> list[Any]:
        first = asyncio.create_task(auth.authenticate(token, NOW))
        await asyncio.sleep(0.01)  # the first takes the only slot
        second = await asyncio.gather(auth.authenticate(token, NOW), return_exceptions=True)
        release.set()
        return [await first, *second]

    first, second = asyncio.run(go())
    assert isinstance(first, ApiKeyRecord)
    assert isinstance(second, VerifierBusy)


def test_busy_verifier_answers_503_with_retry_after() -> None:
    c, d, a = key_client()
    token, _ = d.add()

    class Busy(ApiKeyAuthenticator):
        async def authenticate(self, token: str, now: datetime | None = None) -> ApiKeyRecord:
            from app.core.security.api_keys import VerifierBusy

            raise VerifierBusy

    a.app.state.api_keys = Busy(d)
    r = c.get(f"{API_PREFIX}/_probe/read", headers=bearer(token))
    assert r.status_code == 503 and r.headers["retry-after"] == "1"


def test_an_expired_key_gets_401_over_http() -> None:
    c, d, _ = key_client()
    token, _ = d.add(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    assert c.get(f"{API_PREFIX}/_probe/read", headers=bearer(token)).status_code == 401


def test_only_a_prefix_collision_is_retried() -> None:
    from sqlalchemy.exc import IntegrityError

    from app.services.api_keys import _is_prefix_collision

    class Unique(Exception):
        constraint_name = "api_keys_key_prefix_key"

    class Other(Exception):
        constraint_name = "api_keys_tenant_id_fkey"

    wrapped = Exception("dbapi")
    wrapped.__cause__ = Unique()
    assert _is_prefix_collision(IntegrityError("x", {}, wrapped))
    assert _is_prefix_collision(IntegrityError("x", {}, Unique()))
    assert not _is_prefix_collision(IntegrityError("x", {}, Other()))
