"""Workers: ticket lock, routing, DLQ, relay publisher, Celery wiring and job bodies (LLD §18)."""

from __future__ import annotations

import argparse
import asyncio
import json
import smtplib
import uuid
from types import SimpleNamespace
from typing import Any

import fakeredis
import pytest

from app.cli import run_dlq
from app.core.config import Settings
from app.core.locks import LockLost, TicketLock, lock_key
from app.workers import celery, celery_app, dlq, jobs
from app.workers.queues import ROUTES, Unroutable, route
from app.workers.relay import Publisher, Row
from app.workers.runtime import JobTimeout, Resources, Runtime

TENANT, TICKET = str(uuid.uuid4()), uuid.uuid4()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# ---------------------------------------------------------------- lock


@pytest.mark.anyio
async def test_one_holder_at_a_time_and_release_only_by_the_owner() -> None:
    redis = fakeredis.FakeAsyncRedis()
    async with TicketLock(redis, TICKET) as first:
        assert first.acquired
        first.ensure()
        async with TicketLock(redis, TICKET) as second:
            assert not second.acquired
            with pytest.raises(LockLost):
                second.ensure()
        assert await redis.exists(lock_key(TICKET))  # the loser did not delete it
    assert not await redis.exists(lock_key(TICKET))


@pytest.mark.anyio
async def test_heartbeat_keeps_the_lock_and_notices_a_new_owner() -> None:
    redis = fakeredis.FakeAsyncRedis()
    async with TicketLock(redis, TICKET, ttl_ms=300, renew_every_s=0.05) as lock:
        await asyncio.sleep(0.5)  # longer than the TTL: only renewals keep it
        lock.ensure()
        await redis.set(lock_key(TICKET), "someone-else")
        await asyncio.sleep(0.15)
        assert lock.lost
        with pytest.raises(LockLost):
            lock.ensure()
    assert await redis.get(lock_key(TICKET)) == b"someone-else"  # not released by us


# ---------------------------------------------------------------- routing and DLQ


def test_only_known_tasks_route_to_their_own_queue() -> None:
    assert route("queue:agent", "run_agent") == "agent"
    assert route("queue:notify", "send_email") == "notify"
    for topic, task in [("queue:notify", "run_agent"), ("queue:agent", "rm_rf"), ("queue:x", None)]:
        with pytest.raises(Unroutable):
            route(topic, task)


def test_dlq_keeps_the_newest_entries() -> None:
    client = fakeredis.FakeRedis()
    for n in range(5):
        job = dlq.DeadJob("send_email", "notify", f"t{n}", TENANT, {"n": n}, "OSError", 6)
        dlq.push_sync(client, job, max_entries=3)
    kept = [job.task_id for _, job in dlq.entries(client, 10)]
    assert kept == ["t4", "t3", "t2"]
    raw, job = dlq.entries(client, 1)[0]
    assert dlq.DeadJob.loads(raw) == job and dlq.remove(client, raw)
    assert len(dlq.entries(client, 10)) == 2


# ---------------------------------------------------------------- relay publisher


class FakeSender:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send_task(self, name: str, **options: Any) -> None:
        self.sent.append({"name": name, **options})


@pytest.mark.anyio
async def test_publisher_sends_tasks_with_the_row_tenant_and_publishes_ws_events() -> None:
    sender, redis = FakeSender(), fakeredis.FakeAsyncRedis()
    publish = Publisher(sender, redis)
    payload = {"task": "run_agent", "ticket_id": str(TICKET), "trigger": "new_message"}
    await publish(Row(7, TENANT, "queue:agent", payload))
    assert sender.sent == [
        {
            "name": "run_agent",
            "kwargs": {"ticket_id": str(TICKET), "trigger": "new_message", "tenant_id": TENANT},
            "queue": "agent",
            "task_id": "outbox-7",
        }
    ]
    pubsub = redis.pubsub()
    await pubsub.subscribe("ws:tenant:x:events")
    await pubsub.get_message(timeout=1)
    await publish(Row(8, TENANT, "ws:tenant:x:events", {"type": "escalated"}))
    message = await pubsub.get_message(timeout=1)
    assert message and json.loads(message["data"]) == {"type": "escalated"}
    # The payload cannot pick another tenant, a queue, or an unknown topic.
    await publish(Row(9, TENANT, "queue:agent", {**payload, "tenant_id": "other"}))
    assert sender.sent[-1]["kwargs"]["tenant_id"] == TENANT
    for row in (
        Row(10, TENANT, "queue:agent", {"task": "send_email"}),
        Row(11, TENANT, "x", {}),
        Row(12, TENANT, "queue:agent", ["run_agent"]),  # not an object
    ):
        with pytest.raises(Unroutable):
            await publish(row)


