"""Redis state for staff sessions (LLD §5, §16.1).

Keys (the `{fid}` hash tag keeps one family's keys in one Redis Cluster slot):
- `refresh:{fid}:family`    HASH user_id, tenant_id, revoked  TTL = session lifetime, never renewed
- `refresh:{fid}:tok:{sha}` HASH used (0/1)                   TTL = what is left of the family
- `revoked:jti:{jti}`       STRING                            TTL until the access token expires
- `permsver:{user_id}`      STRING int                        no TTL; bumped when roles change
- `oidc:nonce:{sha}`        STRING                            10 min; one login attempt
- `oidc:used:{sha}`         STRING                            TTL until the id_token expires

Refresh tokens are opaque: `rt1.<family id>.<secret>`; only their SHA-256 is stored. A family is
one login session with an absolute lifetime (REFRESH_TOKEN_TTL_S): rotation never extends it.
Rotation marks the presented token used and stores a new one in the same family, atomically (Lua).
A used token presented again means it was stolen or replayed: the family is revoked, and access
tokens issued from it stop working too (they carry the family id).
"""

from __future__ import annotations

import hashlib
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Any, Literal

import redis.asyncio as aioredis

PREFIX = "rt1"
NONCE_TTL_S = 600

_ROTATE = """
if redis.call('EXISTS', KEYS[1]) == 0 then return {'invalid'} end
if redis.call('HGET', KEYS[1], 'revoked') == '1' then return {'revoked'} end
local used = redis.call('HGET', KEYS[2], 'used')
if not used then return {'invalid'} end
if used == '1' then
  redis.call('HSET', KEYS[1], 'revoked', '1')
  return {'reuse'}
end
local remaining = redis.call('PTTL', KEYS[1])
if remaining <= 0 then return {'invalid'} end
redis.call('HSET', KEYS[2], 'used', '1')
redis.call('HSET', KEYS[3], 'used', '0')
redis.call('PEXPIRE', KEYS[3], remaining)
return {'ok', redis.call('HGET', KEYS[1], 'user_id'), redis.call('HGET', KEYS[1], 'tenant_id')}
"""

_REVOKE = """
if redis.call('EXISTS', KEYS[1]) == 1 then redis.call('HSET', KEYS[1], 'revoked', '1') end
return 1
"""


@dataclass(frozen=True)
class RefreshSession:
    family_id: str
    user_id: uuid.UUID
    tenant_id: uuid.UUID


RotateOutcome = Literal["invalid", "revoked", "reuse"]


class RefreshRejected(Exception):
    def __init__(self, outcome: RotateOutcome) -> None:
        super().__init__(outcome)
        self.outcome = outcome


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def family_id_of(token: str) -> str | None:
    """The family id of a well-formed refresh token, else None."""
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != PREFIX or len(parts[1]) != 32 or len(parts[2]) < 32:
        return None
    try:
        int(parts[1], 16)
    except ValueError:
        return None
    return parts[1]


def _family_key(fid: str) -> str:
    return f"refresh:{{{fid}}}:family"


def _token_key(fid: str, token: str) -> str:
    return f"refresh:{{{fid}}}:tok:{_sha(token)}"


def _new_token(fid: str) -> str:
    return f"{PREFIX}.{fid}.{secrets.token_urlsafe(32)}"


