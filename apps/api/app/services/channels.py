"""Channel ingestion: every channel's inbound message becomes a Ticket + Message (FR-INT-04).

The chat widget (P1-11), the email webhook (P1-12) and POST /tickets (P1-10) hand an
InboundMessage to `ingest`, which finds the ticket it belongs to or opens one:

1. `ticket_id` given (a widget session's ticket): add to it. The caller must have checked
   that the sender may write to that ticket; `expect_customer` makes ingest check it too.
2. `external_ref` given (an email thread id, an external system's ticket id): add to the newest
   ticket of that thread on this channel.
3. Otherwise: a new ticket.

A closed ticket is never reopened. Its follow-up is a new ticket with `follows_ticket_id`
pointing at it, keeping its subject, external_ref and (unless the message names one)
customer. Later messages addressed to the closed ticket (by id or thread) follow that link to
the follow-up, so one conversation stays on one ticket. The closed ticket's row lock
(FOR UPDATE) makes two concurrent messages open one follow-up, not two.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.db.models import Message, Ticket
from app.services import tickets
from app.services.tickets import Channel, CustomerRef, NewMessage, NewTicket

MAX_BODY: Final = 100_000  # characters; longer bodies are cut by the channel adapter
MAX_FOLLOW: Final = 20  # follow-up links walked from a closed ticket before opening another


class InvalidInbound(ValueError):
    pass


@dataclass(frozen=True)
class InboundMessage:
    channel: Channel
    body: str
    customer: CustomerRef | None = None
    subject: str | None = None
    external_ref: str | None = None
    ticket_id: uuid.UUID | None = None
    attachments: Sequence[Mapping[str, Any]] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)
    language: str | None = None
    # With ticket_id: the customer the caller authenticated. A ticket of another customer is
    # reported as not found.
    expect_customer: uuid.UUID | None = None


@dataclass(frozen=True)
class Ingested:
    ticket: Ticket
    message: Message
    created: bool
    run_queued: bool


def _validate(inbound: InboundMessage) -> None:
    if not inbound.body.strip() and not inbound.attachments:
        raise InvalidInbound("a message needs a body or an attachment")
    if "\x00" in inbound.body:
        raise InvalidInbound("body contains a NUL character")
    if len(inbound.body) > MAX_BODY:
        raise InvalidInbound(f"body is longer than {MAX_BODY} characters")
    if inbound.external_ref is not None and not inbound.external_ref.strip():
        raise InvalidInbound("external_ref is blank")


async def ingest(db: AsyncSession, tenant_id: uuid.UUID, inbound: InboundMessage) -> Ingested:
    """Adds the customer's message to its ticket, or opens one, in one transaction."""
    _validate(inbound)
    async with db.begin():
        return await ingest_in_tx(db, tenant_id, inbound)


async def ingest_in_tx(db: AsyncSession, tenant_id: uuid.UUID, inbound: InboundMessage) -> Ingested:
    """`ingest` inside the caller's transaction (the email channel adds its dedup to it)."""
    _validate(inbound)
    message = NewMessage(
        sender_type="customer",
        body=inbound.body,
        attachments=inbound.attachments,
        metadata=inbound.metadata,
    )
    existing = await _existing(db, tenant_id, inbound)
    if existing is not None and existing.status != "closed":
        added, queued = await tickets.add_in_tx(db, existing, message, None)
        await tickets.reload(db, existing, added)
        return Ingested(existing, added, created=False, run_queued=queued)
    new = NewTicket(
        channel=inbound.channel,
        first_message=message,
        customer=inbound.customer,
        subject=inbound.subject or (existing.subject if existing else None),
        external_ref=inbound.external_ref or (existing.external_ref if existing else None),
        language=inbound.language,
    )
    opened = await tickets.create_in_tx(
        db,
        tenant_id,
        new,
        links_to=existing.id if existing is not None else None,
        inherit_customer=existing.customer_id if existing is not None else None,
    )
    return Ingested(opened.ticket, opened.message, created=True, run_queued=True)


async def _existing(
    db: AsyncSession, tenant_id: uuid.UUID, inbound: InboundMessage
) -> Ticket | None:
    """The ticket the message belongs to: open, or the closed end of its follow-up chain."""
    ticket: Ticket | None
    if inbound.ticket_id is not None:
        ticket = await db.scalar(
            select(Ticket).where(Ticket.id == inbound.ticket_id).with_for_update()
        )
        if ticket is None or (
            inbound.expect_customer is not None and ticket.customer_id != inbound.expect_customer
        ):
            raise NotFound("Ticket not found")
    elif inbound.external_ref is not None:
        # Two first messages of one new thread at once must not open two tickets.
        key = f"thread:{tenant_id}:{inbound.channel}:{inbound.external_ref}"
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key}
        )
        ticket = await db.scalar(
            select(Ticket)
            .where(Ticket.channel == inbound.channel, Ticket.external_ref == inbound.external_ref)
            .order_by(Ticket.created_at.desc(), Ticket.id.desc())
            .limit(1)
            .with_for_update()
        )
        if ticket is None:
            return None
    else:
        return None
    return await _follow(db, ticket)


async def _follow(db: AsyncSession, ticket: Ticket) -> Ticket:
    """From a closed ticket, walks to the newest follow-up until one is open.

    Each ticket on the way is locked (FOR UPDATE) before its follow-ups are read: a second
    message to the same closed ticket waits for the first to commit, then finds its follow-up.
    """
    for _ in range(MAX_FOLLOW):
        if ticket.status != "closed":
            return ticket
        follow_up = await db.scalar(
            select(Ticket)
            .where(Ticket.follows_ticket_id == ticket.id)
            .order_by(Ticket.created_at.desc(), Ticket.id.desc())
            .limit(1)
            .with_for_update()
        )
        if follow_up is None:
            return ticket
        ticket = follow_up
    return ticket
