"""HTTP Idempotency-Key for POSTs that create resources (LLD §5, §7.1).

A client that retries a POST with the same `Idempotency-Key` gets the first response again
instead of a second ticket or message. Keys are scoped per tenant and caller and kept 24 h:
`idem:http:{tenant_id}:{principal_id}:{sha256(key)}`, a HASH with `state`, `request_hash` and,
once done, `status` and `response`.

- The first request claims the key (`state = pending`, 120 s) before it runs.
- A retry while the first is still running gets 409 with Retry-After.
- The same key with a different method, path or body gets 422.
- Only successful responses are stored. When the handler raises, the claim is dropped, so a
  retry runs again and gets its own result.
- Redis down: the request runs without the check (logged), like the rate limiter (§17.2).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final

import anyio
from fastapi import Request, Response
from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.errors import Conflict, Unprocessable
from app.core.logging import get_logger

HEADER: Final = "Idempotency-Key"
REPLAYED_HEADER: Final = "Idempotent-Replayed"
TTL_S: Final = 86_400
PENDING_TTL_S: Final = 120  # longer than any create/reply transaction
KEY_PATTERN: Final = re.compile(r"[\x21-\x7e]{1,255}")  # printable ASCII, no spaces

log = get_logger(__name__)

_CLAIM = """
if redis.call('EXISTS', KEYS[1]) == 1 then
  return redis.call('HGETALL', KEYS[1])
end
redis.call('HSET', KEYS[1], 'state', 'pending', 'request_hash', ARGV[1])
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
return {}
"""


@dataclass(frozen=True)
class Stored:
    status: int
    body: bytes


class IdempotencyStore:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._claim = redis.register_script(_CLAIM)

    async def claim(self, key: str, request_hash: str) -> Stored | None:
        """None when this request now owns the key; the stored response for a retry."""
        raw = await self._claim(keys=[key], args=[request_hash, PENDING_TTL_S])
        if not raw:
            return None
        fields = {_text(raw[i]): raw[i + 1] for i in range(0, len(raw), 2)}
        if _text(fields.get("request_hash", b"")) != request_hash:
            raise Unprocessable("This Idempotency-Key was used for a different request")
        if _text(fields.get("state", b"")) != "done":
            raise Conflict("A request with this Idempotency-Key is in progress", retry_after_s=1)
        return Stored(int(_text(fields["status"])), _bytes(fields["response"]))

    async def complete(self, key: str, status: int, body: bytes) -> None:
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.hset(key, mapping={"state": "done", "status": str(status), "response": body})
            pipe.expire(key, TTL_S)
            await pipe.execute()

    async def release(self, key: str) -> None:
        await self._redis.delete(key)


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def _bytes(value: Any) -> bytes:
    return value if isinstance(value, bytes) else str(value).encode()


def redis_key(tenant_id: object, principal_id: object, key: str) -> str:
    digest = hashlib.sha256(key.encode()).hexdigest()
    return f"idem:http:{tenant_id}:{principal_id}:{digest}"


def request_hash(request: Request, payload: BaseModel | None) -> str:
    body = payload.model_dump(mode="json") if payload is not None else None
    canonical = json.dumps(
        [request.method, request.url.path, body], sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _response(status: int, body: bytes, *, replayed: bool = False) -> Response:
    headers = {REPLAYED_HEADER: "true"} if replayed else None
    return Response(body, status_code=status, media_type="application/json", headers=headers)


async def once(
    request: Request,
    *,
    tenant_id: object,
    principal_id: object,
    key: str | None,
    payload: BaseModel | None,
    run: Callable[[], Awaitable[tuple[int, BaseModel]]],
) -> Response:
    """Runs `run` at most once per Idempotency-Key and returns its (stored) JSON response."""
    if key is None:
        status, model = await run()
        return _response(status, model.model_dump_json().encode())
    if not KEY_PATTERN.fullmatch(key):
        raise Unprocessable("Idempotency-Key must be 1-255 printable ASCII characters")
    redis: Redis | None = getattr(request.app.state, "redis", None)
    store = IdempotencyStore(redis) if redis is not None else None
    slot = redis_key(tenant_id, principal_id, key)
    claimed = False
    if store is not None:
        try:
            stored = await store.claim(slot, request_hash(request, payload))
        except RedisError:
            log.warning("idempotency.unavailable", path=request.url.path)
        else:
            if stored is not None:
                return _response(stored.status, stored.body, replayed=True)
            claimed = True
    try:
        status, model = await run()
    except BaseException:
        if claimed and store is not None:
            # Shielded: a cancelled request (client gone) must still drop its claim.
            with anyio.CancelScope(shield=True):
                try:
                    await store.release(slot)
                except RedisError:
                    log.warning("idempotency.release_failed", path=request.url.path)
        raise
    body = model.model_dump_json().encode()
    if claimed and store is not None:
        # Shielded: the work has committed, so the response must be stored even if cancelled.
        with anyio.CancelScope(shield=True):
            try:
                await store.complete(slot, status, body)
            except RedisError:  # done but not stored: a retry within 120 s gets 409, later reruns
                log.warning("idempotency.store_failed", path=request.url.path)
    return _response(status, body)
