"""Customers, tickets and messages (LLD §4.2)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    FetchedValue,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, CITEXT, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, in_list
from app.db.models._types import (
    EMPTY_ARRAY_JSON,
    EMPTY_OBJECT,
    EMPTY_TEXT_ARRAY,
    GEN_UUID,
    NOW,
    QUEUES,
    SEVERITIES,
    TZ,
    created_at,
    tenant_fk,
    uuid_pk,
)

TICKET_STATUSES = (
    "new",
    "ai_processing",
    "awaiting_customer",
    "awaiting_approval",
    "escalated",
    "human_handling",
    "resolved",
    "closed",
)  # §3.3


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint(in_list("tier", "standard", "pro", "enterprise", "vip"), name="tier"),
        UniqueConstraint("tenant_id", "external_id"),
        UniqueConstraint("tenant_id", "email"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    external_id: Mapped[str | None] = mapped_column(Text)  # CRM id
    email: Mapped[str | None] = mapped_column(CITEXT)
    name_enc: Mapped[bytes | None] = mapped_column(LargeBinary)  # field-level encrypted
    phone_enc: Mapped[bytes | None] = mapped_column(LargeBinary)
    tier: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'standard'"))
    locale: Mapped[str | None] = mapped_column(Text, server_default=text("'en'"))
    # Consent: no long-term memory (BR-24).
    memory_opt_out: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    anonymised_at: Mapped[datetime | None] = mapped_column(TZ)
    created_at: Mapped[datetime] = created_at()


class Ticket(Base):
    __tablename__ = "tickets"
    __table_args__ = (
        CheckConstraint(in_list("channel", "chat", "email", "api", "app"), name="channel"),
        CheckConstraint(in_list("status", *TICKET_STATUSES), name="status"),
        CheckConstraint(in_list("severity", *SEVERITIES), name="severity"),
        CheckConstraint(in_list("mode", "copilot", "autopilot", "human"), name="mode"),
        CheckConstraint(in_list("queue", *QUEUES), name="queue"),
        CheckConstraint(
            in_list("resolution_type", "auto", "assisted", "human"), name="resolution_type"
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    # BIGSERIAL: the sequence (tickets_number_seq) is created by the migration.
    number: Mapped[int] = mapped_column(
        BigInteger, nullable=False, unique=True, server_default=FetchedValue()
    )
    customer_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("customers.id"))
    channel: Mapped[str] = mapped_column(Text, nullable=False)
    subject: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'new'"))
    category: Mapped[str | None] = mapped_column(Text)
    intent: Mapped[str | None] = mapped_column(Text)
    severity: Mapped[str | None] = mapped_column(Text)
    sentiment: Mapped[Decimal | None] = mapped_column(Numeric(3, 2))
    language: Mapped[str | None] = mapped_column(Text)
    classification_confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))
    mode: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'copilot'"))
    assignee_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id"))
    queue: Mapped[str | None] = mapped_column(Text)  # §9 EscalationDecision.queue
    sla_due_at: Mapped[datetime | None] = mapped_column(TZ)
    resolution_type: Mapped[str | None] = mapped_column(Text)
    # Per ticket, survives runs (§8.3); reset on resolve/takeover.
    clarify_rounds: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    # RULE-09: the AI already asked "do you want a person?".
    human_confirm_asked_at: Mapped[datetime | None] = mapped_column(TZ)
    # Sticky hard risk flags seen on this ticket (§8.6).
    risk_flags: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=EMPTY_TEXT_ARRAY
    )
    external_ref: Mapped[str | None] = mapped_column(Text)  # email thread id / external ticket id
    # The closed ticket this one continues (ChannelService); same tenant (trigger).
    follows_ticket_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("tickets.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = mapped_column(TZ, nullable=False, server_default=NOW)
    resolved_at: Mapped[datetime | None] = mapped_column(TZ)
    closed_at: Mapped[datetime | None] = mapped_column(TZ)


# Declared after the class so the DESC sort is on a real column: Alembic reflects these
# as column indexes, and a text("created_at DESC") form would compare as a false diff.
Index(
    "ix_tickets_tenant_status",
    Ticket.tenant_id,
    Ticket.status,
    Ticket.severity,
    Ticket.created_at.desc(),
)
Index("ix_tickets_customer", Ticket.customer_id, Ticket.created_at.desc())
# Channel threading (§3.2 ChannelService): the open ticket of an email thread or external id.
Index(
    "ix_tickets_external_ref",
    Ticket.tenant_id,
    Ticket.channel,
    Ticket.external_ref,
    postgresql_where=text("external_ref IS NOT NULL"),
)
Index(
    "ix_tickets_follows",
    Ticket.follows_ticket_id,
    postgresql_where=text("follows_ticket_id IS NOT NULL"),
)


class EmailMessageId(Base):
    """Every Message-ID seen or sent, and its ticket: threading and inbound dedup (P1-12)."""

    __tablename__ = "email_message_ids"
    __table_args__ = (
        PrimaryKeyConstraint("tenant_id", "message_id"),
        CheckConstraint(in_list("direction", "in", "out"), name="direction"),
        Index("ix_email_message_ids_ticket", "ticket_id"),
    )

    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    message_id: Mapped[str] = mapped_column(Text, nullable=False)
    ticket_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False
    )
    mailbox_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("email_mailboxes.id"))
    direction: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at()


class Message(Base):
    """Partitioned by month on created_at; the primary key includes the partition key."""

    __tablename__ = "messages"
    __table_args__ = (
        PrimaryKeyConstraint("id", "created_at"),
        CheckConstraint(
            in_list("sender_type", "customer", "ai", "agent", "system"), name="sender_type"
        ),
        CheckConstraint(in_list("visibility", "public", "internal"), name="visibility"),
        {"postgresql_partition_by": "RANGE (created_at)"},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, server_default=GEN_UUID)
    ticket_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("tickets.id"), nullable=False)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    sender_type: Mapped[str] = mapped_column(Text, nullable=False)
    sender_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    body_redacted: Mapped[str | None] = mapped_column(Text)  # PII-masked, for LLM and logs
    attachments: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=EMPTY_ARRAY_JSON
    )
    # Citations, model, guardrail flags.
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=EMPTY_OBJECT
    )
    visibility: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'public'"))
    consumed_by_run: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # §18.2
    created_at: Mapped[datetime] = created_at()
