"""Audit log response bodies (LLD §7.2)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel


class AuditEntryOut(BaseModel):
    chain_seq: int
    tenant_id: uuid.UUID
    actor_type: str
    actor_id: str
    action: str
    resource: str
    resource_id: str | None
    details: dict[str, Any]
    ip: str | None
    trace_id: str | None
    created_at: datetime
    prev_hash: str | None
    hash: str  # with prev_hash, lets an auditor re-check the chain outside the platform


class AuditPage(BaseModel):
    items: list[AuditEntryOut]
    next_cursor: int | None  # pass as ?cursor= for the next (older) page
