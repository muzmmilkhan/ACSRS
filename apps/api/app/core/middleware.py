"""Request middleware: request IDs, the 500 fallback and one access-log line per request.

LLD §20.1 (log format), §7.1 (RFC 7807 errors).
"""

from __future__ import annotations

import re
import time
import uuid

import structlog
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import PROBLEM_JSON
from app.core.logging import get_logger
from app.core.rate_limit import STATE_KEY as RATE_LIMIT_STATE

REQUEST_ID_HEADER = "x-request-id"
_VALID_ID = re.compile(r"[A-Za-z0-9._-]{8,64}")
_QUIET_PATHS = frozenset({"/healthz", "/readyz"})
log = get_logger("access")


def route_template(scope: Scope) -> str:
    """The matched route's full template ("/api/v1/tickets/{ticket_id}"), or "unmatched".

    FastAPI 0.168 keeps included routers' routes without the include prefix in
    scope["route"]; the effective route context has the full path.
    """
    context = (scope.get("fastapi") or {}).get("effective_route_context")
    path = getattr(context, "path", None) or getattr(scope.get("route"), "path", None)
    return path or "unmatched"


class RequestContextMiddleware:
    """Pure ASGI middleware (no BaseHTTPMiddleware, so streaming and WebSockets are untouched).

    - Accepts a well-formed `X-Request-ID` from the caller or generates one.
    - Binds it to the structlog context and to `request.state.request_id`, and returns it
      in the response header, including on 500 responses.
    - Turns an unhandled exception into an RFC 7807 500 without internal detail, and logs it
      once with the request context (the server then logs nothing extra).
    - Adds X-RateLimit-* headers from the request's rate-limit decision (LLD §17.2).
    - Logs method, route template, status and latency. Never bodies, query strings or raw
      paths of unmatched routes (they can carry IDs or PII).
    """

    def __init__(self, app: ASGIApp, error_type_base: str) -> None:
        self.app = app
        self.error_type_base = error_type_base

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = dict(scope.get("headers") or []).get(REQUEST_ID_HEADER.encode(), b"").decode()
        request_id = incoming if _VALID_ID.fullmatch(incoming) else uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        status = 500
        started = False
        start = time.perf_counter()

        async def send_with_id(message: Message) -> None:
            nonlocal status, started
            if message["type"] == "http.response.start":
                started = True
                status = message["status"]
                headers = list(message.get("headers", []))
                headers.append((REQUEST_ID_HEADER.encode(), request_id.encode()))
                decision = scope["state"].get(RATE_LIMIT_STATE)
                present = {k.lower() for k, _ in headers}
                if decision is not None and b"x-ratelimit-limit" not in present:
                    headers.extend(
                        (k.lower().encode(), v.encode()) for k, v in decision.headers().items()
                    )
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception as exc:
            log.exception("unhandled_error", error_type=type(exc).__name__)
            if started:
                raise  # too late for a clean response; the server closes the connection
            response = JSONResponse(
                {
                    "type": f"{self.error_type_base}internal",
                    "title": "Internal Server Error",
                    "status": 500,
                    "instance": scope.get("path", ""),
                    "trace_id": request_id,
                },
                status_code=500,
                media_type=PROBLEM_JSON,
            )
            await response(scope, receive, send_with_id)
        finally:
            path = route_template(scope)
            if path not in _QUIET_PATHS:
                log.info(
                    "http.request",
                    method=scope.get("method"),
                    path=path,
                    status=status,
                    latency_ms=round((time.perf_counter() - start) * 1000, 1),
                )
            structlog.contextvars.clear_contextvars()
