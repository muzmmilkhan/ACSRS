"""Tickets and messages: creation, messages, the status state machine, takeover (LLD §3.2, §3.3).

Every public function owns its transaction (§3.1) and expects a session scoped to the tenant
(`TenantDB`, or `tenant_session`). `add_in_tx`, `create_in_tx` and `reload` run inside a
caller's transaction (ChannelService).

Status rules (§3.3, with the P1-09 decisions):
- A ticket starts `new`: its first run is queued (outbox) and the worker moves it to
  `ai_processing` when the run starts.
- A customer's public reply on `awaiting_customer` or `resolved` (reopen) goes to the AI
  (`ai_processing`, a run queued) or, once a person owns the ticket (`mode = human`), back to
  `human_handling` with no run. In any other open status the message is only stored: a running
  graph reads unconsumed messages itself, an interrupted one holds them (§18.2).
- A staff member's public reply on `human_handling` moves it to `awaiting_customer`.
- Takeover works from any open status: `mode = human`, the staff member assigned,
  `human_handling`, `clarify_rounds` reset. It is the only way into `human_handling` from
  outside (change_status refuses it), so the mode always says who owns the ticket.
  Takeover does not touch runs: cancelling a running AI run is AgentRunService's job (P1-24),
  and the worker must re-read `mode` and `status` before starting a queued run, skipping it
  once a person owns the ticket.
- `closed` is final: new messages go to a new ticket whose `follows_ticket_id` links to it
  (ChannelService).
- Changes made by staff or API keys (takeover, assignment, manual status changes) are audited.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal

from sqlalchemy import or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import func

from app.core.errors import Conflict, NotFound, Unprocessable
from app.db.models import Customer, Message, Outbox, Ticket, TicketSummary, User
from app.services import audit, email_outbound
from app.services.audit import Actor

Status = Literal[
    "new",
    "ai_processing",
    "awaiting_customer",
    "awaiting_approval",
    "escalated",
    "human_handling",
    "resolved",
    "closed",
]
Channel = Literal["chat", "email", "api", "app"]
SenderType = Literal["customer", "ai", "agent", "system"]

OPEN: Final = frozenset(
    {
        "new",
        "ai_processing",
        "awaiting_customer",
        "awaiting_approval",
        "escalated",
        "human_handling",
        "resolved",
    }
)

# §3.3, plus takeover from every open status and a customer reply going back to the human.
TRANSITIONS: Final[Mapping[str, frozenset[str]]] = {
    "new": frozenset({"ai_processing", "human_handling"}),
    "ai_processing": frozenset(
        {"awaiting_customer", "awaiting_approval", "escalated", "resolved", "human_handling"}
    ),
    "awaiting_approval": frozenset({"ai_processing", "human_handling"}),
    "escalated": frozenset({"human_handling"}),
    "human_handling": frozenset({"awaiting_customer", "resolved"}),
    "awaiting_customer": frozenset({"ai_processing", "human_handling"}),
    "resolved": frozenset({"closed", "ai_processing", "human_handling"}),
    "closed": frozenset(),
}

AUTO_CLOSE_AFTER: Final = timedelta(hours=48)  # resolved -> closed without a reopen (FR-RES-07)
AGENT_QUEUE: Final = "queue:agent"


class InvalidTransition(Conflict):
    pass


class TicketClosed(Conflict):
    """The ticket is closed; a new message belongs on a new ticket (ChannelService)."""


@dataclass(frozen=True)
class CustomerRef:
    external_id: str | None = None
    email: str | None = None


@dataclass(frozen=True)
class NewMessage:
    sender_type: SenderType
    body: str
    sender_id: uuid.UUID | None = None
    visibility: Literal["public", "internal"] = "public"
    attachments: Sequence[Mapping[str, Any]] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class NewTicket:
    channel: Channel
    first_message: NewMessage
    customer: CustomerRef | None = None
    subject: str | None = None
    external_ref: str | None = None
    language: str | None = None


@dataclass(frozen=True)
class Added:
    ticket: Ticket
    message: Message
    run_queued: bool


def _audited(actor: Actor | None) -> Actor | None:
    """The actor if its changes are audited (staff and API keys), else None."""
    return actor if actor is not None and actor.type in ("user", "service") else None


# ---------------------------------------------------------------- inside a transaction


async def reload(db: AsyncSession, *objects: Any) -> None:
    """Reloads server-set columns (now(), defaults) so callers can read them after commit."""
    await db.flush()
    for obj in objects:
        await db.refresh(obj)


async def _locked(db: AsyncSession, ticket_id: uuid.UUID) -> Ticket:
    ticket = await db.scalar(select(Ticket).where(Ticket.id == ticket_id).with_for_update())
    if ticket is None:
        raise NotFound("Ticket not found")
    return ticket


async def _customer_id(
    db: AsyncSession, tenant_id: uuid.UUID, ref: CustomerRef | None
) -> uuid.UUID | None:
    """Finds the tenant's customer by external id, then email; creates one if neither matches.

    Email is CITEXT, so equality is case-insensitive and uses the unique index. Concurrent
    callers can race on every step; each loses safely and the next pass sees the winner.
    """
    if ref is None or not (ref.external_id or ref.email):
        return None
    email = ref.email.strip() if ref.email else None
    for _ in range(3):
        conditions = []
        if ref.external_id:
            conditions.append(Customer.external_id == ref.external_id)
        if email:
            conditions.append(Customer.email == email)
        found = (
            await db.scalars(
                select(Customer).where(or_(*conditions)).execution_options(populate_existing=True)
            )
        ).all()
        by_external = next(
            (c for c in found if ref.external_id and c.external_id == ref.external_id), None
        )
        if by_external is not None:
            return by_external.id
        by_email = next(
            (c for c in found if email and c.email and c.email.lower() == email.lower()), None
        )
        if by_email is not None and not ref.external_id:
            return by_email.id
        if by_email is not None and by_email.external_id is None:
            # An email-only customer gains its CRM id, unless another request claimed it first.
            claimed: uuid.UUID | None
            try:
                async with db.begin_nested():
                    claimed = await db.scalar(
                        update(Customer)
                        .where(Customer.id == by_email.id, Customer.external_id.is_(None))
                        .values(external_id=ref.external_id)
                        .returning(Customer.id)
                        .execution_options(synchronize_session=False)
                    )
            except IntegrityError:  # another customer holds this CRM id now: found next pass
                claimed = None
            if claimed is not None:
                return claimed
            continue
        # The email belongs to a customer with another CRM id: a new customer, without the
        # email (it is unique per tenant), rather than merging two CRM records.
        keep_email = email if by_email is None else None
        inserted = await db.scalar(
            insert(Customer)
            .values(tenant_id=tenant_id, external_id=ref.external_id, email=keep_email)
            .on_conflict_do_nothing()
            .returning(Customer.id)
        )
        if inserted is not None:
            customer_id: uuid.UUID = inserted
            return customer_id
    raise Conflict("Customer could not be resolved")  # pragma: no cover - needs three races


async def _queue_run(db: AsyncSession, ticket: Ticket, trigger: str) -> None:
    db.add(
        Outbox(
            tenant_id=ticket.tenant_id,
            topic=AGENT_QUEUE,
            payload={"task": "run_agent", "ticket_id": str(ticket.id), "trigger": trigger},
        )
    )


async def _set_status(
    db: AsyncSession, ticket: Ticket, to: str, actor: Actor | None, reason: str | None
) -> None:
    if to not in TRANSITIONS.get(ticket.status, frozenset()):
        raise InvalidTransition(f"A ticket cannot go from {ticket.status} to {to}")
    before = ticket.status
    ticket.status = to
    ticket.updated_at = func.now()
    if to == "resolved":
        ticket.resolved_at = func.now()
        ticket.clarify_rounds = 0
    elif to == "closed":
        ticket.closed_at = func.now()
    elif before == "resolved":  # reopened
        ticket.resolved_at = None
    if (who := _audited(actor)) is not None:
        details = {"from": before, "to": to, **({"reason": reason} if reason else {})}
        await audit.append(
            db,
            ticket.tenant_id,
            who.event("ticket.status_changed", "ticket", str(ticket.id), details),
        )


async def add_in_tx(
    db: AsyncSession, ticket: Ticket, msg: NewMessage, actor: Actor | None
) -> tuple[Message, bool]:
    if msg.sender_type == "agent" and actor is None:
        raise ValueError("a staff message needs the actor who sent it")
    if ticket.status == "closed":
        raise TicketClosed("The ticket is closed")
    message = Message(
        ticket_id=ticket.id,
        tenant_id=ticket.tenant_id,
        sender_type=msg.sender_type,
        sender_id=msg.sender_id,
        body=msg.body,
        attachments=[dict(a) for a in msg.attachments],
        metadata_=dict(msg.metadata),
        visibility=msg.visibility,
    )
    db.add(message)
    queued = False
    if msg.visibility == "public" and msg.sender_type == "customer":
        if ticket.status in ("awaiting_customer", "resolved"):
            if ticket.mode == "human":
                await _set_status(db, ticket, "human_handling", None, "customer replied")
            else:
                await _set_status(db, ticket, "ai_processing", None, "customer replied")
                await _queue_run(db, ticket, "new_message")
                queued = True
    elif msg.visibility == "public" and msg.sender_type == "agent":
        if ticket.status == "human_handling":
            await _set_status(db, ticket, "awaiting_customer", actor, "agent replied")
    ticket.updated_at = func.now()
    await db.flush()
    if email_outbound.is_email_reply(ticket, message):
        await email_outbound.queue_reply(db, ticket, message)  # same commit as the message
    return message, queued


async def create_in_tx(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    new: NewTicket,
    *,
    links_to: uuid.UUID | None = None,
    actor: Actor | None = None,
    inherit_customer: uuid.UUID | None = None,
) -> Added:
    """`inherit_customer`: the customer to use when `new.customer` names none (a follow-up)."""
    customer_id = await _customer_id(db, tenant_id, new.customer)
    ticket = Ticket(
        tenant_id=tenant_id,
        customer_id=customer_id if customer_id is not None else inherit_customer,
        channel=new.channel,
        subject=new.subject,
        external_ref=new.external_ref,
        language=new.language,
        follows_ticket_id=links_to,
    )
    db.add(ticket)
    await db.flush()
    await db.refresh(ticket)
    message, _ = await add_in_tx(db, ticket, new.first_message, actor)
    await _queue_run(db, ticket, "new_message")  # the worker moves it to ai_processing
    await reload(db, ticket, message)
    return Added(ticket, message, run_queued=True)


# ---------------------------------------------------------------- public API


async def create_ticket(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    new: NewTicket,
    *,
    links_to: uuid.UUID | None = None,
    actor: Actor | None = None,
) -> Added:
    """A new ticket with its first message; its first agent run is queued in the same commit."""
    async with db.begin():
        return await create_in_tx(db, tenant_id, new, links_to=links_to, actor=actor)


async def get_ticket(db: AsyncSession, ticket_id: uuid.UUID) -> Ticket:
    async with db.begin():
        ticket = await db.get(Ticket, ticket_id)
    if ticket is None:
        raise NotFound("Ticket not found")
    return ticket


async def add_message(
    db: AsyncSession, ticket_id: uuid.UUID, msg: NewMessage, *, actor: Actor | None = None
) -> Added:
    """Appends a message and applies the status rules above. TicketClosed on a closed ticket."""
    async with db.begin():
        ticket = await _locked(db, ticket_id)
        message, queued = await add_in_tx(db, ticket, msg, actor)
        await reload(db, ticket, message)
    return Added(ticket, message, queued)


async def change_status(
    db: AsyncSession,
    ticket_id: uuid.UUID,
    to: Status,
    *,
    actor: Actor | None = None,
    reason: str | None = None,
) -> Ticket:
    """One status change, checked against TRANSITIONS. Audited when staff or a key make it.

    `human_handling` is refused here: use take_over, which also sets the mode and assignee.
    """
    if to == "human_handling":
        raise InvalidTransition("Use takeover to hand a ticket to a person")
    async with db.begin():
        ticket = await _locked(db, ticket_id)
        await _set_status(db, ticket, to, actor, reason)
        await reload(db, ticket)
    return ticket


async def take_over(
    db: AsyncSession, ticket_id: uuid.UUID, *, user_id: uuid.UUID, actor: Actor
) -> Ticket:
    """A staff member takes the ticket from the AI (any open status). Audited."""
    async with db.begin():
        ticket = await _locked(db, ticket_id)
        if ticket.status not in OPEN:
            raise InvalidTransition(f"A {ticket.status} ticket cannot be taken over")
        before = (ticket.status, ticket.mode, ticket.assignee_id)
        ticket.mode = "human"
        ticket.assignee_id = user_id
        ticket.clarify_rounds = 0
        if ticket.status != "human_handling":
            if ticket.status == "resolved":
                ticket.resolved_at = None
            ticket.status = "human_handling"
        ticket.updated_at = func.now()
        await audit.append(
            db,
            ticket.tenant_id,
            actor.event(
                "ticket.taken_over",
                "ticket",
                str(ticket.id),
                {
                    "from_status": before[0],
                    "from_mode": before[1],
                    "previous_assignee": str(before[2]) if before[2] else None,
                    "assignee": str(user_id),
                },
            ),
        )
        await reload(db, ticket)
    return ticket


WORKER: Final = Actor("system", "worker")


# Statuses in which the AI owns the next step; a dead job there leaves nobody working on it.
AI_OWNED: Final = frozenset({"new", "ai_processing", "awaiting_customer", "awaiting_approval"})


async def fall_back_to_human(db: AsyncSession, ticket_id: uuid.UUID, *, reason: str) -> bool:
    """An AI job for the ticket failed for good (dead-lettered, §18.2): people take over.

    `mode = human`, so no further run starts, and a ticket the AI was working on becomes
    `escalated`, the human queue (bypassing TRANSITIONS: no AI step can make this move). The
    assignee stays; the dashboard is told through the outbox. False if it is closed or already
    human. Audited. P1-29 adds the handover package and the customer's holding message.
    """
    async with db.begin():
        ticket = await db.scalar(select(Ticket).where(Ticket.id == ticket_id).with_for_update())
        if ticket is None or ticket.status not in OPEN or ticket.mode == "human":
            return False
        from_status = ticket.status
        ticket.mode = "human"
        if from_status in AI_OWNED:
            ticket.status = "escalated"
        ticket.updated_at = func.now()
        db.add(
            Outbox(
                tenant_id=ticket.tenant_id,
                topic=f"ws:tenant:{ticket.tenant_id}:events",
                payload={
                    "type": "ticket.escalated",
                    "ticket_id": str(ticket.id),
                    "reason": "ai_failed",
                },
            )
        )
        await audit.append(
            db,
            ticket.tenant_id,
            WORKER.event(
                "ticket.ai_failed",
                "ticket",
                str(ticket.id),
                {"reason": reason, "from_status": from_status, "status": ticket.status},
            ),
        )
    return True


async def _assign_in_tx(
    db: AsyncSession, ticket: Ticket, assignee_id: uuid.UUID | None, actor: Actor
) -> None:
    if assignee_id is not None:
        active = await db.scalar(
            select(User.id).where(User.id == assignee_id, User.status == "active")
        )
        if active is None:  # RLS: another tenant's user is not found either
            raise Unprocessable("The assignee is not an active user of this tenant")
    previous = ticket.assignee_id
    ticket.assignee_id = assignee_id
    ticket.updated_at = func.now()
    await audit.append(
        db,
        ticket.tenant_id,
        actor.event(
            "ticket.assigned",
            "ticket",
            str(ticket.id),
            {
                "previous_assignee": str(previous) if previous else None,
                "assignee": str(assignee_id) if assignee_id else None,
            },
        ),
    )


async def assign(
    db: AsyncSession, ticket_id: uuid.UUID, assignee_id: uuid.UUID | None, *, actor: Actor
) -> Ticket:
    """Sets or clears the assignee without changing status or mode. Audited."""
    return await update_ticket(db, ticket_id, actor=actor, assignee=Assign(assignee_id))


@dataclass(frozen=True)
class Assign:
    """The assignee to set; None clears it. Wrapped so 'clear' differs from 'leave as is'."""

    user_id: uuid.UUID | None


async def update_ticket(
    db: AsyncSession,
    ticket_id: uuid.UUID,
    *,
    actor: Actor,
    status: Status | None = None,
    assignee: Assign | None = None,
    reason: str | None = None,
) -> Ticket:
    """Changes the assignee and/or status in one transaction (PATCH /tickets/{id}). Audited.

    The same rules as assign() and change_status(): no changes on a closed ticket, and no
    `human_handling` (takeover only).
    """
    if status is None and assignee is None:
        raise Unprocessable("Nothing to update")
    if status == "human_handling":
        raise InvalidTransition("Use takeover to hand a ticket to a person")
    async with db.begin():
        ticket = await _locked(db, ticket_id)
        if ticket.status == "closed":
            raise TicketClosed("The ticket is closed")
        if assignee is not None:
            await _assign_in_tx(db, ticket, assignee.user_id, actor)
        if status is not None and status != ticket.status:
            await _set_status(db, ticket, status, actor, reason)
        await reload(db, ticket)
    return ticket


@dataclass(frozen=True)
class TicketFilter:
    statuses: Sequence[str] = ()
    channel: str | None = None
    mode: str | None = None
    assignee_id: uuid.UUID | None = None
    customer_id: uuid.UUID | None = None
    external_ref: str | None = None


Cursor = tuple[datetime, uuid.UUID]  # (created_at, id) of the last row of the previous page


async def list_tickets(
    db: AsyncSession, where: TicketFilter, *, limit: int, after: Cursor | None = None
) -> list[Ticket]:
    """Newest first, the session's tenant only (RLS). Fetches `limit` rows."""
    query = select(Ticket).order_by(Ticket.created_at.desc(), Ticket.id.desc()).limit(limit)
    if where.statuses:
        query = query.where(Ticket.status.in_(where.statuses))
    for column, value in (
        (Ticket.channel, where.channel),
        (Ticket.mode, where.mode),
        (Ticket.assignee_id, where.assignee_id),
        (Ticket.customer_id, where.customer_id),
        (Ticket.external_ref, where.external_ref),
    ):
        if value is not None:
            query = query.where(column == value)
    if after is not None:
        query = query.where(tuple_(Ticket.created_at, Ticket.id) < tuple_(*after))
    async with db.begin():
        return list(await db.scalars(query))


