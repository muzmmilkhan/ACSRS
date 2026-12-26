"""Audit log reader (LLD §7.2): newest first, cursor-paginated, the caller's tenant only (RLS)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from app.api.deps import TenantDB, require
from app.db.models import AuditLog
from app.schemas.audit import AuditEntryOut, AuditPage
from app.services.audit import normalise_ip

router = APIRouter(tags=["audit"])


@router.get("/audit", response_model=AuditPage, dependencies=[Depends(require("audit:read"))])
async def list_audit(
    db: TenantDB,
    action: str | None = None,
    actor_type: str | None = None,
    actor_id: str | None = None,
    resource: str | None = None,
    resource_id: str | None = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    cursor: Annotated[int | None, Query(gt=0)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AuditPage:
    query = select(AuditLog).order_by(AuditLog.chain_seq.desc()).limit(limit + 1)
    for column, value in (
        (AuditLog.action, action),
        (AuditLog.actor_type, actor_type),
        (AuditLog.actor_id, actor_id),
        (AuditLog.resource, resource),
        (AuditLog.resource_id, resource_id),
    ):
        if value is not None:
            query = query.where(column == value)
    if from_ is not None:
        query = query.where(AuditLog.created_at >= from_)
    if to is not None:
        query = query.where(AuditLog.created_at < to)
    if cursor is not None:
        query = query.where(AuditLog.chain_seq < cursor)
    async with db.begin():
        rows = list(await db.scalars(query))
    more = len(rows) > limit
    rows = rows[:limit]
    items = [
        AuditEntryOut.model_validate(
            {**{c: getattr(r, c) for c in AuditEntryOut.model_fields}, "ip": normalise_ip(r.ip)}
        )
        for r in rows
    ]
    return AuditPage(items=items, next_cursor=rows[-1].chain_seq if more and rows else None)
