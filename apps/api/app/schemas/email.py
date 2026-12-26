"""The provider-neutral inbound email payload (FR-INT-02, LLD §7.2).

A per-provider adapter (e.g. behind SES receiving) turns each email into this JSON and signs
it (app/core/webhooks.py). Only metadata of attachments is sent: their content needs object
storage and a malware scan, which no task has built yet.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.core.mailaddr import ADDRESS_PATTERN
from app.schemas.tickets import _NoNul

Address = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=320, pattern=ADDRESS_PATTERN)
]
MessageIdText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=998)
]


class AttachmentMeta(_NoNul):
    model_config = ConfigDict(extra="forbid")

    filename: Annotated[str, StringConstraints(max_length=255)] | None = None
    content_type: Annotated[str, StringConstraints(max_length=127)] = "application/octet-stream"
    size_bytes: Annotated[int, Field(ge=0)] = 0


class InboundEmailIn(_NoNul):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    recipient: Address  # the envelope recipient: one of the tenant's mailboxes
    message_id: MessageIdText
    in_reply_to: MessageIdText | None = None
    references: Annotated[list[MessageIdText], Field(max_length=100)] = Field(default_factory=list)
    from_address: Annotated[Address, Field(alias="from")]
    from_name: Annotated[str, StringConstraints(max_length=320)] | None = None
    subject: Annotated[str, StringConstraints(max_length=998)] | None = None
    text: Annotated[str, StringConstraints(max_length=1_000_000)] | None = None
    html: Annotated[str, StringConstraints(max_length=1_000_000)] | None = None
    # Headers that matter for loop protection: Auto-Submitted, Precedence, X-Autoreply, ...
    headers: Annotated[
        dict[str, Annotated[str, StringConstraints(max_length=998)]], Field(max_length=50)
    ] = Field(default_factory=dict)
    attachments: Annotated[list[AttachmentMeta], Field(max_length=50)] = Field(default_factory=list)
    received_at: datetime | None = None


class InboundEmailOut(BaseModel):
    status: str  # created | added | duplicate | ignored
    ticket_id: str | None = None
    reason: str | None = None  # for ignored: unknown_mailbox, auto_reply, empty, ...
