"""Test doubles for auth: a fake IdP (discovery + JWKS over httpx.MockTransport), a fake staff
directory, and an app wired with in-memory keys and fakeredis."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import fakeredis
import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI

from app.core.config import Settings
from app.core.rate_limit import RateLimiter
from app.core.security.keys import KeySet, generate_test_keyset
from app.core.security.oidc import OidcVerifier
from app.core.security.sessions import SessionStore
from app.main import create_app
from app.services.auth import AuthService, Candidate, StaffUser

ISSUER = "https://idp.example.test"
CLIENT_ID = "acsrp-web"
NONCE = "nonce-0123456789"


class FakeIdp:
    def __init__(self) -> None:
        self.kid = "idp-1"
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.jwks_calls = 0
        self.discovery_issuer = ISSUER

    def rotate(self) -> None:
        self.kid = f"idp-{uuid.uuid4().hex[:6]}"
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def _handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/openid-configuration":
            return httpx.Response(
                200, json={"issuer": self.discovery_issuer, "jwks_uri": f"{ISSUER}/jwks"}
            )
        if request.url.path == "/jwks":
            self.jwks_calls += 1
            jwk: dict[str, Any] = jwt.algorithms.RSAAlgorithm.to_jwk(
                self.key.public_key(), as_dict=True
            )
            jwk.update(kid=self.kid, use="sig", alg="RS256")
            return httpx.Response(200, json={"keys": [jwk]})
        return httpx.Response(404)

    def verifier(self, **kwargs: Any) -> OidcVerifier:
        http = httpx.AsyncClient(transport=httpx.MockTransport(self._handler))
        return OidcVerifier(ISSUER, CLIENT_ID, http=http, **kwargs)

    def token(self, *, headers: dict[str, Any] | None = None, **overrides: Any) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "sub": "idp|alice",
            "email": "alice@example.test",
            "email_verified": True,
            "name": "Alice",
            "nonce": NONCE,
            "iat": now,
            "exp": now + 300,
        }
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(
            claims, self.key, algorithm="RS256", headers={"kid": self.kid, **(headers or {})}
        )


@dataclass
class FakeDirectory:
    users: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)

    def invite(
        self,
        tenant_id: uuid.UUID,
        email: str = "alice@example.test",
        roles: list[str] | None = None,
        status: str = "active",
    ) -> uuid.UUID:
        user_id = uuid.uuid4()
        self.users[user_id] = {
            "tenant_id": tenant_id,
            "email": email,
            "subject": None,
            "status": status,
            "roles": roles or ["agent"],
        }
        return user_id

    async def find(self, subject: str, email: str | None) -> list[Candidate]:
        return [
            Candidate(uid, u["tenant_id"], u["status"], u["subject"] is not None)
            for uid, u in self.users.items()
            if u["subject"] == subject or (u["subject"] is None and email and u["email"] == email)
        ]

    async def activate(
        self, candidate: Candidate, *, subject: str, name: str | None
    ) -> StaffUser | None:
        u = self.users[candidate.user_id]
        if u["subject"] is None:
            u["subject"] = subject
        if u["subject"] != subject:
            return None
        return StaffUser(candidate.user_id, u["tenant_id"], u["status"], sorted(u["roles"]))

    async def load(self, user_id: uuid.UUID, tenant_id: uuid.UUID) -> StaffUser | None:
        u = self.users.get(user_id)
        if u is None or u["tenant_id"] != tenant_id:
            return None
        return StaffUser(user_id, tenant_id, u["status"], sorted(u["roles"]))


US, EU = uuid.uuid4(), uuid.uuid4()


async def regions(tenant_id: uuid.UUID) -> str | None:
    return {US: "us", EU: "eu"}.get(tenant_id)


@dataclass
class AuthApp:
    app: FastAPI
    idp: FakeIdp
    directory: FakeDirectory
    redis: Any
    keys: KeySet


def auth_app(*, settings: Settings | None = None) -> AuthApp:
    settings = settings or Settings(app_env="test", cell_region="us")
    keys = generate_test_keyset()
    app = create_app(settings, keyset=keys)
    redis = fakeredis.FakeAsyncRedis()
    idp, directory = FakeIdp(), FakeDirectory()
    app.state.redis = redis
    app.state.sessions = SessionStore(redis, refresh_ttl_s=settings.refresh_token_ttl_s)
    app.state.rate_limiter = RateLimiter(redis)
    app.state.tenant_regions = regions
    app.state.auth_service = AuthService(
        oidc=idp.verifier(),
        directory=directory,
        tokens=app.state.access_tokens,
        sessions=app.state.sessions,
        regions=regions,
        cell_region=settings.cell_region,
    )
    return AuthApp(app, idp, directory, redis, keys)
