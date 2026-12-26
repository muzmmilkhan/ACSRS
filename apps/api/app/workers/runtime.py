"""Per-process runtime for the Celery workers.

Celery tasks are synchronous; the services are async. Each worker process keeps one event
loop (`asyncio.Runner`) and one set of connections, made on first use, so after the prefork
fork, and closed when the process exits. Every job gets its own asyncio deadline (§18.1).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.db.session import create_engine, session_factory
from app.services.email_outbound import EmailSender, sender_from

T = TypeVar("T")


class JobTimeout(Exception):
    """The job's own deadline passed. Not an OSError, so not retried: running a 300 s agent job
    again would repeat the same (paid) work. Socket timeouts inside a job stay TimeoutError."""


@dataclass
class Resources:
    settings: Settings
    factory: async_sessionmaker[AsyncSession]
    redis: Redis
    sender: EmailSender
    engine: AsyncEngine | None = None

    async def aclose(self) -> None:
        await self.redis.aclose()
        if self.engine is not None:
            await self.engine.dispose()


def from_settings(settings: Settings | None = None) -> Resources:
    settings = settings or get_settings()
    if settings.redis_url is None:
        raise RuntimeError("REDIS_URL is not set")
    engine = create_engine(settings)
    return Resources(
        settings=settings,
        factory=session_factory(engine),
        redis=Redis.from_url(settings.redis_url.get_secret_value()),
        sender=sender_from(settings),
        engine=engine,
    )


class Runtime:
    def __init__(self, make: Callable[[], Resources] = from_settings) -> None:
        self._make = make
        self._runner: asyncio.Runner | None = None
        self._resources: Resources | None = None

    def run(self, job: Callable[[Resources], Awaitable[T]], *, timeout_s: float | None = None) -> T:
        if self._runner is None:
            self._runner = asyncio.Runner()

        async def go() -> T:
            if self._resources is None:
                self._resources = self._make()
            deadline = asyncio.timeout(timeout_s)
            try:
                async with deadline:
                    return await job(self._resources)
            except TimeoutError as error:
                if deadline.expired():
                    raise JobTimeout(f"{timeout_s} s") from error
                raise

        return self._runner.run(go())

    def close(self) -> None:
        if self._runner is None:
            return
        if self._resources is not None:
            self._runner.run(self._resources.aclose())
            self._resources = None
        self._runner.close()
        self._runner = None


runtime = Runtime()
