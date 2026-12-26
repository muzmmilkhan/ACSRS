"""Celery app, queues and tasks (LLD §18). Start a worker with:

    celery -A app.workers worker -Q agent,notify -c 4

Delivery is at-least-once (`acks_late`, requeued if a worker dies). Retryable errors back off
exponentially, at most 5 retries; then, or on any other error, the job goes to the dead-letter
queue (§18.2), and a dead agent job hands its ticket to a person. This module is the only one
that touches Celery, which ships no type hints; the logic lives in jobs.py.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any, Final

import redis
import sqlalchemy.exc
from celery import Celery, Task, signals
from kombu.entity import Queue

from app.core.config import get_settings
from app.core.locks import LockLost
from app.core.logging import configure_logging, get_logger
from app.workers import dlq, jobs
from app.workers.queues import (
    HARD_LIMIT_GRACE_S,
    MAX_RETRIES,
    QUEUES,
    RETRY_BACKOFF_MAX_S,
    ROUTES,
    TIMEOUTS_S,
)
from app.workers.runtime import runtime

# Transient failures: the network, the database, Redis, SMTP 4xx and socket timeouts (all
# OSError), a busy lock or send claim, a lost lock. Not retried: a job's own deadline
# (JobTimeout: the same paid work again), jobs.Permanent, and bugs.
RETRYABLE: Final = (
    OSError,
    jobs.Busy,
    LockLost,
    redis.exceptions.ConnectionError,
    redis.exceptions.TimeoutError,
    sqlalchemy.exc.OperationalError,
    sqlalchemy.exc.InterfaceError,
)
# An unacked job is redelivered after this long when its whole worker dies (a dead pool child
# is requeued at once). It must exceed the longest task on this broker (agent: 300 s + grace)
# and the longest retry countdown (600 s), which waits unacked. The hour-long ingest and eval
# tasks will need their own broker database and timeout (§18.3).
VISIBILITY_TIMEOUT_S: Final = 1200

log = get_logger(__name__)


def _make_celery() -> Celery:
    settings = get_settings()
    app = Celery("acsrp")
    app.conf.update(
        broker_url=(settings.redis_url.get_secret_value() if settings.redis_url else "memory://"),
        broker_transport_options={"visibility_timeout": VISIBILITY_TIMEOUT_S},
        broker_connection_retry_on_startup=True,
        task_queues=[Queue(name) for name in QUEUES],  # type: ignore[no-untyped-call]
        task_default_queue="system",
        task_routes={name: {"queue": queue} for name, queue in ROUTES.items()},
        task_create_missing_queues=False,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        task_ignore_result=True,
        task_serializer="json",
        accept_content=["json"],
        worker_prefetch_multiplier=1,
        worker_hijack_root_logger=False,
        worker_redirect_stdouts=False,
        worker_send_task_events=False,
        enable_utc=True,
    )
    return app


celery = _make_celery()


def error_name(exc: BaseException) -> str:
    """The class (and cause) of a failure, never its text, which may hold customer data."""
    cause = exc.__cause__
    return f"{type(exc).__name__}({type(cause).__name__})" if cause else type(exc).__name__


class JobTask(Task):  # type: ignore[misc]
    """Retries, timeouts and dead-lettering shared by every task."""

    autoretry_for = RETRYABLE
    retry_backoff = True
    retry_backoff_max = RETRY_BACKOFF_MAX_S
    retry_jitter = True
    max_retries = MAX_RETRIES
    acks_late = True

    def on_retry(
        self, exc: BaseException, task_id: str, args: Any, kwargs: Any, einfo: Any
    ) -> None:
        log.warning(
            "task.retry",
            task=self.name,
            task_id=task_id,
            error=error_name(exc),
            attempt=int(getattr(self.request, "retries", 0)) + 1,
        )

    def on_failure(
        self, exc: BaseException, task_id: str, args: Any, kwargs: Any, einfo: Any
    ) -> None:
        queue = ROUTES.get(self.name, "system")
        attempts = int(getattr(self.request, "retries", 0)) + 1
        job = dlq.DeadJob(
            task=self.name,
            queue=queue,
            task_id=task_id,
            tenant_id=(kwargs or {}).get("tenant_id"),
            kwargs=dict(kwargs or {}),
            error=error_name(exc),
            attempts=attempts,
        )
        log.error(
            "task.dead_lettered",
            task=self.name,
            task_id=task_id,
            ticket_id=job.kwargs.get("ticket_id"),
            error=job.error,
            attempts=attempts,
        )
        settings = get_settings()
        try:
            client = redis.Redis.from_url(settings.redis_url.get_secret_value())  # type: ignore[union-attr]
            try:
                dlq.push_sync(client, job, max_entries=settings.dlq_max_entries)
            finally:
                client.close()
        except Exception as error:
            log.error("dlq.push_failed", task_id=task_id, error=type(error).__name__)
        if queue == "agent" and job.tenant_id and job.kwargs.get("ticket_id"):
            # A queued job, not a call: after a hard time limit this runs in the worker's
            # parent process, which must not open database connections (prefork).
            try:
                celery.send_task(
                    "ticket_fallback",
                    kwargs={
                        "tenant_id": job.tenant_id,
                        "ticket_id": str(job.kwargs["ticket_id"]),
                        "task": self.name,
                    },
                    queue=ROUTES["ticket_fallback"],
                )
            except Exception as error:
                log.error("ticket.fallback_failed", task_id=task_id, error=type(error).__name__)


def _task(name: str, body: Callable[..., Awaitable[str]]) -> Any:
    queue = ROUTES[name]
    timeout = TIMEOUTS_S[queue]

    def run(**kwargs: Any) -> str:
        return runtime.run(lambda r: body(r, **kwargs), timeout_s=timeout)

    run.__name__ = name
    run.__doc__ = body.__doc__
    return celery.task(
        name=name,
        base=JobTask,
        time_limit=timeout + HARD_LIMIT_GRACE_S,
    )(run)


run_agent = _task("run_agent", jobs.run_agent)
resume_agent = _task("resume_agent", jobs.resume_agent)
send_email = _task("send_email", jobs.send_email)  # jobs.Permanent is not retried
ticket_fallback = _task("ticket_fallback", jobs.ticket_fallback)


@signals.setup_logging.connect  # type: ignore[untyped-decorator]
def _logging(**_: Any) -> None:
    configure_logging(get_settings())  # our JSON logs and PII redaction, not Celery's
    # Celery's own retry/failure lines carry the exception text and traceback, which can hold
    # customer data (SQL parameters, addresses); JobTask logs class names instead.
    logging.getLogger("celery.app.trace").setLevel(logging.CRITICAL)


@signals.worker_process_shutdown.connect  # type: ignore[untyped-decorator]
def _close(**_: Any) -> None:
    runtime.close()
