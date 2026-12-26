"""API access tokens: issue and verify (LLD §16.1).

Claims: sub (user id), tid (tenant id), roles[], perms_ver, sid (session = refresh token family),
jti, iat, exp, aud, iss.
Verification checks signature, kid, alg, iss, aud and exp; revocation and perms_ver are checked
against Redis by the caller (app/api/deps.py), because they change after issue.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any

import jwt

from app.core.security.keys import ALGORITHM, KeySet

LEEWAY_S = 30


class InvalidToken(Exception):
    """The token is malformed, forged, expired or for another audience."""


@dataclass(frozen=True)
class AccessClaims:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    roles: tuple[str, ...]
    perms_ver: int
    family_id: str
    jti: str
    exp: int


class AccessTokens:
    def __init__(self, keys: KeySet, *, issuer: str, audience: str, ttl_s: int) -> None:
        self.keys = keys
        self.issuer = issuer
        self.audience = audience
        self.ttl_s = ttl_s

    def issue(
        self,
        *,
        user_id: uuid.UUID,
        tenant_id: uuid.UUID,
        roles: list[str],
        perms_ver: int,
        family_id: str,
        now: int | None = None,
    ) -> tuple[str, AccessClaims]:
        iat = int(time.time()) if now is None else now
        claims = AccessClaims(
            user_id=user_id,
            tenant_id=tenant_id,
            roles=tuple(sorted(roles)),
            perms_ver=perms_ver,
            family_id=family_id,
            jti=uuid.uuid4().hex,
            exp=iat + self.ttl_s,
        )
        payload = {
            "sub": str(user_id),
            "tid": str(tenant_id),
            "roles": list(claims.roles),
            "perms_ver": perms_ver,
            "sid": family_id,
            "jti": claims.jti,
            "iat": iat,
            "exp": claims.exp,
            "iss": self.issuer,
            "aud": self.audience,
        }
        token = jwt.encode(
            payload,
            self.keys.signing_key,
            algorithm=ALGORITHM,
            headers={"kid": self.keys.signing_kid},
        )
        return token, claims

    def verify(self, token: str) -> AccessClaims:
        try:
            kid = jwt.get_unverified_header(token).get("kid")
            key = self.keys.verify_keys.get(kid) if isinstance(kid, str) else None
            if key is None:
                raise InvalidToken("unknown key id")
            payload: dict[str, Any] = jwt.decode(
                token,
                key,
                algorithms=[ALGORITHM],  # never taken from the token header
                audience=self.audience,
                issuer=self.issuer,
                leeway=LEEWAY_S,
                options={"require": ["sub", "tid", "sid", "jti", "iat", "exp", "iss", "aud"]},
            )
            roles = payload.get("roles", [])
            perms_ver = payload.get("perms_ver", 0)
            if not isinstance(roles, list) or not all(isinstance(r, str) for r in roles):
                raise InvalidToken("bad roles claim")
            if not isinstance(perms_ver, int):
                raise InvalidToken("bad perms_ver claim")
            return AccessClaims(
                user_id=uuid.UUID(payload["sub"]),
                tenant_id=uuid.UUID(payload["tid"]),
                roles=tuple(roles),
                perms_ver=perms_ver,
                family_id=str(payload["sid"]),
                jti=str(payload["jti"]),
                exp=int(payload["exp"]),
            )
        except (jwt.PyJWTError, ValueError, TypeError) as exc:
            raise InvalidToken(str(exc)) from exc
