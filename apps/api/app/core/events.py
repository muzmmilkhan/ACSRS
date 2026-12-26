"""Real-time events over Redis pub/sub (LLD §5, §19).

`ws:ticket:{ticket_id}` carries a ticket's events (`status`, `token`, `message.completed`,
`approval.pending`, `escalated`) to the WebSocket endpoints, which decide what each client may
see. `ws:session:{sid}` is internal: it tells a widget connection that its session moved to
another ticket (its first message, or a follow-up of a closed ticket).

Pub/sub delivers only to clients connected at that moment, so publishing is best effort: a
Redis error is logged, never raised, and clients catch up from the message history.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Final

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.logging import get_logger

log = get_logger(__name__)

SESSION_TICKET: Final = "session.ticket"


def ticket_channel(ticket_id: uuid.UUID | str) -> str:
    return f"ws:ticket:{ticket_id}"


def session_channel(sid: str) -> str:
    return f"ws:session:{sid}"


async def publish(redis: Redis | None, channel: str, event: str, data: dict[str, Any]) -> None:
    if redis is None:
        return
    payload = json.dumps({"event": event, "data": data}, separators=(",", ":"), default=str)
    try:
        await redis.publish(channel, payload)
    except RedisError as exc:
        log.warning("events.publish_failed", event=event, error_type=type(exc).__name__)
