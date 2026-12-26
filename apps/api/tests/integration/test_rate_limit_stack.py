"""The rate-limit Lua script on the local Redis (LLD §17.2).

Run from apps/api with the stack up:
  export REDIS_URL=redis://:<REDIS_PASSWORD>@localhost:6379/0
  uv run pytest -m integration tests/integration/test_rate_limit_stack.py
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
import redis.asyncio as aioredis

from app.core.rate_limit import Limit, RateLimiter

REDIS_URL = os.environ.get("REDIS_URL")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not REDIS_URL, reason="REDIS_URL must point at the local Redis"),
]


def test_sliding_window_and_concurrency_on_real_redis() -> None:
    async def go() -> tuple[list[bool], list[bool], int]:
        assert REDIS_URL
        client = aioredis.from_url(REDIS_URL)
        limiter = RateLimiter(client)
        limit = Limit("itest", 5, window_s=2)
        subject = uuid.uuid4().hex
        try:
            # 20 at once: exactly 5 get through, the script is atomic.
            burst = await asyncio.gather(*(limiter.hit(limit, subject) for _ in range(20)))
            ttl = await client.pttl(limit.key(subject))
            await asyncio.sleep(2.1)
            after = [await limiter.hit(limit, subject) for _ in range(6)]
            return [d.allowed for d in burst if d], [d.allowed for d in after if d], ttl
        finally:
            await client.delete(limit.key(subject))
            await client.aclose()

    burst, after, ttl = asyncio.run(go())
    assert len(burst) == 20 and sum(burst) == 5
    assert 0 < ttl <= 2000
    assert after == [True] * 5 + [False]  # the window slid
