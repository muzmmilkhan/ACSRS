"""Ticket endpoints (LLD §7.2, FR-INT-03): create, list, detail, update, messages, takeover.

Staff and API keys (external systems) share these routes but not every behaviour:
- A staff message is an agent reply or internal note, sent as that user and audited when it
  changes the status. An API key's message is the customer's next message: it goes through
  ChannelService like any channel, so the AI may run, and a closed ticket gets a follow-up.
- API keys see public messages only; staff see internal notes too.
- Takeover needs a person: API keys get 403.
POST /tickets and POST /tickets/{id}/messages accept an Idempotency-Key (§7.1).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from app.api import pagination
from app.api.deps import Caller, TenantDB, TenantId, actor_of, require
from app.core import events, idempotency
from app.core.errors import Forbidden, Unprocessable
from app.schemas.tickets import (
    MessageOut,
    MessagePage,
    MessagePostedOut,
    ReplyIn,
    TicketCreatedOut,
    TicketCreateIn,
    TicketDetailOut,
    TicketOut,
    TicketPage,
    TicketUpdateIn,
)
from app.services import tickets
from app.services.channels import InboundMessage, ingest
from app.services.tickets import Assign, Channel, CustomerRef, NewMessage, Status, TicketFilter

router = APIRouter(prefix="/tickets", tags=["tickets"])

Creator = Annotated[Caller, Depends(require("tickets:create"))]
Reader = Annotated[Caller, Depends(require("tickets:read"))]
Updater = Annotated[Caller, Depends(require("tickets:update"))]
Replier = Annotated[Caller, Depends(require("tickets:reply"))]
IdempotencyKey = Annotated[str | None, Header(alias=idempotency.HEADER)]
Limit = Annotated[int, Query(ge=1, le=200)]


def _principal_id(caller: Caller) -> uuid.UUID | None:
    return caller.api_key_id if caller.api_key_id is not None else caller.user_id


@router.post(
    "",
    status_code=201,
    response_model=TicketCreatedOut,
    responses={200: {"model": TicketCreatedOut, "description": "Added to an open thread"}},
)
async def create(
    request: Request,
    body: TicketCreateIn,
    caller: Creator,
    tenant_id: TenantId,
    db: TenantDB,
    key: IdempotencyKey = None,
) -> Response:
    """201 with a new ticket; 200 when `metadata.external_ref` names an open thread's ticket."""

    async def run() -> tuple[int, TicketCreatedOut]:
        customer = (
            CustomerRef(body.customer.external_id, body.customer.email) if body.customer else None
        )
        channel: Channel = body.channel
        done = await ingest(
            db,
            tenant_id,
            InboundMessage(
                channel=channel,
                body=body.message.body,
                customer=customer,
                subject=body.subject,
                external_ref=body.metadata.external_ref,
                metadata=body.metadata.extras(),
                language=body.language,
            ),
        )
        out = TicketCreatedOut(
            id=done.ticket.id,
            number=done.ticket.number,
            status=done.ticket.status,
            run_queued=done.run_queued,
            created=done.created,
        )
        return (201 if done.created else 200), out

    return await idempotency.once(
        request,
        tenant_id=tenant_id,
        principal_id=_principal_id(caller),
        key=key,
        payload=body,
        run=run,
    )


@router.get("", response_model=TicketPage)
async def list_tickets(
    _: Reader,
    db: TenantDB,
    status: Annotated[list[Status] | None, Query()] = None,
    channel: Channel | None = None,
    mode: Literal["copilot", "autopilot", "human"] | None = None,
    assignee_id: uuid.UUID | None = None,
    customer_id: uuid.UUID | None = None,
    external_ref: Annotated[str | None, Query(max_length=255, pattern=r"^[^\x00]*$")] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Limit = 50,
) -> TicketPage:
    """Newest first. Repeat `status` to match several."""
    where = TicketFilter(
        statuses=tuple(status or ()),
        channel=channel,
        mode=mode,
        assignee_id=assignee_id,
        customer_id=customer_id,
        external_ref=external_ref,
    )
    after = pagination.decode(cursor) if cursor is not None else None
    rows = await tickets.list_tickets(db, where, limit=limit + 1, after=after)
    more, rows = len(rows) > limit, rows[:limit]
    return TicketPage(
        items=[TicketOut.model_validate(r) for r in rows],
        next_cursor=pagination.encode(rows[-1].created_at, rows[-1].id) if more else None,
    )