class SessionStore:
    def __init__(self, redis: aioredis.Redis, *, refresh_ttl_s: int) -> None:
        self.redis = redis
        self.refresh_ttl_s = refresh_ttl_s
        self._rotate: Any = redis.register_script(_ROTATE)
        self._revoke: Any = redis.register_script(_REVOKE)

    # ------------------------------------------------------------ refresh tokens

    async def start(self, user_id: uuid.UUID, tenant_id: uuid.UUID) -> tuple[str, str]:
        """Starts a token family at login. Returns (family id, first refresh token)."""
        fid = uuid.uuid4().hex
        token = _new_token(fid)
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.hset(
                _family_key(fid),
                mapping={"user_id": str(user_id), "tenant_id": str(tenant_id), "revoked": "0"},
            )
            pipe.expire(_family_key(fid), self.refresh_ttl_s)
            pipe.hset(_token_key(fid, token), "used", "0")
            pipe.expire(_token_key(fid, token), self.refresh_ttl_s)
            await pipe.execute()
        return fid, token

    async def peek(self, token: str) -> RefreshSession | None:
        """The live, unrevoked family of an unused refresh token; changes nothing.

        Lets the caller check the user before rotating, so a failure there does not burn the
        token (rotate() still decides atomically).
        """
        fid = family_id_of(token)
        if fid is None:
            return None
        async with self.redis.pipeline(transaction=False) as pipe:
            pipe.hget(_token_key(fid, token), "used")
            pipe.hgetall(_family_key(fid))
            used, family = await pipe.execute()
        if _text_or_none(used) != "0" or not family:
            return None
        values = {_text(k): _text(v) for k, v in family.items()}
        if values.get("revoked") == "1":
            return None
        return RefreshSession(fid, uuid.UUID(values["user_id"]), uuid.UUID(values["tenant_id"]))

    async def rotate(self, token: str) -> tuple[str, RefreshSession]:
        """Swaps a refresh token for a new one. Raises RefreshRejected."""
        fid = family_id_of(token)
        if fid is None:
            raise RefreshRejected("invalid")
        new_token = _new_token(fid)
        result = await self._rotate(
            keys=[_family_key(fid), _token_key(fid, token), _token_key(fid, new_token)]
        )
        status = _text(result[0])
        if status != "ok":
            raise RefreshRejected(status)  # type: ignore[arg-type]
        session = RefreshSession(fid, uuid.UUID(_text(result[1])), uuid.UUID(_text(result[2])))
        return new_token, session

    async def family_of(self, token: str) -> RefreshSession | None:
        """The family a refresh token belongs to, if the token is one of its tokens (any state)."""
        fid = family_id_of(token)
        if fid is None or not await self.redis.exists(_token_key(fid, token)):
            return None
        family = await self.redis.hgetall(_family_key(fid))
        if not family:
            return None
        values = {_text(k): _text(v) for k, v in family.items()}
        return RefreshSession(fid, uuid.UUID(values["user_id"]), uuid.UUID(values["tenant_id"]))

    async def first_reuse_report(self, family_id: str, ttl_s: int) -> bool:
        """True once per family: replays of a revoked family are audited only the first time."""
        return bool(await self.redis.set(f"reuse_reported:{{{family_id}}}", 1, nx=True, ex=ttl_s))

    async def revoke_family(self, family_id: str) -> None:
        await self._revoke(keys=[_family_key(family_id)])

    # ------------------------------------------------------------ access tokens

    async def revoke_access(self, jti: str, exp: int) -> None:
        ttl = exp - int(time.time())
        if ttl > 0:
            await self.redis.set(f"revoked:jti:{jti}", "1", ex=ttl)

    async def access_state(self, jti: str, user_id: uuid.UUID, family_id: str) -> tuple[bool, int]:
        """(revoked, current perms_ver) for an access token, in one round trip.

        Revoked means: the token was logged out, or its session (family) was revoked or ended.
        """
        async with self.redis.pipeline(transaction=False) as pipe:
            pipe.exists(f"revoked:jti:{jti}")
            pipe.get(f"permsver:{user_id}")
            pipe.hget(_family_key(family_id), "revoked")
            jti_revoked, perms_ver, family_revoked = await pipe.execute()
        revoked = bool(jti_revoked) or _text_or_none(family_revoked) != "0"
        return revoked, int(perms_ver or 0)

    async def perms_ver(self, user_id: uuid.UUID) -> int:
        return int(await self.redis.get(f"permsver:{user_id}") or 0)

    async def bump_perms_ver(self, user_id: uuid.UUID) -> int:
        """Call after changing a user's roles or disabling them: their access tokens stop at the
        next request instead of at expiry, and the next refresh picks up the new roles."""
        return int(await self.redis.incr(f"permsver:{user_id}"))

    # ------------------------------------------------------------ login nonce and replay

    async def new_nonce(self) -> str:
        nonce = secrets.token_urlsafe(32)
        await self.redis.set(f"oidc:nonce:{_sha(nonce)}", "1", ex=NONCE_TTL_S)
        return nonce

    async def nonce_is_live(self, nonce: str) -> bool:
        return bool(await self.redis.exists(f"oidc:nonce:{_sha(nonce)}"))

    async def consume_login(self, nonce: str, id_token: str, exp: int) -> bool:
        """Uses up the nonce and the id_token together. False if either was already used."""
        ttl = max(exp - int(time.time()), 1) + 60  # outlives the verifier's leeway
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.delete(f"oidc:nonce:{_sha(nonce)}")
            pipe.set(f"oidc:used:{_sha(id_token)}", "1", nx=True, ex=ttl)
            nonce_deleted, token_claimed = await pipe.execute()
        return bool(nonce_deleted) and bool(token_claimed)


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def _text_or_none(value: Any) -> str | None:
    return None if value is None else _text(value)
