"""Auth endpoints (LLD §7.2, §16.1).

- POST /auth/nonce: starts a login; returns the nonce for the IdP request and binds it to this
  browser with the `acsrp_login` cookie (10 min).
- POST /auth/token/exchange: IdP id_token -> access JWT (body) + refresh token (cookie). The
  id_token's nonce must be the one in this browser's login cookie (stops login CSRF).
- POST /auth/refresh: rotates the refresh cookie and returns a new access JWT.
- POST /auth/logout: ends the session (access token and refresh family). Works with the refresh
  cookie alone, so a user whose access token expired can still log out.
- GET  /me: the current user.

The refresh token lives only in an httpOnly, Secure, SameSite=Strict cookie scoped to the auth
path. /auth/refresh also requires an `X-Requested-With` header: a cross-site form cannot set it,
and a cross-origin script cannot send it without passing CORS.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Header, Request, Response
from sqlalchemy import select

from app.api.deps import (
    CurrentPrincipal,
    Principal,
    TenantDB,
    audit_recorder,
    authenticate_staff,
    client_ip,
    limit_auth_endpoint,
    request_id,
)
from app.core.config import Settings
from app.core.errors import AuthError, Forbidden, NotFound, ServiceUnavailable
from app.core.security.sessions import NONCE_TTL_S, SessionStore
from app.db.models import User
from app.schemas.auth import ExchangeIn, MeOut, NonceOut, TokenOut
from app.services.auth import AuthService, IssuedTokens, logout

REFRESH_COOKIE = "acsrp_refresh"
LOGIN_COOKIE = "acsrp_login"
AUTH_PATH = "/api/v1/auth"

router = APIRouter(tags=["auth"])


def auth_service(request: Request) -> AuthService:
    service: AuthService | None = request.app.state.auth_service
    if service is None:
        raise ServiceUnavailable("Authentication is not configured")
    return service


def session_store(request: Request) -> SessionStore:
    sessions: SessionStore | None = request.app.state.sessions
    if sessions is None:
        raise ServiceUnavailable("Authentication is not configured")
    return sessions


def _respond(response: Response, settings: Settings, issued: IssuedTokens) -> TokenOut:
    response.set_cookie(
        REFRESH_COOKIE,
        issued.refresh_token,
        max_age=settings.refresh_token_ttl_s,
        path=AUTH_PATH,
        secure=True,
        httponly=True,
        samesite="strict",
    )
    response.headers["Cache-Control"] = "no-store"
    return TokenOut(access_token=issued.access_token, expires_in=settings.access_token_ttl_s)


def _clearing_cookie() -> str:
    response = Response()
    _clear_cookie(response)
    return response.headers["set-cookie"]


def _clear_cookie(response: Response) -> None:
    response.delete_cookie(
        REFRESH_COOKIE, path=AUTH_PATH, secure=True, httponly=True, samesite="strict"
    )


def _require_fetch(x_requested_with: str | None) -> None:
    if not x_requested_with:
        raise Forbidden("Missing X-Requested-With header")


@router.post(
    "/auth/nonce", response_model=NonceOut, dependencies=[Depends(limit_auth_endpoint("nonce"))]
)
async def start_login(
    response: Response, service: Annotated[AuthService, Depends(auth_service)]
) -> NonceOut:
    nonce = await service.new_nonce()
    response.set_cookie(
        LOGIN_COOKIE,
        nonce,
        max_age=NONCE_TTL_S,
        path=AUTH_PATH,
        secure=True,
        httponly=True,
        samesite="strict",
    )
    response.headers["Cache-Control"] = "no-store"
    return NonceOut(nonce=nonce)


@router.post(
    "/auth/token/exchange",
    response_model=TokenOut,
    dependencies=[Depends(limit_auth_endpoint("exchange"))],
)
async def exchange(
    body: ExchangeIn,
    request: Request,
    response: Response,
    service: Annotated[AuthService, Depends(auth_service)],
    login_nonce: Annotated[str | None, Cookie(alias=LOGIN_COOKIE)] = None,
) -> TokenOut:
    issued = await service.exchange(
        body.id_token,
        nonce=login_nonce,
        tenant_hint=body.tenant_id,
        ip=client_ip(request),
        trace_id=request_id(request),
    )
    response.delete_cookie(LOGIN_COOKIE, path=AUTH_PATH, secure=True, httponly=True)
    return _respond(response, request.app.state.settings, issued)


@router.post(
    "/auth/refresh", response_model=TokenOut, dependencies=[Depends(limit_auth_endpoint("refresh"))]
)
async def refresh(
    request: Request,
    response: Response,
    service: Annotated[AuthService, Depends(auth_service)],
    refresh_token: Annotated[str | None, Cookie(alias=REFRESH_COOKIE)] = None,
    x_requested_with: Annotated[str | None, Header()] = None,
) -> TokenOut:
    _require_fetch(x_requested_with)
    if not refresh_token:
        raise AuthError("No refresh token")
    try:
        issued = await service.refresh(
            refresh_token, ip=client_ip(request), trace_id=request_id(request)
        )
    except AuthError as exc:
        # The error response is built by the handler, so carry the cookie removal on the error.
        raise AuthError(exc.detail, headers={"Set-Cookie": _clearing_cookie()}) from exc
    return _respond(response, request.app.state.settings, issued)


async def optional_principal(request: Request) -> Principal | None:
    if not request.headers.get("authorization"):
        return None
    try:
        return await authenticate_staff(request, count=False)  # logout always works
    except AuthError:
        return None  # expired or revoked: the refresh cookie can still end the session


@router.post("/auth/logout", status_code=204, dependencies=[Depends(limit_auth_endpoint("logout"))])
async def do_logout(
    request: Request,
    principal: Annotated[Principal | None, Depends(optional_principal)],
    sessions: Annotated[SessionStore, Depends(session_store)],
    refresh_token: Annotated[str | None, Cookie(alias=REFRESH_COOKIE)] = None,
    x_requested_with: Annotated[str | None, Header()] = None,
) -> Response:
    if principal is None:
        if not refresh_token:
            raise AuthError("Not logged in", headers={"WWW-Authenticate": "Bearer"})
        _require_fetch(x_requested_with)  # acting on the cookie alone: same rule as refresh
    await logout(
        sessions,
        principal,
        refresh_token,
        audit=audit_recorder(request),
        ip=client_ip(request),
        trace_id=request_id(request),
    )
    response = Response(status_code=204)
    _clear_cookie(response)
    return response


@router.get("/me", response_model=MeOut)
async def me(principal: CurrentPrincipal, db: TenantDB) -> MeOut:
    async with db.begin():
        user = await db.scalar(select(User).where(User.id == principal.user_id))
    if user is None:
        raise NotFound("User not found")
    return MeOut(
        user_id=user.id,
        tenant_id=user.tenant_id,
        email=user.email,
        display_name=user.display_name,
        roles=list(principal.roles),
        permissions=sorted(principal.permissions),
    )


jwks_router = APIRouter(tags=["auth"])


@jwks_router.get("/.well-known/jwks.json", include_in_schema=False)
async def jwks(request: Request, response: Response) -> dict[str, object]:
    keys = request.app.state.keyset
    if keys is None:
        raise ServiceUnavailable("Authentication is not configured")
    response.headers["Cache-Control"] = "public, max-age=300"
    return keys.jwks()  # type: ignore[no-any-return]
