"""Agent runs, steps, proposed actions, approvals and executions (LLD §4.2)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, in_list
from app.db.models._types import EMPTY_ARRAY_JSON, TZ, created_at, tenant_fk, uuid_pk

ACTION_STATUSES = (
    "proposed",
    "pending_approval",
    "approved",
    "rejected",
    "executing",
    "succeeded",
    "failed",
    "denied",
    "expired",
    "cancelled",
)


def _counter() -> Mapped[int]:
    return mapped_column(Integer, nullable=False, server_default=text("0"))


class AgentRun(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint(
            in_list(
                "status", "queued", "running", "interrupted", "completed", "failed", "cancelled"
            ),
            name="status",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    ticket_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("tickets.id"), nullable=False)
    thread_id: Mapped[str] = mapped_column(Text, nullable=False)  # LangGraph thread id = ticket id
    trigger: Mapped[str] = mapped_column(Text, nullable=False)  # new_message, resume, manual
    status: Mapped[str] = mapped_column(Text, nullable=False)
    graph_version: Mapped[str] = mapped_column(Text, nullable=False)
    steps_count: Mapped[int] = _counter()
    tool_calls: Mapped[int] = _counter()
    tokens_in: Mapped[int] = _counter()
    tokens_out: Mapped[int] = _counter()
    cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(10, 5), nullable=False, server_default=text("0")
    )
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    trace_id: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(TZ)
    finished_at: Mapped[datetime | None] = mapped_column(TZ)


class AgentStep(Base):
    __tablename__ = "agent_steps"
    __table_args__ = (
        CheckConstraint(in_list("kind", "llm", "tool", "guardrail", "decision"), name="kind"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # BIGSERIAL
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("agent_runs.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    node: Mapped[str] = mapped_column(Text, nullable=False)  # supervisor, knowledge, ...
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    input: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    output: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    model: Mapped[str | None] = mapped_column(Text)
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at()


class ProposedAction(Base):
    __tablename__ = "proposed_actions"
    __table_args__ = (
        CheckConstraint(
            in_list("risk_level", "low", "medium", "high", "critical"), name="risk_level"
        ),
        CheckConstraint(
            in_list(
                "policy_decision",
                "auto_approve",
                "require_agent",
                "require_supervisor",
                "deny",
            ),
            name="policy_decision",
        ),
        CheckConstraint(in_list("status", *ACTION_STATUSES), name="status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("agent_runs.id"), nullable=False)
    ticket_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("tickets.id"), nullable=False)
    action_type: Mapped[str] = mapped_column(Text, nullable=False)  # issue_refund, ...
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    # Money actions: amount converted to USD, with the rate used (decision Q2).
    amount_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    fx_rate: Mapped[Decimal | None] = mapped_column(Numeric(14, 6))
    fx_rate_date: Mapped[date | None] = mapped_column(Date)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=EMPTY_ARRAY_JSON
    )
    risk_level: Mapped[str] = mapped_column(Text, nullable=False)
    policy_decision: Mapped[str] = mapped_column(Text, nullable=False)
    policy_rule_id: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'proposed'"))
    # Params to execute: the approver's edit, else params (§14.3).
    final_params: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    executing_since: Mapped[datetime | None] = mapped_column(TZ)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    created_at: Mapped[datetime] = created_at()


class ApprovalRequest(Base):
    __tablename__ = "approval_requests"
    __table_args__ = (
        CheckConstraint(
            in_list("required_role", "agent", "senior_agent", "supervisor"), name="required_role"
        ),
        CheckConstraint(
            in_list("status", "pending", "approved", "rejected", "expired"), name="status"
        ),
        Index(
            "ix_approvals_pending",
            "status",
            "expires_at",
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_approvals_interrupt", "run_id", "interrupt_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    run_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("agent_runs.id"), nullable=False)
    interrupt_id: Mapped[str] = mapped_column(Text, nullable=False)  # LangGraph interrupt (§8.4)
    action_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("proposed_actions.id"), nullable=False, unique=True
    )
    # Lowest role that may decide (§14.2).
    required_role: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'pending'"))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id"))
    decision_reason: Mapped[str | None] = mapped_column(Text)
    edited_params: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = mapped_column(TZ, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(TZ)
    created_at: Mapped[datetime] = created_at()


class ActionExecution(Base):
    __tablename__ = "action_executions"
    __table_args__ = (
        CheckConstraint(in_list("status", "succeeded", "failed", "compensated"), name="status"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    action_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("proposed_actions.id"), nullable=False
    )
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    mcp_server: Mapped[str] = mapped_column(Text, nullable=False)
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    request: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    response: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
    executed_at: Mapped[datetime] = created_at()
