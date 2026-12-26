"""Auth: access tokens, keys, OIDC verification, refresh rotation, the endpoints (LLD §16.1)."""

from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from typing import Any

import fakeredis
import jwt
import pytest
from auth_fakes import EU, NONCE, US, AuthApp, FakeIdp, auth_app
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.deps import CurrentPrincipal, TenantId
from app.core.config import Settings
from app.core.errors import Forbidden
from app.core.security.keys import KeyConfigError, generate_test_keyset, load_keyset
from app.core.security.oidc import IdpUnavailable, InvalidIdToken
from app.core.security.sessions import RefreshRejected, SessionStore
from app.core.security.tokens import AccessTokens, InvalidToken
from app.services.auth import Candidate, TenantChoiceRequired, choose_candidate

USER, TENANT = uuid.uuid4(), uuid.uuid4()
FID = "f" * 32


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# ---------------------------------------------------------------- access tokens


def tokens(keys: Any = None, **kwargs: Any) -> AccessTokens:
    opts = {"issuer": "acsrp", "audience": "acsrp-api", "ttl_s": 900} | kwargs
    return AccessTokens(keys or generate_test_keyset(), **opts)


def test_access_token_round_trip() -> None:
    t = tokens()
    token, issued = t.issue(
        user_id=USER, tenant_id=TENANT, roles=["supervisor", "agent"], perms_ver=3, family_id=FID
    )
    claims = t.verify(token)
    assert claims == issued
    assert claims.roles == ("agent", "supervisor")
    assert jwt.get_unverified_header(token) == {"alg": "RS256", "kid": "test", "typ": "JWT"}


def test_access_token_lifetime_is_15_minutes() -> None:
    _, claims = tokens().issue(
        user_id=USER, tenant_id=TENANT, roles=[], perms_ver=0, family_id=FID, now=1000
    )
    assert claims.exp == 1900


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda p: p | {"exp": int(time.time()) - 120}, id="expired"),
        pytest.param(lambda p: p | {"aud": "someone-else"}, id="audience"),
        pytest.param(lambda p: p | {"iss": "evil"}, id="issuer"),
        pytest.param(lambda p: {k: v for k, v in p.items() if k != "tid"}, id="no-tenant"),
        pytest.param(lambda p: p | {"roles": "admin"}, id="roles-not-a-list"),
        pytest.param(lambda p: p | {"sub": "not-a-uuid"}, id="bad-sub"),
    ],
)
def test_access_token_rejects_bad_claims(mutate: Any) -> None:
    keys = generate_test_keyset()
    t = tokens(keys)
    token, _ = t.issue(user_id=USER, tenant_id=TENANT, roles=[], perms_ver=0, family_id=FID)
    payload = mutate(jwt.decode(token, options={"verify_signature": False}))
    forged = jwt.encode(payload, keys.signing_key, algorithm="RS256", headers={"kid": "test"})
    with pytest.raises(InvalidToken):
        t.verify(forged)


def test_access_token_rejects_other_keys_and_algorithms() -> None:
    t = tokens()
    token, _ = t.issue(user_id=USER, tenant_id=TENANT, roles=[], perms_ver=0, family_id=FID)
    payload = jwt.decode(token, options={"verify_signature": False})
    other = generate_test_keyset()
    public_pem = t.keys.verify_keys["test"].public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    forgeries = [
        jwt.encode(payload, other.signing_key, algorithm="RS256", headers={"kid": "test"}),
        jwt.encode(payload, other.signing_key, algorithm="RS256", headers={"kid": "unknown"}),
        jwt.encode(payload, None, algorithm="none", headers={"kid": "test"}),
        _hs256_with(public_pem, payload),  # algorithm confusion: HMAC keyed with the public key
        token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB"),  # tampered signature
    ]
    for forged in forgeries:
        with pytest.raises(InvalidToken):
            t.verify(forged)


