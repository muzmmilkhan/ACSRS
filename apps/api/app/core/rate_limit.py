"""Redis sliding-window-log rate limiter (LLD §17.2, FR-ADM-03).

Each limited subject has a ZSET `rl:{scope}:{id}:{window}` of request timestamps. The Lua script
drops entries older than the window, refuses when the count has reached the limit (returning the
oldest entry, so Retry-After is exact) and otherwise records the request. `peek` checks without
recording; `forget` removes a recorded request (an attempt that turned out to be legitimate).
Time comes from the Redis server, so instances with skewed clocks share one timeline.

Fail open: if Redis cannot be reached the request is allowed and a warning logged. Token checks
already fail closed on Redis, and the edge WAF limits as well (HLD §12).
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from typing import Any, Final

from redis.asyncio import Redis

from app.core.errors import RateLimited
from app.core.logging import get_logger

log = get_logger(__name__)

STATE_KEY: Final = "rate_limit"  # request.state entry read by the middleware for headers

_SCRIPT: Final = """
-- KEYS[1]=key  ARGV: now_ms ('' = Redis TIME), window_ms, limit, member, record (1|0)
local now
if ARGV[1] == '' then
  local t = redis.call('TIME')
  now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
else
  now = tonumber(ARGV[1])
end
local window, limit = tonumber(ARGV[2]), tonumber(ARGV[3])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
local count = redis.call('ZCARD', KEYS[1])
if count >= limit then
  local oldest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  return {0, count, oldest[2] or tostring(now), tostring(now)}
end
if ARGV[5] == '1' then
  redis.call('ZADD', KEYS[1], now, ARGV[4])
  redis.call('PEXPIRE', KEYS[1], window)
  count = count + 1
end
return {1, count, '0', tostring(now)}
"""


@dataclass(frozen=True)
class Limit:
    scope: str  # user, api_key, auth_ip, auth_fail_ip, ...
    limit: int
    window_s: int = 60

    def key(self, subject: str) -> str:
        return f"rl:{self.scope}:{subject}:{self.window_s}s"


@dataclass(frozen=True)
class Decision:
    allowed: bool
    limit: int
    remaining: int
    retry_after_s: int  # 0 when allowed
    member: str = ""  # the recorded entry, for forget()

    def headers(self) -> dict[str, str]:
        h = {"X-RateLimit-Limit": str(self.limit), "X-RateLimit-Remaining": str(self.remaining)}
        if not self.allowed:
            h["Retry-After"] = str(self.retry_after_s)
        return h


class RateLimiter:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._script: Any = redis.register_script(_SCRIPT)

    async def hit(self, limit: Limit, subject: str, now_ms: int | None = None) -> Decision | None:
        """Records a request. None if Redis is unavailable (fail open)."""
        return await self._run(limit, subject, now_ms, record=True)

    async def peek(self, limit: Limit, subject: str, now_ms: int | None = None) -> Decision | None:
        """Whether a request would be allowed, without recording one."""
        return await self._run(limit, subject, now_ms, record=False)

    async def _run(
        self, limit: Limit, subject: str, now_ms: int | None, *, record: bool
    ) -> Decision | None:
        window_ms = limit.window_s * 1000
        member = uuid.uuid4().hex
        try:
            allowed, count, oldest, now = await self._script(
                keys=[limit.key(subject)],
                args=[
                    "" if now_ms is None else now_ms,
                    window_ms,
                    limit.limit,
                    member,
                    "1" if record else "0",
                ],
            )
        except Exception as exc:
            log.warning("rate_limit.unavailable", scope=limit.scope, error_type=type(exc).__name__)
            return None
        count = int(count)
        if allowed:
            return Decision(True, limit.limit, max(limit.limit - count, 0), 0, member)
        retry_ms = float(oldest) + window_ms - float(now)
        return Decision(False, limit.limit, 0, max(1, math.ceil(retry_ms / 1000)))

    async def forget(self, limit: Limit, subject: str, member: str) -> None:
        try:
            await self._redis.zrem(limit.key(subject), member)
        except Exception as exc:
            log.warning("rate_limit.unavailable", scope=limit.scope, error_type=type(exc).__name__)


def remember(state: Any, decision: Decision) -> None:
    """Keeps the most restrictive allowed decision of a request, for the response headers."""
    current: Decision | None = getattr(state, STATE_KEY, None)
    if current is None or decision.remaining < current.remaining:
        setattr(state, STATE_KEY, decision)


def refuse(decision: Decision, detail: str) -> RateLimited:
    return RateLimited(detail, retry_after_s=decision.retry_after_s, headers=decision.headers())
