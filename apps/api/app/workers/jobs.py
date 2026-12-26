"""Job bodies (LLD §18.1), async and free of Celery so they can be tested directly.

`app/workers/celery_app.py` wraps each one in a task. Jobs take string ids (JSON from the
outbox) and are idempotent: they can run twice (at-least-once delivery, `acks_late`).
"""

from __future__ import annotations

import smtplib
import uuid
from typing import Any, Final

from app.core.locks import TicketLock
from app.core.logging import get_logger
from app.db.models import Ticket
from app.db.tenant import tenant_session
from app.services import email_outbound, tickets
from app.workers.runtime import Resources

# Statuses in which a queued run may start. `awaiting_approval` waits for resume_agent;
# escalated, human-handled and closed tickets belong to people.
AI_RUNNABLE: Final = frozenset({"new", "ai_processing", "awaiting_customer"})

log = get_logger(__name__)


class Permanent(Exception):
    """Retrying cannot help: the job goes straight to the dead-letter queue."""


class Busy(Exception):
    """Another worker holds what this job needs (ticket lock, send claim): retry later."""


# A send claim outlives the notify job (30 s deadline + 30 s hard-limit grace).
SEND_CLAIM_TTL_S: Final = 90


async def _load(r: Resources, tenant_id: uuid.UUID, ticket_id: uuid.UUID) -> Ticket | None:
    async with tenant_session(r.factory, tenant_id) as db, db.begin():
        return await db.get(Ticket, ticket_id)


async def run_agent(
    r: Resources, tenant_id: str, ticket_id: str, trigger: str = "new_message"
) -> str:
    """Starts the agent graph for a ticket (P1-24 builds the graph; until then: checks only)."""
    tenant, tid = uuid.UUID(tenant_id), uuid.UUID(ticket_id)
    async with TicketLock(r.redis, tid) as lock:
        if not lock.acquired:
            # A run is active: it reads unconsumed messages at each step and queues a
            # follow-up run for any left at its end (§18.2).
            log.info("agent.busy", ticket_id=ticket_id, trigger=trigger)
            return "busy"
        ticket = await _load(r, tenant, tid)
        if ticket is None:
            return "missing"
        if ticket.mode == "human" or ticket.status not in AI_RUNNABLE:
            log.info("agent.skipped", ticket_id=ticket_id, status=ticket.status, mode=ticket.mode)
            return "skipped"
        lock.ensure()
        log.info("agent.graph_pending", ticket_id=ticket_id, trigger=trigger)  # P1-24
        return "pending"


async def resume_agent(
    r: Resources, tenant_id: str, ticket_id: str, interrupt_id: str, decision: dict[str, Any]
) -> str:
    """Resumes an interrupted run after its approvals are decided (§8.4; graph in P1-24)."""
    tenant, tid = uuid.UUID(tenant_id), uuid.UUID(ticket_id)
    async with TicketLock(r.redis, tid) as lock:
        if not lock.acquired:
            raise Busy("ticket lock")  # retried with backoff, never dropped
        ticket = await _load(r, tenant, tid)
        if ticket is None:
            return "missing"
        if ticket.mode == "human" or ticket.status != "awaiting_approval":
            log.info("agent.resume_skipped", ticket_id=ticket_id, status=ticket.status)
            return "skipped"
        lock.ensure()
        log.info("agent.resume_pending", ticket_id=ticket_id, interrupt_id=interrupt_id)
        return "pending"


def sent_key(tenant_id: str, email_message_id: str) -> str:
    return f"notify:sent:{tenant_id}:{email_message_id}"


async def send_email(
    r: Resources, tenant_id: str, ticket_id: str, message_id: str, email_message_id: str
) -> str:
    """Delivers one queued email reply (P1-12), at most once per reply Message-ID.

    A claim (`SET NX`, "sending") is taken before sending and becomes "sent" after, so a
    redelivered or concurrent copy of the job does not send again. Left: a crash after the
    server accepted the message but before the claim turns "sent" (the claim expires and the
    retry sends again), which only the provider's own dedup could close.
    """
    key = sent_key(tenant_id, email_message_id)
    if not await r.redis.set(key, "sending", nx=True, ex=SEND_CLAIM_TTL_S):
        if await r.redis.get(key) == b"sent":
            return "already_sent"
        raise Busy("send claim")
    payload = {
        "ticket_id": ticket_id,
        "message_id": message_id,
        "email_message_id": email_message_id,
    }
    try:
        sent = await email_outbound.deliver(r.factory, uuid.UUID(tenant_id), payload, r.sender)
    except smtplib.SMTPRecipientsRefused as error:
        await r.redis.delete(key)
        raise Permanent("SMTPRecipientsRefused") from error
    except smtplib.SMTPResponseException as error:
        await r.redis.delete(key)
        if error.smtp_code >= 500:  # 5xx: the server refused it for good
            raise Permanent(type(error).__name__) from error
        raise  # 4xx: try again later
    except Exception:
        await r.redis.delete(key)  # not sent: let the retry claim it
        raise
    if not sent:
        await r.redis.delete(key)
        return "skipped"
    await r.redis.set(key, "sent", ex=r.settings.email_sent_ttl_s)
    return "sent"


async def ticket_fallback(r: Resources, tenant_id: str, ticket_id: str, task: str) -> str:
    """An agent job was dead-lettered: hand its ticket to people (§18.3)."""
    async with tenant_session(r.factory, uuid.UUID(tenant_id)) as db:
        moved = await tickets.fall_back_to_human(db, uuid.UUID(ticket_id), reason=f"{task}_failed")
    return "escalated" if moved else "unchanged"
