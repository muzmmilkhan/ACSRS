"""Feedback, audit log, policies, outbox, message templates and eval runs (LLD §4.2)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    Text,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, in_list
from app.db.models._types import NOW, TZ, created_at, tenant_fk, uuid_pk


class Feedback(Base):
    __tablename__ = "feedback"
    __table_args__ = (
        CheckConstraint(in_list("source", "customer", "agent"), name="source"),
        CheckConstraint(
            in_list("type", "thumbs", "csat", "correction", "rejection_reason"), name="type"
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    ticket_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("tickets.id"))
    message_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # no FK: messages is partitioned
    source: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    score: Mapped[int | None] = mapped_column(Integer)
    comment: Mapped[str | None] = mapped_column(Text)
    original: Mapped[str | None] = mapped_column(Text)
    corrected: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    created_at: Mapped[datetime] = created_at()


class AuditLog(Base):
    """Append-only, hash-chained per tenant. Partitioned by month on created_at.

    Writers take pg_advisory_xact_lock(hashtext('audit:' || tenant_id)), read the tenant's last
    (chain_seq, hash) and insert chain_seq + 1, so concurrent writers cannot fork the chain.
    """

    __tablename__ = "audit_log"
    __table_args__ = (
        PrimaryKeyConstraint("id", "created_at"),
        CheckConstraint(
            in_list("actor_type", "user", "ai", "system", "service"), name="actor_type"
        ),
        Index("ux_audit_chain", "tenant_id", "chain_seq", "created_at", unique=True),
        {"postgresql_partition_by": "RANGE (created_at)"},
    )

    # BIGSERIAL: the sequence (audit_log_id_seq) is created by the migration.
    id: Mapped[int] = mapped_column(BigInteger, nullable=False, autoincrement=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    actor_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)  # approval.decided, ...
    resource: Mapped[str] = mapped_column(Text, nullable=False)
    resource_id: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    ip: Mapped[str | None] = mapped_column(INET)
    trace_id: Mapped[str | None] = mapped_column(Text)
    prev_hash: Mapped[str | None] = mapped_column(Text)
    chain_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)  # position in tenant chain
    hash: Mapped[str] = mapped_column(Text, nullable=False)  # sha256(prev_hash || canonical row)
    created_at: Mapped[datetime] = created_at()


class Policy(Base):
    """Versioned policy. PUT inserts version+1 and switches is_active in one transaction."""

    __tablename__ = "policies"
    __table_args__ = (
        Index(
            "ux_policies_active",
            "tenant_id",
            "id",
            unique=True,
            postgresql_where=text("is_active"),
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("tenants.id"), primary_key=True)
    id: Mapped[str] = mapped_column(Text, primary_key=True)  # refund.tiered
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)  # §14.1
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    updated_at: Mapped[datetime] = mapped_column(TZ, nullable=False, server_default=NOW)


class Outbox(Base):
    """Transactional outbox (§18.2)."""

    __tablename__ = "outbox"
    __table_args__ = (
        Index("ix_outbox_unpublished", "id", postgresql_where=text("published_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # BIGSERIAL
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    topic: Mapped[str] = mapped_column(Text, nullable=False)  # queue:agent, ws:tenant, ...
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = created_at()
    published_at: Mapped[datetime | None] = mapped_column(TZ)


class MessageTemplate(Base):
    """Holding and handoff messages (RULE-04, FR-ESC-05)."""

    __tablename__ = "message_templates"

    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("tenants.id"), primary_key=True)
    id: Mapped[str] = mapped_column(Text, primary_key=True)  # holding.security, ...
    language: Mapped[str] = mapped_column(Text, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)  # only {ticket_number} and {eta}
    legal_approved_by: Mapped[uuid.UUID | None] = mapped_column(Uuid)  # required for RULE-04
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = created_at()


class EvalRun(Base):
    __tablename__ = "eval_runs"

    id: Mapped[uuid.UUID] = uuid_pk()
    # NULL = platform eval on the shared gold sets (§21.1).
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("tenants.id"))
    dataset: Mapped[str] = mapped_column(Text, nullable=False)
    git_sha: Mapped[str] = mapped_column(Text, nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)  # models, prompts, ...
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(TZ)
    finished_at: Mapped[datetime | None] = mapped_column(TZ)
