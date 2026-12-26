"""Tenant scoping for database sessions (LLD §4.3).

A session made by `tenant_session()` carries its tenant in `session.info`. Every transaction
it begins runs `set_config('app.tenant_id', <tenant>, true)` first, so the RLS policies see the
tenant for the whole transaction, including ones a service starts after a commit. The setting is
transaction-local: a pooled connection never carries one tenant's id into another's request.

A session without a tenant sets nothing, and RLS then matches no rows (fails closed).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, SessionTransaction

TENANT_KEY = "tenant_id"
SET_TENANT = text("SELECT set_config('app.tenant_id', :tenant_id, true)")


def tenant_session(factory: async_sessionmaker[AsyncSession], tenant_id: uuid.UUID) -> AsyncSession:
    """A session whose every transaction is scoped to `tenant_id`."""
    if not isinstance(tenant_id, uuid.UUID):  # a str here could carry SQL-looking garbage
        raise TypeError("tenant_id must be a UUID")
    return factory(info={TENANT_KEY: tenant_id})


@event.listens_for(Session, "after_begin")
def _scope_transaction(
    session: Session, transaction: SessionTransaction, connection: Connection
) -> None:
    tenant_id: Any = session.info.get(TENANT_KEY)
    if tenant_id is not None:
        connection.execute(SET_TENANT, {"tenant_id": str(tenant_id)})
