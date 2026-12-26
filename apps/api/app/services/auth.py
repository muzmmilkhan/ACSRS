"""Staff authentication: id_token exchange, refresh rotation, logout (LLD §16.1, FR-ADM-01).

Invite-only: a tenant admin creates the user (email + roles) first. The first login with a
verified email binds the IdP subject to that user; later logins match on the subject. A login that
matches no invitation is refused, and nothing is created by logging in.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import bindparam, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import AppError, AuthError, Forbidden, ServiceUnavailable
from app.core.logging import get_logger
from app.core.security.oidc import IdpUnavailable, InvalidIdToken, OidcVerifier
from app.core.security.sessions import RefreshRejected, RefreshSession, SessionStore
from app.core.security.tokens import AccessClaims, AccessTokens
from app.db.models import Role, User, UserRole
from app.db.tenant import tenant_session
from app.services import audit
from app.services.audit import Actor, AuditEvent, AuditRecorder

log = get_logger(__name__)

NO_ACCESS = "This account has no access to ACSRP"
RegionLookup = Callable[[uuid.UUID], Awaitable[str | None]]


class TenantChoiceRequired(AppError):
    """The email is invited to several tenants; the client must pass one of `tenant_ids`."""

    status, slug, title = 409, "tenant-choice-required", "Conflict"

    def __init__(self, tenant_ids: list[uuid.UUID]) -> None:
        super().__init__(
            "This account is invited to several tenants; choose one with tenant_id",
            tenant_ids=sorted(str(t) for t in tenant_ids),
        )


@dataclass(frozen=True)
class Candidate:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    status: str
    bound: bool  # already bound to an IdP subject (then it is this login's subject)


@dataclass(frozen=True)
class StaffUser:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    status: str
    roles: list[str]


@dataclass(frozen=True)
class IssuedTokens:
    access_token: str
    claims: AccessClaims
    refresh_token: str


LoginEvent = Callable[["StaffUser"], AuditEvent]  # builds the auth.login event for the user


class StaffDirectory(Protocol):
    async def find(self, subject: str, email: str | None) -> list[Candidate]: ...

    async def activate(
        self,
        candidate: Candidate,
        *,
        subject: str,
        name: str | None,
        login_event: LoginEvent,
    ) -> StaffUser | None:
        """Binds the subject on first login and audits the login in the same transaction."""
        ...

    async def load(self, user_id: uuid.UUID, tenant_id: uuid.UUID) -> StaffUser | None: ...


def choose_candidate(
    candidates: list[Candidate], *, email_verified: bool, tenant_hint: uuid.UUID | None
) -> Candidate:
    """Picks the user a login is for. Raises Forbidden or TenantChoiceRequired."""
    bound = [c for c in candidates if c.bound]
    if bound:  # idp_subject is unique, so at most one
        chosen = bound[0]
        if tenant_hint is not None and tenant_hint != chosen.tenant_id:
            raise Forbidden(NO_ACCESS)
        return chosen
    if not email_verified:  # an unverified email must not claim an invitation
        raise Forbidden(NO_ACCESS)
    invites = [c for c in candidates if tenant_hint is None or c.tenant_id == tenant_hint]
    if not invites:
        raise Forbidden(NO_ACCESS)
    if len(invites) > 1:
        # The caller proved they own the email (verified), so its tenant ids are theirs to see.
        raise TenantChoiceRequired([c.tenant_id for c in invites])
    return invites[0]


class PostgresStaffDirectory:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def find(self, subject: str, email: str | None) -> list[Candidate]:
        query = text(
            "SELECT user_id, tenant_id, status, bound FROM auth_find_staff(:subject, :email)"
        ).bindparams(bindparam("email", type_=User.__table__.c.email.type))
        async with self._factory() as session:
            rows = (await session.execute(query, {"subject": subject, "email": email})).all()
        return [Candidate(r.user_id, r.tenant_id, r.status, r.bound) for r in rows]

    async def _load(self, session: AsyncSession, user_id: uuid.UUID) -> StaffUser | None:
        user = await session.get(User, user_id)
        if user is None:
            return None
        roles = await session.scalars(
            select(Role.name)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user_id)
        )
        return StaffUser(user.id, user.tenant_id, user.status, sorted(roles))

    async def activate(
        self,
        candidate: Candidate,
        *,
        subject: str,
        name: str | None,
        login_event: LoginEvent,
    ) -> StaffUser | None:
        async with tenant_session(self._factory, candidate.tenant_id) as session:
            try:
                async with session.begin():
                    if not candidate.bound:
                        bound = await session.execute(
                            update(User)
                            .where(User.id == candidate.user_id, User.idp_subject.is_(None))
                            .values(idp_subject=subject)
                        )
                        if bound.rowcount != 1:  # type: ignore[attr-defined]
                            return None  # bound by a concurrent login of another subject
                        if name:
                            await session.execute(
                                update(User)
                                .where(User.id == candidate.user_id, User.display_name.is_(None))
                                .values(display_name=name)
                            )
                    user = await self._load(session, candidate.user_id)
                    if user is None:
                        return None
                    stored = await session.scalar(
                        select(User.idp_subject).where(User.id == candidate.user_id)
                    )
                    if stored != subject:
                        return None
                    # Same transaction as the binding: neither commits without the other.
                    await audit.append(session, candidate.tenant_id, login_event(user))
                    return user
            except IntegrityError:  # subject already bound to another user
                return None

    async def load(self, user_id: uuid.UUID, tenant_id: uuid.UUID) -> StaffUser | None:
        async with tenant_session(self._factory, tenant_id) as session, session.begin():
            return await self._load(session, user_id)


class AuthService:
    def __init__(
        self,
        *,
        oidc: OidcVerifier,
        directory: StaffDirectory,
        tokens: AccessTokens,
        sessions: SessionStore,
        regions: RegionLookup,
        cell_region: str,
        audit: AuditRecorder,
    ) -> None:
        self.audit = audit
        self.oidc = oidc
        self.directory = directory
        self.tokens = tokens
        self.sessions = sessions
        self.regions = regions
        self.cell_region = cell_region

    async def _rotate_or_refuse(
        self, refresh_token: str, ip: str | None = None, trace_id: str | None = None
    ) -> tuple[str, RefreshSession]:
        try:
            return await self.sessions.rotate(refresh_token)
        except RefreshRejected as exc:
            if exc.outcome == "reuse":
                log.warning("auth.refresh_reuse_detected")  # the family is now revoked
                await self._audit_reuse(refresh_token, ip, trace_id)
            raise AuthError("Invalid refresh token") from exc

    async def _audit_reuse(self, refresh_token: str, ip: str | None, trace_id: str | None) -> None:
        """Best effort: the family is already revoked, which is what protects the user."""
        try:
            family = await self.sessions.family_of(refresh_token)
            if family is None:
                return
            # One row per family: further replays add nothing to the evidence.
            ttl = self.sessions.refresh_ttl_s
            if not await self.sessions.first_reuse_report(family.family_id, ttl):
                return
            actor = Actor("user", str(family.user_id), ip, trace_id)
            await self.audit(
                family.tenant_id,
                actor.event("auth.refresh_reuse_detected", "session", family.family_id),
            )
        except Exception as exc:
            log.error(
                "audit.write_failed", action="auth.refresh_reuse_detected", error=type(exc).__name__
            )

    async def _check_region(self, tenant_id: uuid.UUID) -> None:
        region = await self.regions(tenant_id)
        if region is None:
            raise Forbidden(NO_ACCESS)
        if region != self.cell_region:
            raise Forbidden("This tenant is served from another region")

    async def _issue(self, user: StaffUser, session: tuple[str, str] | None = None) -> IssuedTokens:
        """Access token for the user; `session` is (family id, refresh token), new if None."""
        perms_ver = await self.sessions.perms_ver(user.user_id)
        family_id, refresh_token = session or await self.sessions.start(
            user.user_id, user.tenant_id
        )
        access, claims = self.tokens.issue(
            user_id=user.user_id,
            tenant_id=user.tenant_id,
            roles=user.roles,
            perms_ver=perms_ver,
            family_id=family_id,
        )
        return IssuedTokens(access, claims, refresh_token)

    async def new_nonce(self) -> str:
        return await self.sessions.new_nonce()

    async def exchange(
        self,
        id_token: str,
        *,
        nonce: str | None,
        tenant_hint: uuid.UUID | None,
        ip: str | None = None,
        trace_id: str | None = None,
    ) -> IssuedTokens:
        """`nonce` comes from the browser's login cookie (set by /auth/nonce), so an id_token
        obtained by someone else cannot be exchanged in this browser (login CSRF)."""
        if not nonce or not await self.sessions.nonce_is_live(nonce):
            raise AuthError("Login expired; start again")
        try:
            idt = await self.oidc.verify(id_token, nonce=nonce)
        except IdpUnavailable as exc:
            log.warning("auth.idp_unavailable", error_type=str(exc))
            raise ServiceUnavailable("The identity provider is unavailable") from exc
        except InvalidIdToken as exc:
            log.info("auth.id_token_rejected", reason=str(exc))
            raise AuthError("Invalid id_token") from exc
        candidates = await self.directory.find(idt.subject, idt.email)
        chosen = choose_candidate(
            candidates, email_verified=idt.email_verified, tenant_hint=tenant_hint
        )
        if chosen.status != "active":
            raise Forbidden(NO_ACCESS)
        await self._check_region(chosen.tenant_id)
        # Nonce and id_token are used up only once the login will go ahead, so a 409 (choose a
        # tenant) can be retried; a replay of a refused login gains nothing.
        if not await self.sessions.consume_login(nonce, id_token, idt.exp):
            log.warning("auth.id_token_replayed")
            raise AuthError("Invalid id_token")

        def login_event(user: StaffUser) -> AuditEvent:
            return Actor("user", str(user.user_id), ip, trace_id).event(
                "auth.login",
                "user",
                str(user.user_id),
                {"first_login": not chosen.bound, "roles": sorted(user.roles)},
            )

        # The login is audited with the binding, before tokens exist: if the write fails, the
        # login is refused and the binding rolled back (FR-ADM-05).
        try:
            user = await self.directory.activate(
                chosen, subject=idt.subject, name=idt.name, login_event=login_event
            )
        except AppError:
            raise
        except Exception as exc:
            log.error("audit.write_failed", action="auth.login", error=type(exc).__name__)
            raise ServiceUnavailable("Login is unavailable, retry shortly") from exc
        if user is None or user.status != "active":
            raise Forbidden(NO_ACCESS)
        issued = await self._issue(user)
        log.info(
            "auth.login",
            user_id=str(user.user_id),
            tenant_id=str(user.tenant_id),
            first_login=not chosen.bound,
        )
        return issued

    async def refresh(
        self, refresh_token: str, *, ip: str | None = None, trace_id: str | None = None
    ) -> IssuedTokens:
        # Check the user before rotating: if the database fails here, the token is not used up,
        # and the client's retry is not mistaken for a replay.
        peeked = await self.sessions.peek(refresh_token)
        if peeked is None:
            # Unknown, already used or revoked. rotate() records a replay (revoking the family).
            await self._rotate_or_refuse(refresh_token, ip, trace_id)
            raise AuthError("Invalid refresh token")
        user = await self.directory.load(peeked.user_id, peeked.tenant_id)
        if user is None or user.status != "active":
            await self.sessions.revoke_family(peeked.family_id)
            raise AuthError("Invalid refresh token")
        await self._check_region(user.tenant_id)
        new_refresh, session = await self._rotate_or_refuse(refresh_token, ip, trace_id)
        if session.family_id != peeked.family_id:  # cannot happen: the family is in the token
            raise AuthError("Invalid refresh token")
        issued = await self._issue(user, (session.family_id, new_refresh))
        log.info("auth.refresh", user_id=str(user.user_id), tenant_id=str(user.tenant_id))
        return issued


async def logout(
    sessions: SessionStore,
    claims: AccessClaims | None,
    refresh_token: str | None,
    *,
    audit: AuditRecorder | None = None,
    ip: str | None = None,
    trace_id: str | None = None,
) -> None:
    """Ends the session. Revoking the family also stops every access token issued from it.

    Works with a valid access token, with the refresh cookie alone (the access token may have
    expired), or both. A refresh cookie of another user is ignored.
    """
    user_id = claims.user_id if claims is not None else None
    tenant_id = claims.tenant_id if claims is not None else None
    family_id = claims.family_id if claims is not None else None
    if claims is not None:
        await sessions.revoke_access(claims.jti, claims.exp)
        await sessions.revoke_family(claims.family_id)
    if refresh_token:
        family = await sessions.family_of(refresh_token)
        if family is not None and (claims is None or family.user_id == claims.user_id):
            await sessions.revoke_family(family.family_id)
            user_id, tenant_id, family_id = family.user_id, family.tenant_id, family.family_id
    log.info("auth.logout", user_id=str(user_id) if user_id else None)
    if audit is not None and user_id is not None and tenant_id is not None:
        try:  # best effort: logout must always succeed, the session is already revoked
            await audit(
                tenant_id,
                Actor("user", str(user_id), ip, trace_id).event(
                    "auth.logout", "session", family_id
                ),
            )
        except Exception as exc:
            log.error("audit.write_failed", action="auth.logout", error=type(exc).__name__)
