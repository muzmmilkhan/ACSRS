"""Per-ticket run lock (LLD §5 `lock:ticket:{id}`, §18.2).

One agent run per ticket. Taken with `SET NX PX`; a heartbeat renews it with
compare-and-`PEXPIRE` while the holder lives and it is released with compare-and-`DEL`, so a
holder never extends or deletes a lock that has passed to someone else. A crashed worker stops
renewing and loses the lock within the TTL.
"""

from __future__ import annotations

import asyncio
import secrets
import time
import uuid
from types import TracebackType
from typing import Final, Self

from redis.asyncio import Redis

from app.core.logging import get_logger

LOCK_TTL_MS: Final = 60_000
RENEW_EVERY_S: Final = 20.0

# KEYS[1] lock key, ARGV[1] owner token, ARGV[2] TTL in ms.
_RENEW: Final = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('PEXPIRE', KEYS[1], ARGV[2])
end
return 0
"""
_RELEASE: Final = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""

log = get_logger(__name__)


class LockLost(Exception):
    """The lock expired or passed to another holder: stop without writing further state."""


def lock_key(ticket_id: uuid.UUID) -> str:
    return f"lock:ticket:{ticket_id}"


class TicketLock:
    """`async with TicketLock(redis, ticket_id) as lock:` then check `lock.acquired`.

    Between steps, call `lock.ensure()`: it raises LockLost once a renewal found another
    owner, or no renewal succeeded for a whole TTL (Redis unreachable).
    """

    def __init__(
        self,
        redis: Redis,
        ticket_id: uuid.UUID,
        *,
        ttl_ms: int = LOCK_TTL_MS,
        renew_every_s: float = RENEW_EVERY_S,
    ) -> None:
        self._redis = redis
        self.key = lock_key(ticket_id)
        self._token = secrets.token_hex(16)
        self._ttl_ms = ttl_ms
        self._renew_every_s = renew_every_s
        self._heartbeat: asyncio.Task[None] | None = None
        self.acquired = False
        self.lost = False

    async def __aenter__(self) -> Self:
        self.acquired = bool(await self._redis.set(self.key, self._token, nx=True, px=self._ttl_ms))
        if self.acquired:
            self._heartbeat = asyncio.create_task(self._renew_forever())
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._heartbeat is not None:
            self._heartbeat.cancel()
            try:
                await self._heartbeat
            except asyncio.CancelledError:
                pass
        if self.acquired and not self.lost:
            try:
                await self._redis.eval(_RELEASE, 1, self.key, self._token)
            except Exception as error:  # it expires on its own within the TTL
                log.warning("lock.release_failed", key=self.key, error=type(error).__name__)

    def ensure(self) -> None:
        if not self.acquired or self.lost:
            raise LockLost(self.key)

    async def _renew_forever(self) -> None:
        last_ok = time.monotonic()
        while True:
            await asyncio.sleep(self._renew_every_s)
            try:
                renewed = await self._redis.eval(
                    _RENEW, 1, self.key, self._token, str(self._ttl_ms)
                )
            except Exception as error:
                log.warning("lock.renew_failed", key=self.key, error=type(error).__name__)
                if (time.monotonic() - last_ok) * 1000 >= self._ttl_ms:
                    self.lost = True  # it may have expired and been taken meanwhile
                    return
                continue
            if not renewed:
                self.lost = True
                log.warning("lock.lost", key=self.key)
                return
            last_ok = time.monotonic()
