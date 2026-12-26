"""Outbox relay (LLD §18.2): publishes committed outbox rows, then marks them published.

    python -m app.workers.relay

Runs as its own process with a login in `outbox_relay` (OUTBOX_RELAY_DATABASE_URL), the one
role that reads every tenant's rows (SELECT, and UPDATE of `published_at` only). It wakes on
`NOTIFY outbox` (migration 0010, sent when an insert commits) and polls every second as a
backstop. Rows are claimed with `FOR UPDATE SKIP LOCKED`, so replicas can run side by side.

- `queue:<name>` rows become Celery tasks (`payload.task`, with the row's tenant), with task
  id `outbox-<row id>`. A row whose task is not routed to that queue is dead-lettered.
- `ws:*` rows are published to Redis pub/sub as is.
A publish that fails stops the batch (order is kept) and is retried on the next pass; a row
published but not yet marked (crash in between) is published again: at-least-once.
"""

from __future__ import annotations

import asyncio
import json
import signal
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Final, Protocol

import asyncpg
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger
from app.workers import dlq
from app.workers.queues import TOPIC_PREFIX, Unroutable, route

CHANNEL: Final = "outbox"
RECONNECT_MAX_S: Final = 30.0

_CLAIM: Final = """
SELECT id, tenant_id, topic, payload FROM outbox
WHERE published_at IS NULL
ORDER BY id
LIMIT $1
FOR UPDATE SKIP LOCKED
"""
_MARK: Final = "UPDATE outbox SET published_at = now() WHERE id = ANY($1::bigint[])"

log = get_logger(__name__)


@dataclass(frozen=True)
class Row:
    id: int
    tenant_id: str
    topic: str
    payload: Any  # a JSON object, unless a writer got it wrong (then dead-lettered)


class TaskSender(Protocol):
    """`Celery.send_task` (kept behind a protocol: Celery has no type hints)."""

    def send_task(self, name: str, *, kwargs: dict[str, Any], queue: str, task_id: str) -> Any: ...


Publish = Callable[[Row], Awaitable[None]]


class Publisher:
    def __init__(self, sender: TaskSender, redis: Redis) -> None:
        self._sender, self._redis = sender, redis

    async def __call__(self, row: Row) -> None:
        if not isinstance(row.payload, dict):
            raise Unroutable(row.topic)
        if row.topic.startswith(TOPIC_PREFIX):
            payload = dict(row.payload)
            task = payload.pop("task", None)
            queue = route(row.topic, task)
            kwargs = {**payload, "tenant_id": row.tenant_id}
            # The broker client blocks; keep the event loop (and LISTEN) responsive.
            await asyncio.to_thread(
                self._sender.send_task,
                str(task),
                kwargs=kwargs,
                queue=queue,
                task_id=f"outbox-{row.id}",
            )
        elif row.topic.startswith("ws:"):
            await self._redis.publish(row.topic, json.dumps(row.payload))
        else:
            raise Unroutable(row.topic)


class OutboxRelay:
    def __init__(
        self,
        dsn: str,
        publish: Publish,
        redis: Redis,
        *,
        batch: int = 100,
        poll_s: float = 1.0,
        dlq_max_entries: int = 10_000,
    ) -> None:
        self._dsn, self._publish, self._redis = dsn, publish, redis
        self._batch, self._poll_s, self._dlq_max = batch, poll_s, dlq_max_entries
        self._wake = asyncio.Event()

    async def drain_once(self, conn: asyncpg.Connection) -> int:
        """Publishes up to one batch; returns how many rows were marked published."""
        done: list[int] = []
        async with conn.transaction():
            for record in await conn.fetch(_CLAIM, self._batch):
                payload = record["payload"]
                row = Row(
                    id=record["id"],
                    tenant_id=str(record["tenant_id"]),
                    topic=record["topic"],
                    payload=json.loads(payload) if isinstance(payload, str) else payload,
                )
                try:
                    await self._publish(row)
                except Unroutable:
                    try:
                        await self._dead_letter(row)
                    except Exception as error:  # Redis down: retry the row next pass
                        log.warning("outbox.dlq_failed", row_id=row.id, error=type(error).__name__)
                        break
                except Exception as error:
                    log.warning("outbox.publish_failed", row_id=row.id, error=type(error).__name__)
                    break
                done.append(row.id)
            if done:
                await conn.execute(_MARK, done)
        return len(done)

    async def _dead_letter(self, row: Row) -> None:
        payload = row.payload if isinstance(row.payload, dict) else {}
        job = dlq.DeadJob(
            task=str(payload.get("task")),
            queue=row.topic,
            task_id=f"outbox-{row.id}",
            tenant_id=row.tenant_id,
            kwargs={k: v for k, v in payload.items() if k != "task"},
            error="Unroutable",
            attempts=0,
        )
        await dlq.push(self._redis, job, max_entries=self._dlq_max)
        log.error("outbox.unroutable", row_id=row.id, topic=row.topic, task=job.task)

    async def run(self, stop: asyncio.Event) -> None:
        delay = 1.0
        while not stop.is_set():
            try:
                await self._serve(stop)
            except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError, RedisError) as error:
                log.warning("outbox.relay_disconnected", error=type(error).__name__)
                await _sleep_or_stop(stop, delay)
                delay = min(delay * 2, RECONNECT_MAX_S)
            else:
                delay = 1.0

    async def _serve(self, stop: asyncio.Event) -> None:
        conn = await asyncpg.connect(self._dsn)
        try:
            await conn.add_listener(CHANNEL, lambda *_: self._wake.set())
            log.info("outbox.relay_started")
            while not stop.is_set():
                self._wake.clear()  # before draining, so a NOTIFY during it is not lost
                if await self.drain_once(conn) >= self._batch:
                    continue  # more waiting
                waker = asyncio.create_task(self._wake.wait())
                stopper = asyncio.create_task(stop.wait())
                await asyncio.wait(
                    {waker, stopper}, timeout=self._poll_s, return_when=asyncio.FIRST_COMPLETED
                )
                waker.cancel()
                stopper.cancel()
        finally:
            await conn.close()


async def _sleep_or_stop(stop: asyncio.Event, delay: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=delay)
    except TimeoutError:
        pass


def plain_dsn(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def serve(settings: Settings) -> None:
    if settings.outbox_relay_database_url is None or settings.redis_url is None:
        raise SystemExit("Set OUTBOX_RELAY_DATABASE_URL (a login in outbox_relay) and REDIS_URL")
    from app.workers.celery_app import celery  # the broker settings

    redis = Redis.from_url(settings.redis_url.get_secret_value())
    relay = OutboxRelay(
        plain_dsn(settings.outbox_relay_database_url.get_secret_value()),
        Publisher(celery, redis),
        redis,
        batch=settings.outbox_relay_batch,
        poll_s=settings.outbox_relay_poll_s,
        dlq_max_entries=settings.dlq_max_entries,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    try:
        await relay.run(stop)
    finally:
        await redis.aclose()
        log.info("outbox.relay_stopped")


def main() -> None:
    settings = get_settings()
    configure_logging(settings)
    asyncio.run(serve(settings))


if __name__ == "__main__":
    main()
