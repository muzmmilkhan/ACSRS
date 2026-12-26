"""Request dependencies: the principal, the tenant context and a tenant-scoped database session
(LLD §3.1, §4.3, §16).

`get_principal` verifies the Bearer access token, then checks Redis for revocation and a newer
perms_ver. The tenant is the token's `tid` claim. These are dependencies rather than ASGI
middleware so that only the routes that need a principal pay for the checks.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Annotated, Any

import structlog
from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import AuthError, Forbidden, RateLimited, ServiceUnavailable
from app.core.logging import get_logger
from app.core.rate_limit import Limit, RateLimiter, refuse, remember
from app.core.security import rbac
from app.core.security.api_keys import (
    ApiKeyAuthenticator,
    ApiKeyRecord,
    Found,
    InvalidApiKey,
    VerifierBusy,
    is_api_key,
)
from app.core.security.sessions import SessionStore
from app.core.security.tokens import AccessClaims, AccessTokens, InvalidToken
from app.db.models import Tenant
from app.db.tenant import tenant_session
from app.services.audit import Actor, AuditRecorder

# Looks up a tenant's home region; None if the tenant does not exist.
RegionLookup = Callable[[uuid.UUID], Awaitable[str | None]]
log = get_logger(__name__)


@dataclass(frozen=True)
class Principal(AccessClaims):
    """The verified caller: token claims plus the permissions its roles grant (§16.3)."""

    permissions: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def from_claims(cls, claims: AccessClaims) -> Principal:
        fields = {name: getattr(claims, name) for name in AccessClaims.__dataclass_fields__}
        return cls(**fields, permissions=rbac.permissions_for(claims.roles))


@dataclass(frozen=True)
class Caller:
    """Whoever is calling a permission-gated route: a staff user (access token) or an API key.

    Exactly one of user_id and api_key_id is set. Routes that only make sense for a person
    (/me, logout) depend on get_principal instead, which accepts access tokens only.
    """

    tenant_id: uuid.UUID
    roles: tuple[str, ...]
    permissions: frozenset[str]
    user_id: uuid.UUID | None = None
    api_key_id: uuid.UUID | None = None
    rate_limit_per_min: int | None = None  # API keys only; staff limits are global (§17.2)

    @property
    def kind(self) -> str:
        return "api_key" if self.api_key_id is not None else "user"


def _unauthorized() -> AuthError:
    return AuthError(headers={"WWW-Authenticate": "Bearer"})


def request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def audit_recorder(request: Request) -> AuditRecorder | None:
    recorder: AuditRecorder | None = getattr(request.app.state, "audit", None)
    return recorder


def actor_of(request: Request, caller: Caller) -> Actor:
    """The audit actor for a gated request: the staff user or the API key."""
    if caller.api_key_id is not None:
        return Actor(
            "service", f"api_key:{caller.api_key_id}", client_ip(request), request_id(request)
        )
    return Actor("user", str(caller.user_id), client_ip(request), request_id(request))


def client_ip(request: Request) -> str:
    # The server resolves X-Forwarded-For from trusted proxies only (FORWARDED_ALLOW_IPS).
    return request.client.host if request.client else "unknown"


async def enforce(request: Request, limit: Limit, subject: str) -> None:
    """Counts this request against `limit`; 429 when over it (LLD §17.2)."""
    limiter: RateLimiter | None = request.app.state.rate_limiter
    if limiter is None:
        return
    decision = await limiter.hit(limit, subject)
    if decision is None:
        return  # Redis down: fail open
    if not decision.allowed:
        log.info("rate_limit.exceeded", scope=limit.scope)
        raise refuse(decision, "Rate limit exceeded")
    remember(request.state, decision)


def _failure_limit(request: Request) -> Limit:
    settings: Settings = request.app.state.settings
    return Limit("auth_fail_ip", settings.rate_limit_auth_fail_ip_per_min)


async def _guard_bad_keys(request: Request) -> None:
    """429 before the key lookup if this IP sent too many malformed or unknown keys."""
    limiter: RateLimiter | None = request.app.state.rate_limiter
    if limiter is None:
        return
    decision = await limiter.peek(_failure_limit(request), client_ip(request))
    if decision is not None and not decision.allowed:
        log.info("rate_limit.exceeded", scope="auth_fail_ip")
        raise refuse(decision, "Too many failed authentications")


async def _count_bad_key(request: Request) -> None:
    limiter: RateLimiter | None = request.app.state.rate_limiter
    if limiter is not None:
        await limiter.hit(_failure_limit(request), client_ip(request))


def limit_auth_endpoint(endpoint: str) -> Callable[[Request], Awaitable[None]]:
    """Route dependency: `rate_limit_auth_ip_per_min` per client IP for this auth endpoint."""

    async def dependency(request: Request) -> None:
        settings: Settings = request.app.state.settings
        limit = Limit("auth_ip", settings.rate_limit_auth_ip_per_min)
        await enforce(request, limit, f"{endpoint}:{client_ip(request)}")

    return dependency


def _bearer(request: Request) -> str:
    scheme, _, credentials = request.headers.get("authorization", "").partition(" ")
    credentials = credentials.strip()
    if scheme.lower() != "bearer" or not credentials:
        raise _unauthorized()
    return credentials


async def get_principal(request: Request) -> Principal:
    """The staff user behind an access token. API keys are refused here (401)."""
    return await authenticate_staff(request, count=True)


async def authenticate_staff(request: Request, *, count: bool) -> Principal:
    """get_principal; `count=False` skips the staff rate limit (logout must always work)."""
    if (cached := getattr(request.state, "principal", None)) is not None:
        return cached  # type: ignore[no-any-return]
    tokens: AccessTokens | None = request.app.state.access_tokens
    sessions: SessionStore | None = request.app.state.sessions
    if tokens is None or sessions is None:
        raise ServiceUnavailable("Authentication is not configured")
    credentials = _bearer(request)
    # Access tokens are not counted as failures: checking one is cheap, forging one is not
    # feasible, and expired tokens are routine (counting them locked out shared office IPs).
    try:
        claims = tokens.verify(credentials)
    except InvalidToken as exc:
        log.info("auth.access_token_rejected", reason=str(exc))
        raise _unauthorized() from exc
    try:
        revoked, perms_ver = await sessions.access_state(
            claims.jti, claims.user_id, claims.family_id
        )
    except Exception as exc:  # Redis down: fail closed
        log.warning("auth.session_store_unavailable", error_type=type(exc).__name__)
        raise ServiceUnavailable("Authentication is unavailable") from exc
    # Logged out, session revoked or ended, or roles changed since issue.
    if revoked or claims.perms_ver < perms_ver:
        raise _unauthorized()
    if count:
        settings: Settings = request.app.state.settings
        limit = Limit("user", settings.rate_limit_staff_per_min)
        await enforce(request, limit, str(claims.user_id))
    principal = Principal.from_claims(claims)
    request.state.principal = principal
    structlog.contextvars.bind_contextvars(user_id=str(claims.user_id))
    return principal


async def _api_key_caller(request: Request, token: str) -> Caller:
    authenticator: ApiKeyAuthenticator | None = request.app.state.api_keys
    if authenticator is None:
        raise ServiceUnavailable("API keys are not configured")
    await _guard_bad_keys(request)
    try:
        found = await authenticator.find(token)
        record = (
            found.record
            if authenticator.is_verified(found)
            else await _verify_counted(request, authenticator, found)
        )
    except InvalidApiKey as exc:
        log.info("auth.api_key_rejected", reason=exc.reason)
        if exc.reason in ("malformed", "unknown"):
            await _count_bad_key(request)  # revoked or expired keys are not attacks
        raise _unauthorized() from exc
    except VerifierBusy as exc:
        log.warning("auth.api_key_verifier_busy")
        raise ServiceUnavailable(
            "Authentication is busy, retry shortly", headers={"Retry-After": "1"}
        ) from exc
    except RateLimited:
        raise
    except Exception as exc:  # database down: fail closed
        log.warning("auth.api_key_lookup_unavailable", error_type=type(exc).__name__)
        raise ServiceUnavailable("Authentication is unavailable") from exc
    structlog.contextvars.bind_contextvars(api_key_id=str(record.key_id))
    await enforce(request, Limit("api_key", record.rate_limit_per_min), str(record.key_id))
    return Caller(
        tenant_id=record.tenant_id,
        roles=(rbac.SERVICE,),
        # Scopes are checked at creation; intersect again in case the matrix has since shrunk.
        permissions=frozenset(record.scopes) & rbac.ROLE_PERMISSIONS[rbac.SERVICE],
        api_key_id=record.key_id,
        rate_limit_per_min=record.rate_limit_per_min,
    )


async def _verify_counted(
    request: Request, authenticator: ApiKeyAuthenticator, found: Found
) -> ApiKeyRecord:
    """Runs argon2 for an uncached key, counted per (key prefix, IP) before it runs.

    Recording the attempt first (not after a failure) closes the race where a burst of wrong
    secrets all pass a check before any is counted. A correct secret's attempt is forgotten.
    Keyed by prefix and IP, so an attacker guessing at a key locks out only themselves.
    """
    limiter: RateLimiter | None = request.app.state.rate_limiter
    if limiter is None:
        return await authenticator.verify(found)
    limit = _failure_limit(request)
    subject = f"{found.record.key_id}:{client_ip(request)}"
    attempt = await limiter.hit(limit, subject)
    if attempt is not None and not attempt.allowed:
        log.info("rate_limit.exceeded", scope="auth_fail_ip")
        raise refuse(attempt, "Too many failed authentications")
    record = await authenticator.verify(found)  # raises on a wrong secret: the attempt stays
    if attempt is not None:
        await limiter.forget(limit, subject, attempt.member)
    return record


async def get_caller(request: Request) -> Caller:
    """The caller of a permission-gated route: an API key (`acsrp_...`) or a staff access token."""
    if (cached := getattr(request.state, "caller", None)) is not None:
        return cached  # type: ignore[no-any-return]
    token = _bearer(request)
    if is_api_key(token):
        caller = await _api_key_caller(request, token)
    else:
        p = await get_principal(request)
        caller = Caller(p.tenant_id, p.roles, p.permissions, user_id=p.user_id)
    request.state.caller = caller
    return caller


REQUIRED_PERMISSIONS = "__acsrp_permissions__"


def require(*perms: str) -> Callable[..., Awaitable[Caller]]:
    """Route dependency: the principal must hold every permission in `perms` (§16.4).

    @router.get("/tickets", dependencies=[Depends(require("tickets:read"))])
    async def list_tickets(caller: Annotated[Caller, Depends(require("tickets:read"))]): ...
    """
    if not perms:
        raise ValueError("require() needs at least one permission")
    rbac.missing(frozenset(), *perms)  # unknown codes fail at import time, not per request

    async def dependency(caller: Annotated[Caller, Depends(get_caller)]) -> Caller:
        rbac.ensure(caller.permissions, *perms)
        return caller

    marked: Any = dependency
    setattr(marked, REQUIRED_PERMISSIONS, perms)  # read by the route coverage test
    return dependency


def sessionmaker_from(request: Request) -> async_sessionmaker[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] | None = request.app.state.db_sessionmaker
    if factory is None:
        raise ServiceUnavailable("The database is not configured")
    return factory


class TenantRegions:
    """Caches tenant regions. A tenant's region is immutable (HLD §14.4), so entries never go
    stale; unknown tenants are not cached, so a tenant created later is found."""

    def __init__(self, factory: async_sessionmaker[AsyncSession], max_size: int = 10_000) -> None:
        self._factory = factory
        self._max_size = max_size
        self._regions: dict[uuid.UUID, str] = {}

    async def __call__(self, tenant_id: uuid.UUID) -> str | None:
        if (region := self._regions.get(tenant_id)) is not None:
            return region
        # RLS on tenants shows the app only the row of the tenant its transaction is scoped to.
        async with tenant_session(self._factory, tenant_id) as session:
            region = await session.scalar(select(Tenant.region).where(Tenant.id == tenant_id))
        if region is not None and len(self._regions) < self._max_size:
            self._regions[tenant_id] = region
        return region


def region_lookup(request: Request) -> RegionLookup:
    lookup: RegionLookup | None = request.app.state.tenant_regions
    if lookup is None:
        raise ServiceUnavailable("The database is not configured")
    return lookup


async def current_tenant(
    request: Request,
    caller: Annotated[Caller, Depends(get_caller)],
    regions: Annotated[RegionLookup, Depends(region_lookup)],
) -> uuid.UUID:
    """The caller's tenant, checked against this cell's region. Binds it to the log context."""
    tenant_id = caller.tenant_id
    settings: Settings = request.app.state.settings
    region = await regions(tenant_id)
    if region is None:
        raise _unauthorized()
    if region != settings.cell_region:
        # Residency: a tenant's data lives only in its home cell (HLD §14.4).
        raise Forbidden("This tenant is served from another region")
    structlog.contextvars.bind_contextvars(tenant_id=str(tenant_id))
    return tenant_id


async def tenant_db(
    tenant_id: Annotated[uuid.UUID, Depends(current_tenant)],
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(sessionmaker_from)],
) -> AsyncIterator[AsyncSession]:
    """A session scoped to the caller's tenant. Services own the transactions (§3.1)."""
    async with tenant_session(factory, tenant_id) as session:
        yield session


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]
CurrentCaller = Annotated[Caller, Depends(get_caller)]
TenantId = Annotated[uuid.UUID, Depends(current_tenant)]
TenantDB = Annotated[AsyncSession, Depends(tenant_db)]