async def get_detail(db: AsyncSession, ticket_id: uuid.UUID) -> tuple[Ticket, TicketSummary | None]:
    """The ticket and its newest summary (handover, closure or rolling), if any."""
    async with db.begin():
        ticket = await db.get(Ticket, ticket_id)
        if ticket is None:
            raise NotFound("Ticket not found")
        summary = await db.scalar(
            select(TicketSummary)
            .where(TicketSummary.ticket_id == ticket_id)
            .order_by(TicketSummary.created_at.desc())
            .limit(1)
        )
    return ticket, summary


async def list_messages(
    db: AsyncSession,
    ticket_id: uuid.UUID,
    *,
    include_internal: bool,
    limit: int | None = None,
    after: Cursor | None = None,
) -> list[Message]:
    """Oldest first. Customers never see internal notes; staff views pass include_internal.

    NotFound when the ticket does not exist (or is another tenant's), not an empty list.
    """
    query = (
        select(Message)
        .where(Message.ticket_id == ticket_id)
        .order_by(Message.created_at, Message.id)
    )
    if not include_internal:
        query = query.where(Message.visibility == "public")
    if after is not None:
        query = query.where(tuple_(Message.created_at, Message.id) > tuple_(*after))
    if limit is not None:
        query = query.limit(limit)
    async with db.begin():
        if await db.scalar(select(Ticket.id).where(Ticket.id == ticket_id)) is None:
            raise NotFound("Ticket not found")
        return list(await db.scalars(query))


