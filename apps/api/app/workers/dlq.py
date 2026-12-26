"""Dead-letter queue (LLD §5 `queue:dlq`, §18.2).

A job that failed for good (retries used up, a permanent error, or an outbox row nobody can
route) is kept here for a person: `python -m app.cli dlq list|requeue`. Entries carry ids and
the error class only, never message bodies or exception text (PII).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

from redis import Redis as SyncRedis
from redis.asyncio import Redis

DLQ_KEY: Final = "queue:dlq"


@dataclass(frozen=True)
class DeadJob:
    task: str
    queue: str
    task_id: str
    tenant_id: str | None
    kwargs: Mapping[str, Any]
    error: str  # exception class name only
    attempts: int
    failed_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def dumps(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, default=str)

    @classmethod
    def loads(cls, raw: str | bytes) -> DeadJob:
        return cls(**json.loads(raw))


async def push(redis: Redis, job: DeadJob, *, max_entries: int) -> None:
    async with redis.pipeline(transaction=True) as pipe:
        pipe.lpush(DLQ_KEY, job.dumps())
        pipe.ltrim(DLQ_KEY, 0, max_entries - 1)
        await pipe.execute()


def push_sync(redis: SyncRedis, job: DeadJob, *, max_entries: int) -> None:
    with redis.pipeline(transaction=True) as pipe:
        pipe.lpush(DLQ_KEY, job.dumps())
        pipe.ltrim(DLQ_KEY, 0, max_entries - 1)
        pipe.execute()


def entries(redis: SyncRedis, limit: int) -> list[tuple[str, DeadJob]]:
    """Newest first, with the raw value (needed to remove exactly that entry)."""
    raws: list[bytes] = redis.lrange(DLQ_KEY, 0, limit - 1)  # type: ignore[assignment]
    return [(raw.decode(), DeadJob.loads(raw)) for raw in raws]


def remove(redis: SyncRedis, raw: str) -> bool:
    return bool(redis.lrem(DLQ_KEY, 1, raw))
