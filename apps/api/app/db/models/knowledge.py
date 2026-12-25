"""Escalations, summaries, memory and knowledge base tables (LLD §4.2)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, in_list
from app.db.models._types import NOW, QUEUES, SEVERITIES, TZ, created_at, tenant_fk, uuid_pk


class Escalation(Base):
    __tablename__ = "escalations"
    __table_args__ = (
        CheckConstraint(in_list("queue", *QUEUES), name="queue"),
        CheckConstraint(in_list("priority", *SEVERITIES), name="priority"),
        CheckConstraint(in_list("status", "open", "acknowledged", "resolved"), name="status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    ticket_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("tickets.id"), nullable=False)
    # SECURITY, LEGAL, LOW_CONFIDENCE, VIP_NEGATIVE, CUSTOMER_REQUEST, ...
    reason_codes: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    risk_score: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    queue: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(Text, nullable=False)
    handover: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)  # HandoverPackage
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'open'"))
    sla_due_at: Mapped[datetime] = mapped_column(TZ, nullable=False)
    acknowledged_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id"))
    created_at: Mapped[datetime] = created_at()


class TicketSummary(Base):
    __tablename__ = "ticket_summaries"
    __table_args__ = (
        CheckConstraint(in_list("kind", "handover", "closure", "rolling"), name="kind"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    ticket_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("tickets.id"), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)  # TicketSummary schema
    model: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at()


class MemoryFact(Base):
    __tablename__ = "memory_facts"
    __table_args__ = (
        Index(
            "ux_memory_fact_active",
            "customer_id",
            "key",
            unique=True,
            postgresql_where=text("is_active"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("customers.id", ondelete="CASCADE"), nullable=False
    )
    key: Mapped[str] = mapped_column(Text, nullable=False)  # preferred_channel, os, ...
    value: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    source_ticket: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("tickets.id"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = mapped_column(TZ, nullable=False, server_default=NOW)


class MemoryEpisode(Base):
    __tablename__ = "memory_episodes"

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("customers.id", ondelete="CASCADE"), nullable=False
    )
    ticket_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("tickets.id"))
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str | None] = mapped_column(Text)
    vector_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # point id in Qdrant customer_memory
    created_at: Mapped[datetime] = created_at()


class KbSource(Base):
    __tablename__ = "kb_sources"
    __table_args__ = (
        CheckConstraint(
            in_list("type", "upload", "url", "confluence", "notion", "git", "tickets"),
            name="type",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    visibility: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'public'"))
    schedule: Mapped[str | None] = mapped_column(Text)  # cron for re-sync
    last_synced_at: Mapped[datetime | None] = mapped_column(TZ)


class KbDocument(Base):
    __tablename__ = "kb_documents"
    __table_args__ = (
        CheckConstraint(
            in_list("status", "draft", "pending_review", "active", "archived"), name="status"
        ),
        CheckConstraint(in_list("origin", "human", "ai_generated"), name="origin"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    source_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("kb_sources.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    uri: Mapped[str | None] = mapped_column(Text)
    product: Mapped[str | None] = mapped_column(Text)
    version: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(Text, server_default=text("'en'"))
    visibility: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'public'"))
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'active'"))
    origin: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'human'"))
    updated_at: Mapped[datetime] = mapped_column(TZ, nullable=False, server_default=NOW)


class KbChunk(Base):
    __tablename__ = "kb_chunks"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)  # same as the Qdrant point id
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("kb_documents.id", ondelete="CASCADE"), nullable=False
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # parent section, for expansion
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    heading_path: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    text: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
