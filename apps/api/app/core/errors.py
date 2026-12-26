"""Application errors and RFC 7807 problem responses (LLD §7.1, §26).

Every error leaves the API as `application/problem+json`:
`{type, title, status, detail, instance, trace_id}` plus optional extensions.
Unexpected exceptions become a 500 without internal detail; that fallback lives
in `RequestContextMiddleware`, so it keeps the request ID. A "not found" never
says whether the resource exists in another tenant.
"""

from __future__ import annotations

from typing import Any, ClassVar

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import Settings
from app.core.logging import get_logger

PROBLEM_JSON = "application/problem+json"
log = get_logger(__name__)


class AppError(Exception):
    """Base class for errors the API turns into a problem response."""

    status: ClassVar[int] = 500
    slug: ClassVar[str] = "internal"
    title: ClassVar[str] = "Internal Server Error"

    def __init__(
        self,
        detail: str | None = None,
        *,
        headers: dict[str, str] | None = None,
        **extensions: Any,
    ) -> None:
        super().__init__(detail or self.title)
        self.detail = detail
        self.headers = headers or {}
        self.extensions = extensions


class AuthError(AppError):
    status, slug, title = 401, "unauthorized", "Unauthorized"


class Forbidden(AppError):
    status, slug, title = 403, "forbidden", "Forbidden"


class NotFound(AppError):
    status, slug, title = 404, "not-found", "Not Found"


class Conflict(AppError):
    status, slug, title = 409, "conflict", "Conflict"

    def __init__(self, detail: str | None = None, *, retry_after_s: int | None = None) -> None:
        headers = {"Retry-After": str(retry_after_s)} if retry_after_s is not None else None
        super().__init__(detail, headers=headers)


class Unprocessable(AppError):
    """A well-formed request the server will not act on (bad cursor, reused idempotency key)."""

    status, slug, title = 422, "unprocessable", "Unprocessable Content"


class RateLimited(AppError):
    status, slug, title = 429, "rate-limited", "Too Many Requests"

    def __init__(
        self,
        detail: str | None = None,
        *,
        retry_after_s: int,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail, headers={**(headers or {}), "Retry-After": str(retry_after_s)})


class ServiceUnavailable(AppError):
    status, slug, title = 503, "unavailable", "Service Unavailable"


_HTTP_SLUGS = {
    400: ("bad-request", "Bad Request"),
    401: ("unauthorized", "Unauthorized"),
    403: ("forbidden", "Forbidden"),
    404: ("not-found", "Not Found"),
    405: ("method-not-allowed", "Method Not Allowed"),
    409: ("conflict", "Conflict"),
    413: ("payload-too-large", "Payload Too Large"),
    429: ("rate-limited", "Too Many Requests"),
}


def problem(
    request: Request,
    settings: Settings,
    *,
    status: int,
    slug: str,
    title: str,
    detail: str | None = None,
    headers: dict[str, str] | None = None,
    **extensions: Any,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": f"{settings.error_type_base}{slug}",
        "title": title,
        "status": status,
        "instance": request.url.path,
        "trace_id": getattr(request.state, "request_id", None),
    }
    if detail:
        body["detail"] = detail
    body.update(extensions)
    return JSONResponse(body, status_code=status, headers=headers, media_type=PROBLEM_JSON)


def install_error_handlers(app: FastAPI, settings: Settings) -> None:
    async def on_app_error(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, AppError)  # noqa: S101 - registered for AppError only
        if exc.status >= 500:
            log.error("app_error", error=exc.slug, path=request.url.path)
        return problem(
            request,
            settings,
            status=exc.status,
            slug=exc.slug,
            title=exc.title,
            detail=exc.detail,
            headers=exc.headers,
            **exc.extensions,
        )

    async def on_validation_error(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, RequestValidationError)  # noqa: S101
        errors = [
            {"loc": list(e.get("loc", ())), "msg": e.get("msg", ""), "type": e.get("type", "")}
            for e in exc.errors()
        ]  # field errors only; the rejected input values are not echoed back
        return problem(
            request,
            settings,
            status=422,
            slug="validation",
            title="Unprocessable Content",
            detail="The request body or parameters are invalid.",
            errors=errors,
        )

    async def on_http_error(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, StarletteHTTPException)  # noqa: S101
        slug, title = _HTTP_SLUGS.get(exc.status_code, ("http-error", "HTTP Error"))
        detail = exc.detail if isinstance(exc.detail, str) and exc.detail != title else None
        return problem(
            request,
            settings,
            status=exc.status_code,
            slug=slug,
            title=title,
            detail=detail,
            headers=dict(exc.headers or {}),
        )

    app.add_exception_handler(AppError, on_app_error)
    app.add_exception_handler(RequestValidationError, on_validation_error)
    app.add_exception_handler(StarletteHTTPException, on_http_error)