@router.get("/{ticket_id}", response_model=TicketDetailOut)
async def detail(ticket_id: uuid.UUID, _: Reader, db: TenantDB) -> TicketDetailOut:
    ticket, summary = await tickets.get_detail(db, ticket_id)
    out = TicketDetailOut.model_validate(ticket)
    return out.model_copy(update={"summary": summary.summary if summary else None})


@router.patch("/{ticket_id}", response_model=TicketDetailOut)
async def update(
    request: Request, ticket_id: uuid.UUID, body: TicketUpdateIn, caller: Updater, db: TenantDB
) -> TicketDetailOut:
    """Status and/or assignee, in one transaction. Mode changes: takeover only."""
    assignee = Assign(body.assignee_id) if "assignee_id" in body.model_fields_set else None
    ticket = await tickets.update_ticket(
        db,
        ticket_id,
        actor=actor_of(request, caller),
        status=body.status,
        assignee=assignee,
        reason=body.reason,
    )
    return await detail(ticket.id, caller, db)


@router.get("/{ticket_id}/messages", response_model=MessagePage)
async def messages(
    ticket_id: uuid.UUID,
    caller: Reader,
    db: TenantDB,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> MessagePage:
    """Oldest first. Internal notes for staff only."""
    after = pagination.decode(cursor) if cursor is not None else None
    rows = await tickets.list_messages(
        db,
        ticket_id,
        include_internal=caller.user_id is not None,
        limit=limit + 1,
        after=after,
    )
    more, rows = len(rows) > limit, rows[:limit]
    return MessagePage(
        items=[MessageOut.model_validate(m) for m in rows],
        next_cursor=pagination.encode(rows[-1].created_at, rows[-1].id) if more else None,
    )


@router.post("/{ticket_id}/messages", status_code=201, response_model=MessagePostedOut)
async def reply(
    request: Request,
    ticket_id: uuid.UUID,
    body: ReplyIn,
    caller: Replier,
    tenant_id: TenantId,
    db: TenantDB,
    key: IdempotencyKey = None,
) -> Response:
    """Staff: an agent reply or internal note. API key: the customer's message."""

    async def run() -> tuple[int, MessagePostedOut]:
        if caller.user_id is not None:
            added = await tickets.add_message(
                db,
                ticket_id,
                NewMessage(
                    "agent", body.body, sender_id=caller.user_id, visibility=body.visibility
                ),
                actor=actor_of(request, caller),
            )
            ticket, message, queued, created = added.ticket, added.message, added.run_queued, False
            if message.visibility == "public":  # live to the customer's widget (§19)
                await events.publish(
                    getattr(request.app.state, "redis", None),
                    events.ticket_channel(ticket.id),
                    "message.completed",
                    {
                        "message_id": str(message.id),
                        "body": message.body,
                        "sender_type": message.sender_type,
                        "created_at": message.created_at.isoformat(),
                        "visibility": "public",
                    },
                )
        else:
            if body.visibility != "public":
                raise Unprocessable("API keys post customer messages, which are public")
            done = await ingest(
                db, tenant_id, InboundMessage(channel="api", body=body.body, ticket_id=ticket_id)
            )
            ticket, message, queued, created = (
                done.ticket,
                done.message,
                done.run_queued,
                done.created,
            )
        return 201, MessagePostedOut(
            message=MessageOut.model_validate(message),
            ticket_id=ticket.id,
            ticket_status=ticket.status,
            run_queued=queued,
            created_ticket=created,
        )

    return await idempotency.once(
        request,
        tenant_id=tenant_id,
        principal_id=_principal_id(caller),
        key=key,
        payload=body,
        run=run,
    )


@router.post("/{ticket_id}/takeover", response_model=TicketDetailOut)
async def takeover(
    request: Request, ticket_id: uuid.UUID, caller: Updater, db: TenantDB
) -> TicketDetailOut:
    """The calling staff member takes the ticket from the AI (mode = human, assigned to them)."""
    if caller.user_id is None:
        raise Forbidden("Takeover needs a staff user, not an API key")
    ticket = await tickets.take_over(
        db, ticket_id, user_id=caller.user_id, actor=actor_of(request, caller)
    )
    return await detail(ticket.id, caller, db)
