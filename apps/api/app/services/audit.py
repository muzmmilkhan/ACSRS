"""Append-only, hash-chained audit log (LLD §4.2, BR-23, FR-ADM-05).

One chain per tenant. `append` runs inside the caller's transaction, so an audit row commits or
rolls back with the change it records. It takes pg_advisory_xact_lock(hashtext('audit:' ||
tenant_id)), reads the tenant's last (chain_seq, hash) and inserts chain_seq + 1 with

    hash = sha256(prev_hash || canonical_json(row))

where prev_hash is '' for the first row and the canonical row holds every column except the
surrogate `id`. created_at is taken from the database clock after the lock, so chain order and
time order agree. `verify_chain` recomputes the chain and reports the first broken link.

Details must be plain JSON without floats, NUL or lone surrogates: JSONB must give back exactly
what was hashed (it returns 1e22 as an integer, for one). Pass amounts as strings or integers.

What the chain proves: any edit, insertion or removal inside the chain breaks it. Removing rows
at the end cannot be seen from the rows alone, and removing the oldest looks like retention, so
`verify_chain` reports the head (last seq and hash) and can check it against a head recorded
earlier outside the database (`--expect-head`; the WORM export of HLD §12 will pin heads).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import AuditLog
from app.db.tenant import tenant_session

ActorType = Literal["user", "ai", "system", "service"]


@dataclass(frozen=True)
class AuditEvent:
    actor_type: ActorType
    actor_id: str
    action: str  # tenant.bootstrapped, api_key.created, auth.login, ...
    resource: str
    resource_id: str | None = None
    details: Mapping[str, Any] = field(default_factory=dict)
    ip: str | None = None
    trace_id: str | None = None  # the request id


@dataclass(frozen=True)
class Actor:
    """Who did it, and from where. `event` builds the AuditEvent for one action."""

    type: ActorType
    id: str
    ip: str | None = None
    trace_id: str | None = None

    def event(
        self,
        action: str,
        resource: str,
        resource_id: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> AuditEvent:
        return AuditEvent(
            self.type, self.id, action, resource, resource_id, details or {}, self.ip, self.trace_id
        )


SYSTEM_BOOTSTRAP = Actor("system", "cli:bootstrap")


class InvalidAuditEvent(ValueError):
    pass


def normalise_ip(value: Any) -> str | None:
    """The address as INET stores and returns it; None if absent or not an address."""
    if value is None:
        return None
    try:
        # INET has no IPv6 zone ids (fe80::1%eth0): drop the zone, keep the address.
        return str(ipaddress.ip_interface(str(value).split("%", 1)[0]).ip)
    except ValueError:
        return None  # e.g. "unknown" when the server saw no peer address


def _no_floats(value: Any) -> None:
    if isinstance(value, float):
        raise InvalidAuditEvent("details may not hold floats (JSONB may change them); use str")
    if isinstance(value, dict):
        for v in value.values():
            _no_floats(v)
    elif isinstance(value, list | tuple):
        for v in value:
            _no_floats(v)


def _details(details: Mapping[str, Any]) -> dict[str, Any]:
    try:
        dumped = json.dumps(dict(details), allow_nan=False, sort_keys=True)
        json.dumps(dict(details), ensure_ascii=False).encode("utf-8")  # lone surrogates fail
    except (TypeError, ValueError) as exc:
        raise InvalidAuditEvent(f"details are not plain JSON: {exc}") from exc
    if "\\u0000" in dumped:
        raise InvalidAuditEvent("details contain a NUL character (JSONB rejects it)")
    _no_floats(details)
    loaded: dict[str, Any] = json.loads(dumped)  # tuples become lists, as JSONB will return
    return loaded


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def canonical(
    *,
    tenant_id: uuid.UUID,
    chain_seq: int,
    actor_type: str,
    actor_id: str,
    action: str,
    resource: str,
    resource_id: str | None,
    details: Mapping[str, Any],
    ip: str | None,
    trace_id: str | None,
    created_at: datetime,
) -> str:
    row = {
        "tenant_id": str(tenant_id),
        "chain_seq": chain_seq,
        "actor_type": actor_type,
        "actor_id": actor_id,
        "action": action,
        "resource": resource,
        "resource_id": resource_id,
        "details": dict(details),
        "ip": normalise_ip(ip),
        "trace_id": trace_id,
        "created_at": _timestamp(created_at),
    }
    return json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def chain_hash(prev_hash: str | None, canonical_row: str) -> str:
    return hashlib.sha256(((prev_hash or "") + canonical_row).encode()).hexdigest()


def row_hash(row: AuditLog) -> str:
    return chain_hash(
        row.prev_hash,
        canonical(
            tenant_id=row.tenant_id,
            chain_seq=row.chain_seq,
            actor_type=row.actor_type,
            actor_id=row.actor_id,
            action=row.action,
            resource=row.resource,
            resource_id=row.resource_id,
            details=row.details,
            ip=row.ip,
            trace_id=row.trace_id,
            created_at=row.created_at,
        ),
    )


LOCK = text("SELECT pg_advisory_xact_lock(hashtext('audit:' || :tenant_id))")
NOW = text("SELECT date_trunc('microseconds', clock_timestamp())")


async def append(session: AsyncSession, tenant_id: uuid.UUID, event: AuditEvent) -> AuditLog:
    """Adds `event` to the tenant's chain in the session's current transaction.

    The session must already be scoped to `tenant_id` (RLS) and inside a transaction.
    """
    if not session.in_transaction():
        raise RuntimeError("audit.append needs an open transaction (it commits with the change)")
    details = _details(event.details)
    await session.execute(LOCK, {"tenant_id": str(tenant_id)})
    last = (
        await session.execute(
            select(AuditLog.chain_seq, AuditLog.hash)
            .where(AuditLog.tenant_id == tenant_id)
            .order_by(AuditLog.chain_seq.desc())
            .limit(1)
        )
    ).first()
    chain_seq, prev_hash = (last.chain_seq + 1, last.hash) if last else (1, None)
    created_at: datetime = await session.scalar(NOW)
    ip = normalise_ip(event.ip)
    digest = chain_hash(
        prev_hash,
        canonical(
            tenant_id=tenant_id,
            chain_seq=chain_seq,
            actor_type=event.actor_type,
            actor_id=event.actor_id,
            action=event.action,
            resource=event.resource,
            resource_id=event.resource_id,
            details=details,
            ip=ip,
            trace_id=event.trace_id,
            created_at=created_at,
        ),
    )
    row = AuditLog(
        tenant_id=tenant_id,
        actor_type=event.actor_type,
        actor_id=event.actor_id,
        action=event.action,
        resource=event.resource,
        resource_id=event.resource_id,
        details=details,
        ip=ip,
        trace_id=event.trace_id,
        prev_hash=prev_hash,
        chain_seq=chain_seq,
        hash=digest,
        created_at=created_at,
    )
    session.add(row)
    await session.flush()
    return row


@dataclass(frozen=True)
class ChainReport:
    ok: bool
    checked: int
    first_seq: int | None  # > 1 if older rows were removed (retention)
    broken_at: int | None = None
    reason: str | None = None
    head_seq: int | None = None  # the last row: record (head_seq, head_hash) outside the DB
    head_hash: str | None = None


async def verify_chain(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    expected_head: tuple[int, str] | None = None,
) -> ChainReport:
    """Recomputes the tenant's chain in order. The session must be scoped to the tenant.

    `expected_head` is a (seq, hash) recorded earlier: that row must still be in the chain with
    that hash, which detects rows removed from the end since then.
    """
    rows = await session.stream_scalars(
        select(AuditLog)
        .where(AuditLog.tenant_id == tenant_id)
        .order_by(AuditLog.chain_seq)
        .execution_options(yield_per=500)
    )
    checked, first_seq = 0, None
    prev: AuditLog | None = None
    async for row in rows:
        if prev is None:
            first_seq = row.chain_seq
            if row.chain_seq == 1 and row.prev_hash is not None:
                return ChainReport(False, checked, first_seq, 1, "first row has a prev_hash")
        else:
            if row.chain_seq != prev.chain_seq + 1:
                return ChainReport(
                    False, checked, first_seq, row.chain_seq, f"gap after {prev.chain_seq}"
                )
            if row.prev_hash != prev.hash:
                return ChainReport(
                    False, checked, first_seq, row.chain_seq, "prev_hash does not match"
                )
        if row_hash(row) != row.hash:
            return ChainReport(False, checked, first_seq, row.chain_seq, "hash does not match")
        if expected_head is not None and row.chain_seq == expected_head[0]:
            if row.hash != expected_head[1]:
                return ChainReport(
                    False, checked, first_seq, row.chain_seq, "differs from the expected head"
                )
        checked += 1
        prev = row
    head = (prev.chain_seq, prev.hash) if prev is not None else (None, None)
    if expected_head is not None and (head[0] is None or head[0] < expected_head[0]):
        return ChainReport(False, checked, first_seq, head[0], "rows after it were removed", *head)
    if expected_head is not None and first_seq is not None and first_seq > expected_head[0]:
        return ChainReport(False, checked, first_seq, first_seq, "expected head was removed", *head)
    return ChainReport(True, checked, first_seq, None, None, *head)


# Appends one event for a tenant in its own transaction (PostgresAuditRecorder).
AuditRecorder = Callable[[uuid.UUID, AuditEvent], Awaitable[None]]


class PostgresAuditRecorder:
    """Appends one event in its own transaction, for actions whose state is not in Postgres
    (logins live in Redis), so there is no change for the audit row to commit with."""

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def __call__(self, tenant_id: uuid.UUID, event: AuditEvent) -> None:
        async with tenant_session(self._factory, tenant_id) as session, session.begin():
            await append(session, tenant_id, event)
