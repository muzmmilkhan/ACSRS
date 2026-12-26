"""Verifies the IdP's OIDC id_token (LLD §16.1).

Checks: signature against the IdP's JWKS (from discovery), alg in an allow-list, iss, aud, exp,
iat, nonce, and optionally `amr` (MFA). The JWKS is cached and refetched when a token names an
unknown key id, at most once per REFETCH_INTERVAL_S, so forged kids cannot flood the IdP.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt

ALLOWED_ALGS = ("RS256", "ES256")  # never "none" or HS*
LEEWAY_S = 60
JWKS_TTL_S = 3600
REFETCH_INTERVAL_S = 60
FAILURE_BACKOFF_S = 30


class InvalidIdToken(Exception):
    """The id_token is invalid. The message is for logs, not for the client."""


class IdpUnavailable(Exception):
    """The IdP's discovery document or JWKS could not be fetched."""


@dataclass(frozen=True)
class IdTokenClaims:
    subject: str
    email: str | None
    email_verified: bool
    name: str | None
    exp: int


class OidcVerifier:
    def __init__(
        self,
        issuer: str,
        audience: str,
        *,
        required_amr: list[str] | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self.issuer = issuer  # compared exactly with `iss`; some IdPs end it with "/"
        self.audience = audience
        self.required_amr = set(required_amr or [])
        self._http = http or httpx.AsyncClient(timeout=5.0)
        self._lock = asyncio.Lock()
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at = 0.0
        self._failed_at = float("-inf")

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _fetch_keys(self) -> None:
        try:
            discovery = await self._http.get(
                f"{self.issuer.rstrip('/')}/.well-known/openid-configuration"
            )
            discovery.raise_for_status()
            document = discovery.json()
            if document.get("issuer") != self.issuer:
                raise ValueError("discovery issuer does not match OIDC_ISSUER")
            jwks_uri = document["jwks_uri"]
            response = await self._http.get(jwks_uri)
            response.raise_for_status()
            keys: dict[str, jwt.PyJWK] = {}
            for data in response.json().get("keys", []):
                if data.get("use", "sig") != "sig" or not data.get("kid"):
                    continue
                try:
                    keys[data["kid"]] = jwt.PyJWK(data)
                except jwt.PyJWTError:
                    continue  # key type we do not use
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise IdpUnavailable(type(exc).__name__) from exc
        self._keys = keys
        self._fetched_at = time.monotonic()

    async def _key(self, kid: str) -> jwt.PyJWK:
        async with self._lock:
            now = time.monotonic()
            age = now - self._fetched_at
            stale = not self._keys or age >= JWKS_TTL_S
            wanted = stale or (kid not in self._keys and age >= REFETCH_INTERVAL_S)
            if wanted and now - self._failed_at >= FAILURE_BACKOFF_S:
                try:
                    await self._fetch_keys()
                except IdpUnavailable:
                    self._failed_at = time.monotonic()
                    if not self._keys:
                        raise
                    # IdP down: keep using the keys we have rather than refuse every login.
            elif wanted and not self._keys:
                raise IdpUnavailable("backing off after a failed fetch")
        key = self._keys.get(kid)
        if key is None:
            raise InvalidIdToken("unknown key id")
        return key

    async def verify(self, id_token: str, *, nonce: str) -> IdTokenClaims:
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise InvalidIdToken("malformed") from exc
        kid, alg = header.get("kid"), header.get("alg")
        if not isinstance(kid, str) or alg not in ALLOWED_ALGS:
            raise InvalidIdToken("missing kid or disallowed alg")
        key = await self._key(kid)
        try:
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key,
                algorithms=[alg],
                audience=self.audience,
                issuer=self.issuer,
                leeway=LEEWAY_S,
                options={"require": ["sub", "iss", "aud", "exp", "iat"]},
            )
        except jwt.PyJWTError as exc:
            raise InvalidIdToken(type(exc).__name__) from exc

        if not nonce or claims.get("nonce") != nonce:
            raise InvalidIdToken("nonce mismatch")
        # With several audiences, OIDC requires azp to name this client.
        aud = claims["aud"]
        if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != self.audience:
            raise InvalidIdToken("azp mismatch")
        if self.required_amr:
            amr = claims.get("amr")
            if not isinstance(amr, list) or not self.required_amr.intersection(amr):
                raise InvalidIdToken("required amr missing")

        email = claims.get("email")
        name = claims.get("name")
        return IdTokenClaims(
            subject=str(claims["sub"]),
            email=email if isinstance(email, str) else None,
            # Some IdPs send the boolean as the string "true".
            email_verified=claims.get("email_verified") in (True, "true"),
            name=name if isinstance(name, str) else None,
            exp=int(claims["exp"]),
        )