# ---------------------------------------------------------------- Celery wiring


def test_celery_is_configured_for_at_least_once_delivery() -> None:
    conf = celery.conf
    assert conf.task_acks_late and conf.task_reject_on_worker_lost
    assert conf.worker_prefetch_multiplier == 1 and conf.task_ignore_result
    assert conf.accept_content == ["json"]
    assert {q.name for q in conf.task_queues} == {
        "agent",
        "ingest",
        "learn",
        "notify",
        "eval",
        "system",
    }
    for name, queue in ROUTES.items():
        task = celery.tasks[name]
        assert conf.task_routes[name] == {"queue": queue}
        assert task.max_retries == 5 and task.retry_backoff and task.acks_late
        assert OSError in task.autoretry_for and jobs.Permanent not in task.autoretry_for
    assert celery.tasks["run_agent"].time_limit == 330  # 300 s job deadline + grace
    assert celery.tasks["send_email"].time_limit == 60
    assert conf.broker_transport_options["visibility_timeout"] > 330 + 600  # + max countdown
    assert jobs.Busy in celery.tasks["resume_agent"].autoretry_for
    assert JobTimeout not in celery.tasks["run_agent"].autoretry_for
    assert not issubclass(JobTimeout, celery.tasks["run_agent"].autoretry_for)


def test_error_names_carry_no_message_text() -> None:
    try:
        try:
            raise OSError("550 jane@example.com unknown")
        except OSError as cause:
            raise jobs.Permanent("ignored text") from cause
    except jobs.Permanent as error:
        assert celery_app.error_name(error) == "Permanent(OSError)"
    assert celery_app.error_name(ValueError("x")) == "ValueError"


def failure_env(monkeypatch: pytest.MonkeyPatch) -> tuple[fakeredis.FakeRedis, list[Any]]:
    client = fakeredis.FakeRedis()
    handed: list[Any] = []
    settings = Settings(app_env="test", redis_url="redis://fake")
    monkeypatch.setattr(celery_app, "get_settings", lambda: settings)
    monkeypatch.setattr(celery_app.redis.Redis, "from_url", lambda *_a, **_k: client)
    monkeypatch.setattr(
        celery_app.celery, "send_task", lambda name, **options: handed.append((name, options))
    )
    monkeypatch.setattr(fakeredis.FakeRedis, "close", lambda self: None)
    return client, handed


