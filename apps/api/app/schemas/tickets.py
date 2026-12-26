"""Ticket and message request/response bodies (LLD §7.2, §7.3)."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.services.channels import MAX_BODY
from app.services.tickets import Status

Text255 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
MAX_METADATA_BYTES = 4096


def _has_nul(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_has_nul(k) or _has_nul(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_has_nul(v) for v in value)
    return False


class _NoNul(BaseModel):
    """Postgres text and jsonb cannot store NUL: refuse it as a 422, not a 500 from the DB."""

    @model_validator(mode="after")
    def _no_nul(self) -> Any:
        if _has_nul(self.model_dump()):
            raise ValueError("text must not contain NUL characters")
        return self


class _In(_NoNul):
    model_config = ConfigDict(extra="forbid")


class CustomerIn(_In):
    external_id: Text255 | None = None
    email: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, max_length=320, pattern=r"^[^@\s]+@[^@\s]+$"),
        ]
        | None
    ) = None


class MessageIn(_In):
    body: Annotated[str, Field(max_length=MAX_BODY)]
    # Attachments need object storage and a malware scan (LLD §15), which no task has built
    # yet: only an empty list is accepted until then.
    attachments: Annotated[list[dict[str, Any]], Field(max_length=0)] = []

    @field_validator("body")
    @classmethod
    def _not_blank(cls, body: str) -> str:
        if not body.strip():
            raise ValueError("body is blank")
        return body


class TicketMetadataIn(_NoNul):
    """Free-form source details; `external_ref` threads later messages (§3.2)."""

    model_config = ConfigDict(extra="allow")
    external_ref: Text255 | None = None
    source_system: Annotated[str, StringConstraints(max_length=100)] | None = None

    def extras(self) -> dict[str, Any]:
        """Everything except external_ref: stored on the first message."""
        return self.model_dump(exclude={"external_ref"}, exclude_none=True)


class TicketCreateIn(_In):
    # chat and email arrive through their own channels (widget, email webhook).
    channel: Literal["api", "app"] = "api"
    customer: CustomerIn | None = None
    subject: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
    message: MessageIn
    language: Annotated[str, StringConstraints(max_length=16)] | None = None
    metadata: TicketMetadataIn = Field(default_factory=TicketMetadataIn)

    @field_validator("metadata")
    @classmethod
    def _small(cls, metadata: TicketMetadataIn) -> TicketMetadataIn:
        if len(json.dumps(metadata.model_dump(mode="json"))) > MAX_METADATA_BYTES:
            raise ValueError(f"metadata is larger than {MAX_METADATA_BYTES} bytes")
        return metadata


class TicketCreatedOut(BaseModel):
    id: uuid.UUID
    number: int
    status: str
    run_queued: bool
    created: bool  # False: the message joined the open ticket of its external_ref thread


class TicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    number: int
    status: str
    mode: str
    channel: str
    subject: str | None
    customer_id: uuid.UUID | None
    assignee_id: uuid.UUID | None
    category: str | None
    severity: str | None
    created_at: datetime
    updated_at: datetime


class TicketDetailOut(TicketOut):
    intent: str | None
    sentiment: float | None
    language: str | None
    classification_confidence: float | None
    queue: str | None
    sla_due_at: datetime | None
    resolution_type: str | None
    risk_flags: list[str]
    external_ref: str | None
    follows_ticket_id: uuid.UUID | None
    resolved_at: datetime | None
    closed_at: datetime | None
    summary: dict[str, Any] | None = None  # newest ticket_summaries row (§9 TicketSummary)


class TicketPage(BaseModel):
    items: list[TicketOut]
    next_cursor: str | None


class TicketUpdateIn(_In):
    """PATCH: send only the fields to change. `assignee_id: null` clears the assignee."""

    status: Status | None = None
    assignee_id: uuid.UUID | None = None
    reason: Annotated[str, StringConstraints(max_length=500)] | None = None


class ReplyIn(MessageIn):
    visibility: Literal["public", "internal"] = "public"


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    ticket_id: uuid.UUID
    sender_type: str
    sender_id: uuid.UUID | None
    body: str
    attachments: list[Any]
    visibility: str
    created_at: datetime


class MessagePage(BaseModel):
    items: list[MessageOut]
    next_cursor: str | None


class MessagePostedOut(BaseModel):
    message: MessageOut
    ticket_id: uuid.UUID  # a follow-up's id when the ticket was closed (API keys, §3.2)
    ticket_status: str
    run_queued: bool
    created_ticket: bool