async def list_thread_messages(
    db: AsyncSession,
    *,
    channel: str,
    external_ref: str,
    limit: int,
    after: Cursor | None = None,
) -> list[Message]:
    """Public messages of every ticket of a channel thread (a closed ticket and its follow-ups),
    oldest first. The customer's view of their whole conversation (widget history)."""
    query = (
        select(Message)
        .join(Ticket, Ticket.id == Message.ticket_id)
        .where(
            Ticket.channel == channel,
            Ticket.external_ref == external_ref,
            Message.visibility == "public",
        )
        .order_by(Message.created_at, Message.id)
        .limit(limit)
    )
    if after is not None:
        query = query.where(tuple_(Message.created_at, Message.id) > tuple_(*after))
    async with db.begin():
        return list(await db.scalars(query))


async def close_resolved(db: AsyncSession, *, now: datetime | None = None) -> int:
    """Closes the session tenant's tickets resolved more than 48 h ago (auto_close_resolved).

    A system sweep (the scheduled worker job, P1-13): not audited, no outbox row, and limited
    to the session's tenant by RLS, so the job runs it once per tenant.
    """
    cutoff = (now or datetime.now(UTC)) - AUTO_CLOSE_AFTER
    async with db.begin():
        result = await db.execute(
            update(Ticket)
            .where(Ticket.status == "resolved", Ticket.resolved_at < cutoff)
            .values(status="closed", closed_at=func.now(), updated_at=func.now())
        )
    return int(result.rowcount)  # type: ignore[attr-defined]
