"""Queues and task routes (LLD §18.1).

Outbox rows name a queue as their topic (`queue:agent`) and a task in their payload
(`{"task": "run_agent", ...}`). Only the tasks listed here may be published, each to its own
queue; anything else is dead-lettered by the relay.
"""

from __future__ import annotations

from typing import Final

QUEUES: Final = ("agent", "ingest", "learn", "notify", "eval", "system")
TOPIC_PREFIX: Final = "queue:"

# Task name -> queue. Tasks are added here as they are built (P1-24 graph, P1-29 escalation...).
ROUTES: Final = {
    "run_agent": "agent",
    "resume_agent": "agent",
    "send_email": "notify",
    "ticket_fallback": "system",
}

# §18.1 timeouts, seconds. The job enforces its own limit (asyncio); Celery's hard limit is a
# backstop for code that blocks the event loop.
TIMEOUTS_S: Final = {"agent": 300, "notify": 30, "system": 60}
HARD_LIMIT_GRACE_S: Final = 30

MAX_RETRIES: Final = 5
RETRY_BACKOFF_MAX_S: Final = 600


class Unroutable(Exception):
    """An outbox row whose topic or task is not in ROUTES."""


def route(topic: str, task: object) -> str:
    """The Celery queue for an outbox `queue:*` row; Unroutable if topic and task disagree."""
    queue = topic.removeprefix(TOPIC_PREFIX)
    if not isinstance(task, str) or ROUTES.get(task) != queue:
        raise Unroutable(f"{topic} / {task!r}")
    return queue