def test_a_dead_agent_job_is_dead_lettered_and_handed_to_a_person(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, handed = failure_env(monkeypatch)
    kwargs = {"tenant_id": TENANT, "ticket_id": str(TICKET), "trigger": "new_message"}
    celery.tasks["run_agent"].on_failure(OSError("db down"), "outbox-1", (), kwargs, None)
    ((_, job),) = dlq.entries(client, 10)
    assert (job.task, job.queue, job.task_id, job.tenant_id) == (
        "run_agent",
        "agent",
        "outbox-1",
        TENANT,
    )
    assert job.kwargs == kwargs and job.error == "OSError" and job.attempts == 1
    # Queued, not run here: after a hard time limit this is the worker's parent process.
    assert handed == [
        (
            "ticket_fallback",
            {
                "kwargs": {"tenant_id": TENANT, "ticket_id": str(TICKET), "task": "run_agent"},
                "queue": "system",
            },
        )
    ]

    kwargs = {
        "tenant_id": TENANT,
        "ticket_id": str(TICKET),
        "message_id": "m",
        "email_message_id": "e",
    }
    celery.tasks["send_email"].on_failure(jobs.Permanent("x"), "outbox-2", (), kwargs, None)
    assert len(dlq.entries(client, 10)) == 2 and len(handed) == 1  # notify: no fallback


# ---------------------------------------------------------------- jobs


def resources(redis: Any, settings: Settings | None = None) -> Resources:
    return Resources(
        settings=settings or Settings(app_env="test"),
        factory=None,  # type: ignore[arg-type]  # not reached in these tests
        redis=redis,
        sender=SimpleNamespace(),  # type: ignore[arg-type]
    )


@pytest.mark.anyio
async def test_run_agent_leaves_a_ticket_to_the_run_holding_its_lock() -> None:
    redis = fakeredis.FakeAsyncRedis()
    await redis.set(lock_key(TICKET), "other-run")
    assert await jobs.run_agent(resources(redis), TENANT, str(TICKET)) == "busy"
    with pytest.raises(jobs.Busy):  # a resume must not be lost: retried later
        await jobs.resume_agent(resources(redis), TENANT, str(TICKET), "i1", {})


@pytest.mark.anyio
async def test_send_email_sends_once_and_sorts_smtp_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = fakeredis.FakeAsyncRedis()
    calls: list[dict[str, Any]] = []
    outcome: list[Any] = [True]

    async def deliver(_f: Any, tenant: uuid.UUID, payload: dict[str, Any], _s: Any) -> bool:
        calls.append(payload)
        result = outcome[0]
        if isinstance(result, Exception):
            raise result
        return bool(result)

    monkeypatch.setattr(jobs.email_outbound, "deliver", deliver)
    args = (TENANT, str(TICKET), str(uuid.uuid4()))
    assert await jobs.send_email(resources(redis), *args, "r1@x") == "sent"
    assert await jobs.send_email(resources(redis), *args, "r1@x") == "already_sent"
    assert len(calls) == 1 and await redis.ttl(jobs.sent_key(TENANT, "r1@x")) > 86_400
    await redis.set(jobs.sent_key(TENANT, "r0@x"), "sending")  # another worker is on it
    with pytest.raises(jobs.Busy):
        await jobs.send_email(resources(redis), *args, "r0@x")
    other_tenant = (str(uuid.uuid4()), *args[1:])
    assert await jobs.send_email(resources(redis), *other_tenant, "r1@x") == "sent"

    outcome[0] = False
    assert await jobs.send_email(resources(redis), *args, "r2@x") == "skipped"
    outcome[0] = smtplib.SMTPRecipientsRefused({})
    with pytest.raises(jobs.Permanent):
        await jobs.send_email(resources(redis), *args, "r3@x")
    outcome[0] = smtplib.SMTPDataError(554, b"rejected")
    with pytest.raises(jobs.Permanent):
        await jobs.send_email(resources(redis), *args, "r4@x")
    outcome[0] = smtplib.SMTPDataError(451, b"try later")
    with pytest.raises(smtplib.SMTPDataError):  # 4xx: retried (an OSError)
        await jobs.send_email(resources(redis), *args, "r5@x")
    outcome[0] = ConnectionResetError()
    with pytest.raises(ConnectionResetError):
        await jobs.send_email(resources(redis), *args, "r6@x")
    # Not sent: the claims are released, so a retry can send.
    unsent = [jobs.sent_key(TENANT, f"r{n}@x") for n in (2, 3, 4, 5, 6)]
    assert not await redis.exists(*unsent)


def test_runtime_keeps_one_loop_and_enforces_the_deadline() -> None:
    made: list[Resources] = []

    def make() -> Resources:
        made.append(resources(fakeredis.FakeAsyncRedis()))
        return made[-1]

    rt = Runtime(make)

    async def loop_id(_: Resources) -> int:
        return id(asyncio.get_running_loop())

    assert rt.run(loop_id) == rt.run(loop_id) and len(made) == 1
    with pytest.raises(JobTimeout):
        rt.run(lambda _: asyncio.sleep(5), timeout_s=0.05)

    async def socket_timeout(_: Resources) -> None:
        raise TimeoutError  # inside the job: still a (retryable) TimeoutError

    with pytest.raises(TimeoutError):
        rt.run(socket_timeout, timeout_s=5)
    rt.close()


# ---------------------------------------------------------------- CLI


def test_dlq_cli_lists_and_requeues(capsys: pytest.CaptureFixture[str]) -> None:
    client, sender = fakeredis.FakeRedis(), FakeSender()
    for task_id, task in [("a", "send_email"), ("b", "gone_task")]:
        job = dlq.DeadJob(task, "notify", task_id, TENANT, {"tenant_id": TENANT}, "OSError", 6)
        dlq.push_sync(client, job, max_entries=10)

    def cli(**kw: Any) -> int:
        args = argparse.Namespace(
            **{"action": "requeue", "limit": 50, "task_id": None, "all": False, **kw}
        )
        return run_dlq(args, client, sender)

    assert cli(action="list") == 0
    assert [json.loads(line)["task_id"] for line in capsys.readouterr().out.splitlines()] == [
        "b",
        "a",
    ]
    assert cli() == 2  # neither --task-id nor --all
    assert cli(task_id="a") == 0
    assert sender.sent == [
        {"name": "send_email", "kwargs": {"tenant_id": TENANT}, "queue": "notify"}
    ]
    assert cli(task_id="a") == 1  # already requeued
    assert cli(all=True) == 0  # the unknown task stays
    assert [job.task_id for _, job in dlq.entries(client, 10)] == ["b"]
