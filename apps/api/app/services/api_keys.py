"""Creating, listing and revoking API keys, and finding one by prefix (LLD §17.1)."""

from __future__ import annotations

import uuid

import anyio.to_thread
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import NotFound
from app.core.security.api_keys import ApiKeyRecord, new_key
from app.db.models import ApiKey
from app.schemas.api_keys import ApiKeyIn
from app.services import audit
from app.services.audit import Actor

PREFIX_ATTEMPTS = 3  # 40-bit prefixes: a collision is rare, two in a row rarer still


async def create_api_key(
    db: AsyncSession, tenant_id: uuid.UUID, body: ApiKeyIn, actor: Actor
) -> tuple[ApiKey, str]:
    """Stores a new key for the session's tenant, audited in the same transaction.

    Returns the row and the full key (shown once; never audited)."""
    async with db.begin():
        for attempt in range(PREFIX_ATTEMPTS):
            key = await anyio.to_thread.run_sync(new_key)  # argon2id hashing is CPU-bound
            row = ApiKey(
                tenant_id=tenant_id,
                name=body.name,
                key_prefix=key.prefix,
                key_hash=key.key_hash,
                scopes=body.scopes,
                rate_limit_per_min=body.rate_limit_per_min,
                expires_at=body.expires_at,
            )
            try:
                async with db.begin_nested():
                    db.add(row)
                    await db.flush()
            except IntegrityError as exc:
                if not _is_prefix_collision(exc) or attempt == PREFIX_ATTEMPTS - 1:
                    raise
                continue
            await db.refresh(row)
            details = {
                "name": row.name,
                "key_prefix": row.key_prefix,
                "scopes": list(row.scopes),
                "rate_limit_per_min": row.rate_limit_per_min,
                "expires_at": row.expires_at.isoformat() if row.expires_at else None,
            }
            await audit.append(
                db, tenant_id, actor.event("api_key.created", "api_key", str(row.id), details)
            )
            return row, key.token
    raise AssertionError("unreachable")


def _is_prefix_collision(exc: IntegrityError) -> bool:
    # asyncpg's UniqueViolationError carries the constraint name (wrapped by SQLAlchemy).
    orig = getattr(exc.orig, "__cause__", None) or exc.orig
    return getattr(orig, "constraint_name", None) == "api_keys_key_prefix_key"


async def list_api_keys(db: AsyncSession) -> list[ApiKey]:
    async with db.begin():
        rows = await db.scalars(select(ApiKey).order_by(ApiKey.created_at.desc()))
        return list(rows)


async def revoke_api_key(
    db: AsyncSession, tenant_id: uuid.UUID, key_id: uuid.UUID, actor: Actor
) -> None:
    """Revokes a key of the session's tenant, audited in the same transaction. Revoking a
    revoked key is a no-op (and is not audited again)."""
    async with db.begin():
        found = await db.scalar(select(ApiKey.id).where(ApiKey.id == key_id))
        if found is None:
            raise NotFound("API key not found")
        result = await db.execute(
            update(ApiKey)
            .where(ApiKey.id == key_id, ApiKey.revoked_at.is_(None))
            .values(revoked_at=func.now())
        )
        if result.rowcount:  # type: ignore[attr-defined]
            await audit.append(
                db, tenant_id, actor.event("api_key.revoked", "api_key", str(key_id))
            )


class PostgresApiKeyDirectory:
    """Finds a key by prefix across tenants through auth_find_api_key (migration 0005)."""

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def __call__(self, prefix: str) -> ApiKeyRecord | None:
        query = text(
            "SELECT key_id, tenant_id, key_hash, scopes, rate_limit_per_min, expires_at, "
            "revoked_at FROM auth_find_api_key(:prefix)"
        )
        async with self._factory() as session:
            row = (await session.execute(query, {"prefix": prefix})).first()
        if row is None:
            return None
        return ApiKeyRecord(
            key_id=row.key_id,
            tenant_id=row.tenant_id,
            key_hash=row.key_hash,
            scopes=tuple(row.scopes),
            rate_limit_per_min=row.rate_limit_per_min,
            expires_at=row.expires_at,
            revoked_at=row.revoked_at,
        )