def _hs256_with(secret: bytes, payload: dict[str, Any]) -> str:
    import base64
    import hashlib
    import hmac
    import json

    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    head = b64(json.dumps({"alg": "HS256", "kid": "test", "typ": "JWT"}).encode())
    body = b64(json.dumps(payload).encode())
    sig = hmac.new(secret, f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{b64(sig)}"


def test_previous_key_still_verifies_after_rotation() -> None:
    old = generate_test_keyset("old")
    old_token, _ = tokens(old).issue(
        user_id=USER, tenant_id=TENANT, roles=[], perms_ver=0, family_id=FID
    )
    new = generate_test_keyset("new")
    rotated = type(new)("new", new.signing_key, {**new.verify_keys, **old.verify_keys})
    assert tokens(rotated).verify(old_token).user_id == USER


# ---------------------------------------------------------------- key loading and JWKS


def pem(key: rsa.RSAPrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def test_load_keyset_from_settings_and_publish_jwks() -> None:
    current = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    previous = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    settings = Settings(
        app_env="test",
        jwt_signing_key=SecretStr(pem(current)),
        jwt_signing_key_id="k2",
        jwt_previous_public_key=previous.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode(),
        jwt_previous_key_id="k1",
    )
    keys = load_keyset(settings)
    jwks = keys.jwks()["keys"]
    assert {k["kid"] for k in jwks} == {"k1", "k2"}
    assert all(k["alg"] == "RS256" and k["use"] == "sig" and "d" not in k for k in jwks)


def test_load_keyset_refuses_missing_or_weak_keys() -> None:
    with pytest.raises(KeyConfigError):
        load_keyset(Settings(app_env="test"))
    weak = rsa.generate_private_key(public_exponent=65537, key_size=1024)  # noqa: S505
    with pytest.raises(KeyConfigError):
        load_keyset(
            Settings(app_env="test", jwt_signing_key=SecretStr(pem(weak)), jwt_signing_key_id="k")
        )


def test_jwks_endpoint() -> None:
    a = auth_app()
    r = TestClient(a.app).get("/.well-known/jwks.json")
    assert r.status_code == 200
    assert [k["kid"] for k in r.json()["keys"]] == ["test"]


# ---------------------------------------------------------------- OIDC id_token


def test_id_token_valid() -> None:
    idp = FakeIdp()
    claims = run(idp.verifier().verify(idp.token(), nonce=NONCE))
    assert (claims.subject, claims.email, claims.email_verified) == (
        "idp|alice",
        "alice@example.test",
        True,
    )


@pytest.mark.parametrize(
    ("overrides", "nonce"),
    [
        pytest.param({}, "another-nonce-123", id="nonce"),
        pytest.param({"aud": "other-client"}, NONCE, id="audience"),
        pytest.param({"iss": "https://evil.test"}, NONCE, id="issuer"),
        pytest.param({"exp": int(time.time()) - 600}, NONCE, id="expired"),
        pytest.param({"nonce": None}, NONCE, id="no-nonce"),
        pytest.param({"aud": ["acsrp-web", "other"]}, NONCE, id="multi-aud-without-azp"),
    ],
)
def test_id_token_rejected(overrides: dict[str, Any], nonce: str) -> None:
    idp = FakeIdp()
    with pytest.raises(InvalidIdToken):
        run(idp.verifier().verify(idp.token(**overrides), nonce=nonce))


def test_id_token_rejects_foreign_key_and_disallowed_alg() -> None:
    idp = FakeIdp()
    stranger = FakeIdp()
    verifier = idp.verifier()
    forged = stranger.token(headers={"kid": idp.kid})
    with pytest.raises(InvalidIdToken):
        run(verifier.verify(forged, nonce=NONCE))
    unsigned = jwt.encode(
        jwt.decode(idp.token(), options={"verify_signature": False}),
        None,
        algorithm="none",
        headers={"kid": idp.kid},
    )
    with pytest.raises(InvalidIdToken):
        run(verifier.verify(unsigned, nonce=NONCE))


def test_id_token_unknown_kid_refetches_jwks_at_most_once_a_minute() -> None:
    idp = FakeIdp()
    verifier = idp.verifier()

    async def go() -> None:
        await verifier.verify(idp.token(), nonce=NONCE)
        assert idp.jwks_calls == 1
        idp.rotate()  # the IdP rotated keys: the new kid forces one refetch
        verifier._fetched_at -= 120
        await verifier.verify(idp.token(), nonce=NONCE)
        assert idp.jwks_calls == 2
        for _ in range(3):  # forged kids within the minute do not hit the IdP again
            with pytest.raises(InvalidIdToken):
                await verifier.verify(idp.token(headers={"kid": "forged"}), nonce=NONCE)
        assert idp.jwks_calls == 2

    run(go())


def test_discovery_issuer_mismatch_is_unavailable() -> None:
    idp = FakeIdp()
    idp.discovery_issuer = "https://elsewhere.test"
    with pytest.raises(IdpUnavailable):
        run(idp.verifier().verify(idp.token(), nonce=NONCE))


def test_required_amr() -> None:
    idp = FakeIdp()
    verifier = idp.verifier(required_amr=["mfa"])
    with pytest.raises(InvalidIdToken):
        run(verifier.verify(idp.token(amr=["pwd"]), nonce=NONCE))
    assert run(verifier.verify(idp.token(amr=["pwd", "mfa"]), nonce=NONCE)).subject


# ---------------------------------------------------------------- refresh tokens


def store() -> SessionStore:
    return SessionStore(fakeredis.FakeAsyncRedis(), refresh_ttl_s=3600)


def test_refresh_rotation_and_reuse_detection() -> None:
    s = store()

    async def go() -> None:
        _, first = await s.start(USER, TENANT)
        second, session = await s.rotate(first)
        assert (session.user_id, session.tenant_id) == (USER, TENANT)
        third, _ = await s.rotate(second)
        # Replaying an already-used token revokes the whole family, including the newest token.
        with pytest.raises(RefreshRejected) as reuse:
            await s.rotate(first)
        assert reuse.value.outcome == "reuse"
        with pytest.raises(RefreshRejected) as revoked:
            await s.rotate(third)
        assert revoked.value.outcome == "revoked"

    run(go())


@pytest.mark.parametrize(
    "token",
    [
        "",
        "garbage",
        "rt1.nothex.xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
        "rt1." + "a" * 32 + ".short",
    ],
)
def test_malformed_or_unknown_refresh_token(token: str) -> None:
    with pytest.raises(RefreshRejected) as info:
        run(store().rotate(token))
    assert info.value.outcome == "invalid"


def test_refresh_token_from_another_family_is_invalid() -> None:
    s = store()

    async def go() -> None:
        _, token = await s.start(USER, TENANT)
        fid = token.split(".")[1]
        forged = f"rt1.{fid}.{'x' * 43}"  # right family, wrong secret
        with pytest.raises(RefreshRejected) as info:
            await s.rotate(forged)
        assert info.value.outcome == "invalid"
        assert (await s.rotate(token))[1].user_id == USER  # the real one still works

    run(go())


def test_refresh_ttl_is_set() -> None:
    s = store()

    async def go() -> None:
        _, token = await s.start(USER, TENANT)
        keys = [k async for k in s.redis.scan_iter("refresh:*")]
        assert len(keys) == 2
        for key in keys:
            assert 3500 < await s.redis.ttl(key) <= 3600
        assert token.startswith("rt1.")
        assert all(token.split(".")[2] not in k.decode() for k in keys)  # only hashes stored

    run(go())


def test_access_revocation_and_login_nonce() -> None:
    s = store()

    async def go() -> None:
        fid, _ = await s.start(USER, TENANT)
        assert await s.access_state("j1", USER, fid) == (False, 0)
        await s.revoke_access("j1", int(time.time()) + 60)
        await s.redis.set(f"permsver:{USER}", 4)
        assert await s.access_state("j1", USER, fid) == (True, 4)
        # Revoking or losing the session revokes its access tokens too.
        assert await s.access_state("j2", USER, fid) == (False, 4)
        await s.revoke_family(fid)
        assert (await s.access_state("j2", USER, fid))[0] is True
        assert (await s.access_state("j2", USER, "0" * 32))[0] is True  # unknown session

        exp = int(time.time()) + 60
        nonce = await s.new_nonce()
        assert await s.nonce_is_live(nonce)
        assert await s.consume_login(nonce, "id.token.x", exp) is True
        assert not await s.nonce_is_live(nonce)
        again = await s.new_nonce()
        assert await s.consume_login(again, "id.token.x", exp) is False  # id_token replay
        assert await s.consume_login("never-issued", "id.token.y", exp) is False

    run(go())


def test_revoke_family_does_not_recreate_an_expired_family() -> None:
    s = store()
    run(s.revoke_family("e" * 32))
    assert run(s.redis.exists("refresh:{" + "e" * 32 + "}:family")) == 0


def test_session_has_an_absolute_lifetime() -> None:
    s = SessionStore(fakeredis.FakeAsyncRedis(), refresh_ttl_s=3600)

    async def go() -> None:
        fid, token = await s.start(USER, TENANT)
        family = "refresh:{" + fid + "}:family"
        await s.redis.pexpire(family, 5000)  # most of the session has passed
        new, _ = await s.rotate(token)
        assert 0 < await s.redis.pttl(family) <= 5000  # rotation did not extend the session
        new_key = "refresh:{" + fid + "}:tok:" + hashlib.sha256(new.encode()).hexdigest()
        assert 0 < await s.redis.pttl(new_key) <= 5000  # the new token ends with the session
        await s.redis.delete(family)  # the session ended
        with pytest.raises(RefreshRejected):
            await s.rotate(new)

    run(go())


# ---------------------------------------------------------------- choosing the user


def cand(tenant: uuid.UUID, *, bound: bool = False, status: str = "active") -> Candidate:
    return Candidate(uuid.uuid4(), tenant, status, bound)


def test_choose_bound_user_wins() -> None:
    bound = cand(US, bound=True)
    assert choose_candidate([cand(EU), bound], email_verified=False, tenant_hint=None) == bound
    with pytest.raises(Forbidden):
        choose_candidate([bound], email_verified=True, tenant_hint=EU)


def test_choose_invitation_needs_verified_email() -> None:
    invite = cand(US)
    assert choose_candidate([invite], email_verified=True, tenant_hint=None) == invite
    with pytest.raises(Forbidden):
        choose_candidate([invite], email_verified=False, tenant_hint=None)
    with pytest.raises(Forbidden):
        choose_candidate([], email_verified=True, tenant_hint=None)


def test_choose_between_tenants() -> None:
    a, b = cand(US), cand(EU)
    with pytest.raises(TenantChoiceRequired) as info:
        choose_candidate([a, b], email_verified=True, tenant_hint=None)
    assert sorted(info.value.extensions["tenant_ids"]) == sorted([str(US), str(EU)])
    assert choose_candidate([a, b], email_verified=True, tenant_hint=EU) == b


# ---------------------------------------------------------------- endpoints


def with_probe(a: AuthApp) -> TestClient:
    app: FastAPI = a.app

    @app.get("/probe")
    async def probe(principal: CurrentPrincipal, tenant: TenantId) -> dict[str, Any]:
        return {"user_id": str(principal.user_id), "tenant_id": str(tenant)}

    return TestClient(app, base_url="https://testserver")


def start_login(c: TestClient) -> str:
    r = c.post("/api/v1/auth/nonce")
    assert r.status_code == 200
    assert "acsrp_login=" in r.headers["set-cookie"]
    return str(r.json()["nonce"])


def login(c: TestClient, a: AuthApp, **body: Any) -> Any:
    nonce = start_login(c)
    return c.post(
        "/api/v1/auth/token/exchange", json={"id_token": a.idp.token(nonce=nonce), **body}
    )


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


REFRESH = {"X-Requested-With": "fetch"}


def post_with_cookie(
    c: TestClient, path: str, cookie: str, headers: dict[str, str] | None = None
) -> Any:
    c.cookies.clear()
    c.cookies.set("acsrp_refresh", cookie)
    return c.post(path, headers=headers or {})


def test_login_issues_access_token_and_refresh_cookie() -> None:
    a = auth_app()
    user = a.directory.invite(US, roles=["supervisor"])
    c = with_probe(a)
    r = login(c, a)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["token_type"] == "Bearer" and body["expires_in"] == 900  # noqa: S105
    assert r.headers["cache-control"] == "no-store"
    cookie = r.headers["set-cookie"]
    for attribute in (
        "acsrp_refresh=rt1.",
        "HttpOnly",
        "Secure",
        "SameSite=strict",
        "Path=/api/v1/auth",
    ):
        assert attribute.lower() in cookie.lower(), attribute
    probe = c.get("/probe", headers=bearer(body["access_token"]))
    assert probe.json() == {"user_id": str(user), "tenant_id": str(US)}
    assert a.directory.users[user]["subject"] == "idp|alice"  # bound on first login


def test_id_token_can_be_exchanged_once() -> None:
    a = auth_app()
    a.directory.invite(US)
    c = with_probe(a)
    nonce = start_login(c)
    token = a.idp.token(nonce=nonce)
    first = c.post("/api/v1/auth/token/exchange", json={"id_token": token})
    assert first.status_code == 200
    c.cookies.set("acsrp_login", nonce)  # replay with the old cookie: the nonce is used up
    again = c.post("/api/v1/auth/token/exchange", json={"id_token": token})
    assert again.status_code == 401


def test_login_csrf_id_token_from_another_browser_is_refused() -> None:
    a = auth_app()
    a.directory.invite(US)
    attacker, victim = with_probe(a), with_probe(a)
    attackers_token = a.idp.token(nonce=start_login(attacker))
    start_login(victim)  # the victim's browser has its own login nonce
    r = victim.post("/api/v1/auth/token/exchange", json={"id_token": attackers_token})
    assert r.status_code == 401


def test_exchange_without_login_cookie_is_401() -> None:
    a = auth_app()
    a.directory.invite(US)
    r = with_probe(a).post(
        "/api/v1/auth/token/exchange", json={"id_token": a.idp.token(nonce="made-up-nonce")}
    )
    assert r.status_code == 401


@pytest.mark.parametrize(
    ("setup", "status"),
    [
        pytest.param(lambda d: None, 403, id="not-invited"),
        pytest.param(lambda d: d.invite(US, status="disabled"), 403, id="disabled"),
        pytest.param(lambda d: d.invite(EU), 403, id="other-region"),
        pytest.param(lambda d: d.invite(US, email="bob@example.test"), 403, id="other-email"),
    ],
)
def test_login_refused(setup: Any, status: int) -> None:
    a = auth_app()
    setup(a.directory)
    r = login(with_probe(a), a)
    assert r.status_code == status
    assert "set-cookie" not in r.headers


def test_login_with_several_invitations_needs_a_tenant() -> None:
    a = auth_app()
    a.directory.invite(US)
    a.directory.invite(uuid.uuid4())
    c = with_probe(a)
    nonce = start_login(c)
    token = a.idp.token(nonce=nonce)
    r = c.post("/api/v1/auth/token/exchange", json={"id_token": token})
    assert r.status_code == 409
    assert str(US) in r.json()["tenant_ids"]
    # Retried with the same id_token and login cookie: nothing was used up by the 409.
    retry = c.post("/api/v1/auth/token/exchange", json={"id_token": token, "tenant_id": str(US)})
    assert retry.status_code == 200


def test_invalid_id_token_is_401() -> None:
    a = auth_app()
    a.directory.invite(US)
    c = with_probe(a)
    start_login(c)
    r = c.post("/api/v1/auth/token/exchange", json={"id_token": a.idp.token(nonce="other-nonce")})
    assert r.status_code == 401


def test_refresh_rotates_and_detects_reuse() -> None:
    a = auth_app()
    a.directory.invite(US)
    c = with_probe(a)
    first = login(c, a).cookies["acsrp_refresh"]

    r = post_with_cookie(c, "/api/v1/auth/refresh", first, headers=REFRESH)
    assert r.status_code == 200, r.text
    second = r.cookies["acsrp_refresh"]
    assert second != first
    assert c.get("/probe", headers=bearer(r.json()["access_token"])).status_code == 200

    replay = post_with_cookie(c, "/api/v1/auth/refresh", first, headers=REFRESH)
    assert replay.status_code == 401
    assert 'acsrp_refresh=""' in replay.headers["set-cookie"]  # the client drops the cookie
    after = post_with_cookie(c, "/api/v1/auth/refresh", second, headers=REFRESH)
    assert after.status_code == 401  # the family was revoked


def test_refresh_requires_header_and_cookie() -> None:
    a = auth_app()
    a.directory.invite(US)
    c = with_probe(a)
    cookie = login(c, a).cookies["acsrp_refresh"]
    no_header = post_with_cookie(c, "/api/v1/auth/refresh", cookie)
    assert no_header.status_code == 403
    c.cookies.clear()
    assert c.post("/api/v1/auth/refresh", headers=REFRESH).status_code == 401


def test_refresh_refused_once_user_is_disabled() -> None:
    a = auth_app()
    user = a.directory.invite(US)
    c = with_probe(a)
    cookie = login(c, a).cookies["acsrp_refresh"]
    a.directory.users[user]["status"] = "disabled"
    r = post_with_cookie(c, "/api/v1/auth/refresh", cookie, headers=REFRESH)
    assert r.status_code == 401


def test_logout_revokes_access_token_and_refresh_family() -> None:
    a = auth_app()
    a.directory.invite(US)
    c = with_probe(a)
    r = login(c, a)
    access, cookie = r.json()["access_token"], r.cookies["acsrp_refresh"]
    out = post_with_cookie(c, "/api/v1/auth/logout", cookie, headers=bearer(access))
    assert out.status_code == 204
    assert c.get("/probe", headers=bearer(access)).status_code == 401
    r = post_with_cookie(c, "/api/v1/auth/refresh", cookie, headers=REFRESH)
    assert r.status_code == 401


def test_principal_requires_a_valid_bearer_token() -> None:
    a = auth_app()
    c = with_probe(a)
    missing = c.get("/probe")
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert c.get("/probe", headers={"Authorization": "Basic abc"}).status_code == 401
    assert c.get("/probe", headers=bearer("not.a.jwt")).status_code == 401


def test_roles_change_invalidates_older_tokens() -> None:
    a = auth_app()
    user = a.directory.invite(US)
    c = with_probe(a)
    access = login(c, a).json()["access_token"]
    run(a.redis.set(f"permsver:{user}", 1))
    assert c.get("/probe", headers=bearer(access)).status_code == 401


def test_session_store_down_fails_closed() -> None:
    a = auth_app()
    token, _ = a.app.state.access_tokens.issue(
        user_id=USER, tenant_id=US, roles=[], perms_ver=0, family_id=FID
    )

    class Down:
        def pipeline(self, *_: Any, **__: Any) -> Any:
            raise ConnectionError("redis down")

    a.app.state.sessions.redis = Down()
    assert with_probe(a).get("/probe", headers=bearer(token)).status_code == 503


def test_auth_not_configured_is_503() -> None:
    from app.main import create_app

    c = TestClient(create_app(Settings(app_env="test")))
    r = c.post("/api/v1/auth/token/exchange", json={"id_token": "x"})
    assert r.status_code == 503
    assert c.get("/.well-known/jwks.json").status_code == 503


# ---------------------------------------------------------------- review fixes


def test_database_error_during_refresh_does_not_burn_the_token() -> None:
    a = auth_app()
    a.directory.invite(US)
    c = with_probe(a)
    cookie = login(c, a).cookies["acsrp_refresh"]
    real_load = a.directory.load

    async def failing_load(*_: Any) -> Any:
        raise ConnectionError("database blip")

    a.directory.load = failing_load  # type: ignore[method-assign]
    c_err = TestClient(a.app, base_url="https://testserver", raise_server_exceptions=False)
    assert (
        post_with_cookie(c_err, "/api/v1/auth/refresh", cookie, headers=REFRESH).status_code == 500
    )
    a.directory.load = real_load  # type: ignore[method-assign]
    retry = post_with_cookie(c, "/api/v1/auth/refresh", cookie, headers=REFRESH)
    assert retry.status_code == 200  # not treated as a replay


def test_logout_with_expired_access_token_uses_the_cookie() -> None:
    a = auth_app()
    a.directory.invite(US)
    c = with_probe(a)
    r = login(c, a)
    access, cookie = r.json()["access_token"], r.cookies["acsrp_refresh"]
    c.cookies.clear()
    c.cookies.set("acsrp_refresh", cookie)
    expired = {"Authorization": "Bearer not.a.valid.token"}
    assert c.post("/api/v1/auth/logout", headers=expired).status_code == 403  # needs the header
    out = c.post("/api/v1/auth/logout", headers=expired | REFRESH)
    assert out.status_code == 204
    # The session is gone: the refresh token and the still-unexpired access token both fail.
    assert post_with_cookie(c, "/api/v1/auth/refresh", cookie, headers=REFRESH).status_code == 401
    assert c.get("/probe", headers=bearer(access)).status_code == 401


def test_logout_needs_a_token_or_a_cookie() -> None:
    assert with_probe(auth_app()).post("/api/v1/auth/logout").status_code == 401


def test_reuse_detection_also_stops_issued_access_tokens() -> None:
    a = auth_app()
    a.directory.invite(US)
    c = with_probe(a)
    first = login(c, a).cookies["acsrp_refresh"]
    rotated = post_with_cookie(c, "/api/v1/auth/refresh", first, headers=REFRESH)
    access = rotated.json()["access_token"]
    assert c.get("/probe", headers=bearer(access)).status_code == 200
    assert post_with_cookie(c, "/api/v1/auth/refresh", first, headers=REFRESH).status_code == 401
    assert c.get("/probe", headers=bearer(access)).status_code == 401


def test_cached_idp_keys_are_used_while_the_idp_is_down() -> None:
    idp = FakeIdp()
    verifier = idp.verifier()

    async def go() -> None:
        await verifier.verify(idp.token(), nonce=NONCE)
        verifier._fetched_at -= 7200  # cache is past its TTL
        idp.discovery_issuer = "https://broken.test"  # the next fetch fails
        assert (await verifier.verify(idp.token(), nonce=NONCE)).subject == "idp|alice"
        calls = idp.jwks_calls
        await verifier.verify(idp.token(), nonce=NONCE)  # backing off: no new fetch
        assert idp.jwks_calls == calls

    run(go())


def test_email_verified_as_string() -> None:
    idp = FakeIdp()
    claims = run(idp.verifier().verify(idp.token(email_verified="true"), nonce=NONCE))
    assert claims.email_verified is True
    claims = run(idp.verifier().verify(idp.token(email_verified="false"), nonce=NONCE))
    assert claims.email_verified is False
