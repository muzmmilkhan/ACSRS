"""CORS for the widget endpoints only (LLD §16.2).

The widget runs on customers' own sites, so `/api/v1/widget/*` answers cross-origin requests
from any origin, without credentials (no cookies: sessions use bearer tokens). Which origins
may actually use a site is checked by the endpoints: a session is created only from one of
the site's allowed_origins, and later requests must come from the session's origin. Every
other path keeps the browser's same-origin default.
"""

from __future__ import annotations

from typing import Final

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

ALLOW_HEADERS: Final = "Authorization, Content-Type, Idempotency-Key"
EXPOSE_HEADERS: Final = (
    "Retry-After, X-RateLimit-Limit, X-RateLimit-Remaining, X-Request-ID, Idempotent-Replayed"
)


class WidgetCorsMiddleware:
    def __init__(self, app: ASGIApp, prefix: str) -> None:
        self.app = app
        self.prefix = prefix.rstrip("/") + "/"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(self.prefix):
            await self.app(scope, receive, send)
            return
        origin = Headers(scope=scope).get("origin")
        if origin is None:
            await self.app(scope, receive, send)
            return
        if scope["method"] == "OPTIONS":
            await send(
                {
                    "type": "http.response.start",
                    "status": 204,
                    "headers": [
                        (b"access-control-allow-origin", origin.encode("latin-1")),
                        (b"access-control-allow-methods", b"GET, POST"),
                        (b"access-control-allow-headers", ALLOW_HEADERS.encode()),
                        (b"access-control-max-age", b"600"),
                        (b"vary", b"Origin"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        async def send_with_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Access-Control-Allow-Origin"] = origin
                headers["Access-Control-Expose-Headers"] = EXPOSE_HEADERS
                headers.append("Vary", "Origin")
            await send(message)

        await self.app(scope, receive, send_with_cors)
