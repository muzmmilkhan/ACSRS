"""API keys for system integrations (LLD §17.1).

Format: `acsrp_<prefix>_<secret>`. The prefix (8 base32 characters) is stored in clear and is
unique, so a key is found by prefix without knowing its tenant. The secret (32 random bytes) is
stored only as an argon2id hash and checked with argon2's constant-time verify.

Verifying argon2id costs tens of milliseconds of CPU and 64 MiB, so a successful check is
cached in memory, keyed by the key id and its stored hash, holding a SHA-256 of the presented
token. Revoked and expired state is read from the database on every request, so a revoked key
stops at once even while cached. Failed checks are never cached.

Floods (until the P1-07 rate limits): concurrent verifications are bounded by the CPU count, and
a request that cannot get a slot within `verify_wait_s` is refused as busy (503) rather than
queued; unknown prefixes are remembered for a few seconds so random tokens do not each cost a
database round trip. An unknown prefix answers faster than a wrong secret; prefixes are not
secret (they are listed to admins), so that reveals nothing an attacker could use.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import re
import secrets
import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

import anyio.to_thread
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

TOKEN_PREFIX: Final = "acsrp_"  # noqa: S105 - the key format, not a secret
PREFIX_ALPHABET: Final = "abcdefghijklmnopqrstuvwxyz234567"
PREFIX_LEN: Final = 8
_TOKEN = re.compile(rf"acsrp_([{PREFIX_ALPHABET}]{{{PREFIX_LEN}}})_([A-Za-z0-9_-]{{43}})")


class InvalidApiKey(Exception):
    """The key is malformed, unknown, revoked, expired or wrong. Callers answer 401."""

    @property
    def reason(self) -> str:
        return str(self)


@dataclass(frozen=True)
class Found:
    """A live key whose secret is still to be checked (ApiKeyAuthenticator.verify)."""

    record: ApiKeyRecord
    secret: str
    digest: bytes  # SHA-256 of the presented token


class VerifierBusy(Exception):
    """Every verification slot stayed taken for `verify_wait_s`. Callers answer 503."""


@dataclass(frozen=True)
class NewKey:
    prefix: str
    token: str  # shown to the creator once
    key_hash: str


@dataclass(frozen=True)
class ApiKeyRecord:
    key_id: uuid.UUID
    tenant_id: uuid.UUID
    key_hash: str
    scopes: tuple[str, ...]
    rate_limit_per_min: int
    expires_at: datetime | None
    revoked_at: datetime | None


Lookup = Callable[[str], Awaitable[ApiKeyRecord | None]]

_hasher = PasswordHasher()  # argon2id, RFC 9106 low-memory profile


def is_api_key(credentials: str) -> bool:
    return credentials.startswith(TOKEN_PREFIX)


def parse(token: str) -> tuple[str, str] | None:
    """(prefix, secret), or None if the token is not a well-formed key."""
    match = _TOKEN.fullmatch(token)
    return (match.group(1), match.group(2)) if match else None


def new_key() -> NewKey:
    prefix = "".join(secrets.choice(PREFIX_ALPHABET) for _ in range(PREFIX_LEN))
    secret = secrets.token_urlsafe(32)  # 43 characters
    return NewKey(prefix, f"{TOKEN_PREFIX}{prefix}_{secret}", _hasher.hash(secret))


def _verify(key_hash: str, secret: str) -> bool:
    try:
        return _hasher.verify(key_hash, secret)
    except (VerificationError, InvalidHashError):
        return False


class ApiKeyAuthenticator:
    def __init__(
        self,
        lookup: Lookup,
        *,
        cache_size: int = 10_000,
        cache_ttl_s: float = 300.0,
        max_concurrent_verifications: int | None = None,
        verify_wait_s: float = 1.0,
        unknown_ttl_s: float = 5.0,
        unknown_size: int = 10_000,
    ) -> None:
        self._lookup = lookup
        self._verify_wait_s = verify_wait_s
        self._unknown_ttl_s = unknown_ttl_s
        self._unknown_size = unknown_size
        self._unknown: OrderedDict[str, float] = OrderedDict()  # prefix -> seen at
        self._cache_size = cache_size
        self._cache_ttl_s = cache_ttl_s
        # (key id, stored hash) -> (sha256 of the token, verified at)
        self._verified: OrderedDict[tuple[uuid.UUID, str], tuple[bytes, float]] = OrderedDict()
        self._slots = asyncio.Semaphore(max_concurrent_verifications or os.cpu_count() or 2)

    async def authenticate(self, token: str, now: datetime | None = None) -> ApiKeyRecord:
        found = await self.find(token, now)
        return await self.verify(found)

    async def find(self, token: str, now: datetime | None = None) -> Found:
        """The live key the token names. InvalidApiKey: malformed, unknown, revoked, expired."""
        parsed = parse(token)
        if parsed is None:
            raise InvalidApiKey("malformed")
        prefix, secret = parsed
        if self._known_unknown(prefix):
            raise InvalidApiKey("unknown")
        record = await self._lookup(prefix)
        if record is None:
            self._remember_unknown(prefix)
            raise InvalidApiKey("unknown")
        now = now or datetime.now(UTC)
        if record.revoked_at is not None:
            raise InvalidApiKey("revoked")
        if record.expires_at is not None and record.expires_at <= now:
            raise InvalidApiKey("expired")

        return Found(record, secret, hashlib.sha256(token.encode()).digest())

    def is_verified(self, found: Found) -> bool:
        """True if this exact token was verified recently (no argon2 needed)."""
        return self._cached((found.record.key_id, found.record.key_hash), found.digest)

    async def verify(self, found: Found) -> ApiKeyRecord:
        """Checks the secret (cached or argon2id). InvalidApiKey('wrong secret'), VerifierBusy."""
        record, secret, digest = found.record, found.secret, found.digest
        cache_key = (record.key_id, record.key_hash)
        if self._cached(cache_key, digest):
            return record
        try:
            await asyncio.wait_for(self._slots.acquire(), self._verify_wait_s)
        except TimeoutError as exc:
            raise VerifierBusy from exc
        try:
            ok = await anyio.to_thread.run_sync(_verify, record.key_hash, secret)
        finally:
            self._slots.release()
        if not ok:
            raise InvalidApiKey("wrong secret")
        self._remember(cache_key, digest)
        return record

    def _cached(self, cache_key: tuple[uuid.UUID, str], digest: bytes) -> bool:
        entry = self._verified.get(cache_key)
        if entry is None:
            return False
        cached_digest, at = entry
        if time.monotonic() - at > self._cache_ttl_s:
            del self._verified[cache_key]
            return False
        return hmac.compare_digest(cached_digest, digest)

    def _remember(self, cache_key: tuple[uuid.UUID, str], digest: bytes) -> None:
        self._verified[cache_key] = (digest, time.monotonic())
        self._verified.move_to_end(cache_key)
        while len(self._verified) > self._cache_size:
            self._verified.popitem(last=False)

    def _known_unknown(self, prefix: str) -> bool:
        at = self._unknown.get(prefix)
        if at is None:
            return False
        if time.monotonic() - at > self._unknown_ttl_s:
            del self._unknown[prefix]
            return False
        return True

    def _remember_unknown(self, prefix: str) -> None:
        self._unknown[prefix] = time.monotonic()
        self._unknown.move_to_end(prefix)
        while len(self._unknown) > self._unknown_size:
            self._unknown.popitem(last=False)
