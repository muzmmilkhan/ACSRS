"""Customer chat widget endpoints (LLD §7.2, §16.2, §19, FR-INT-01).

No staff permissions: a widget session authorises these routes (the RBAC route check lists
them). The session token travels as `Authorization: Bearer wst_...` on REST calls and as the
first WebSocket message, never in a URL. Requests that carry an Origin must come from the
session's origin. "Talk to a human" (POST .../handoff) comes with escalation (P1-29).
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Depends, Header, Query, Request, Response, WebSocket
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.websockets import WebSocketDisconnect, WebSocketState

from app.api import pagination
from app.api.deps import RegionLookup, client_ip, enforce, region_lookup, sessionmaker_from
from app.core import events, idempotency
from app.core.config import Settings
from app.core.errors import AuthError, Forbidden, ServiceUnavailable
from app.core.logging import get_logger
from app.core.rate_limit import Limit, RateLimiter, refuse
from app.db.tenant import tenant_session
from app.schemas.widget import (
    SessionIn,
    SessionOut,
    WidgetMessageIn,
    WidgetMessageOut,
    WidgetMessagePage,
    WsAuth,
)
from app.services import tickets
from app.services.channels import InboundMessage, ingest
from app.services.widget import (
    WidgetSession,
    WidgetSessions,
    customer_event,
    find_site,
    normalise_origin,
    thread_ref,
)

router = APIRouter(prefix="/widget", tags=["widget"])
ws_router = APIRouter(tags=["widget"])
log = get_logger(__name__)

# WebSocket close codes (4000-4999 are the application's).
WS_UNAUTHORIZED, WS_FORBIDDEN, WS_TOO_MANY, WS_UNAVAILABLE = 4401, 4403, 4429, 1011
MAX_AUTH_FRAME = 1024  # characters; the auth message is small


def _redis(app: Any) -> Redis:
    redis: Redis | None = getattr(app.state, "redis", None)
    if redis is None:
        raise ServiceUnavailable("Chat is not available")
    return redis


def _sessions(app: Any) -> WidgetSessions:
    settings: Settings = app.state.settings
    return WidgetSessions(_redis(app), settings.widget_session_ttl_s)


def _bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise AuthError(headers={"WWW-Authenticate": "Bearer"})
    return token.strip()


def _failure_limit(app: Any) -> Limit:
    settings: Settings = app.state.settings
    return Limit("widget_fail_ip", settings.rate_limit_auth_fail_ip_per_min)


async def widget_session(request: Request, sid: str) -> WidgetSession:
    """Route dependency: the widget session named in the path, proven by its bearer token.

    Failed checks count per IP (like bad API keys); an IP over the limit gets 429 before
    the session lookup.
    """
    limiter: RateLimiter | None = request.app.state.rate_limiter
    ip = client_ip(request)
    if limiter is not None:
        decision = await limiter.peek(_failure_limit(request.app), ip)
        if decision is not None and not decision.allowed:
            raise refuse(decision, "Too many failed authentications")
    try:
        session = await _sessions(request.app).authenticate(sid, _bearer(request))
    except RedisError as exc:
        raise ServiceUnavailable("Chat is not available") from exc
    if session is None:
        if limiter is not None:
            await limiter.hit(_failure_limit(request.app), ip)
        raise AuthError(headers={"WWW-Authenticate": "Bearer"})
    origin = request.headers.get("origin")
    if origin is not None and normalise_origin(origin) != session.origin:
        raise Forbidden("This session belongs to another site")
    structlog.contextvars.bind_contextvars(tenant_id=str(session.tenant_id))
    return session


Session = Annotated[WidgetSession, Depends(widget_session)]
Factory = Annotated[async_sessionmaker[AsyncSession], Depends(sessionmaker_from)]


@router.post("/sessions", status_code=201, response_model=SessionOut)
async def create_session(
    request: Request,
    body: SessionIn,
    factory: Factory,
    regions: Annotated[RegionLookup, Depends(region_lookup)],
) -> SessionOut:
    """An anonymous chat session for a widget site, from one of its allowed origins."""
    settings: Settings = request.app.state.settings
    await enforce(
        request,
        Limit("widget_session_ip", settings.rate_limit_widget_session_create_ip_per_min),
        client_ip(request),
    )
    origin = request.headers.get("origin")
    site = await find_site(factory, body.site_key)
    # One answer for unknown, disabled and wrong-origin keys: no probing which keys exist.
    if site is None or not site.allows(origin) or origin is None:
        raise Forbidden("This site key cannot be used from this page")
    if await regions(site.tenant_id) != settings.cell_region:
        raise Forbidden("This site is served from another region")
    await enforce(
        request,
        Limit("widget_site_sessions", settings.rate_limit_widget_site_sessions_per_min),
        str(site.site_id),
    )
    try:
        session, token = await _sessions(request.app).create(site, origin)
    except RedisError as exc:
        raise ServiceUnavailable("Chat is not available") from exc
    return SessionOut(
        session_id=session.sid,
        token=token,
        expires_in_s=settings.widget_session_ttl_s,
        heartbeat_s=settings.ws_heartbeat_s,
    )


async def _limit_messages(request: Request, session: WidgetSession) -> None:
    settings: Settings = request.app.state.settings
    ip = client_ip(request)
    await enforce(request, Limit("widget_ip", settings.rate_limit_widget_ip_per_min), ip)
    await enforce(request, Limit("widget_ip", settings.rate_limit_widget_ip_per_day, 86_400), ip)
    await enforce(
        request,
        Limit("widget_session", settings.rate_limit_widget_session_per_min),
        session.sid,
    )


@router.post("/sessions/{sid}/messages", status_code=201, response_model=WidgetMessageOut)
async def send_message(
    request: Request,
    body: WidgetMessageIn,
    session: Session,
    factory: Factory,
    key: Annotated[str | None, Header(alias=idempotency.HEADER)] = None,
) -> Response:
    """The customer's message: opens the conversation's ticket or continues it."""
    await _limit_messages(request, session)

    async def run() -> tuple[int, WidgetMessageOut]:
        async with tenant_session(factory, session.tenant_id) as db:
            done = await ingest(
                db,
                session.tenant_id,
                InboundMessage(
                    channel="chat", body=body.body, external_ref=thread_ref(session.sid)
                ),
            )
        if done.ticket.id != session.ticket_id:
            await _move_session(request.app, session.sid, done.ticket.id)
        return 201, WidgetMessageOut.model_validate(done.message)

    return await idempotency.once(
        request,
        tenant_id=session.tenant_id,
        principal_id=f"widget:{session.sid}",
        key=key,
        payload=body,
        run=run,
    )


async def _move_session(app: Any, sid: str, ticket_id: uuid.UUID) -> None:
    redis = _redis(app)
    try:
        await _sessions(app).set_ticket(sid, ticket_id)
    except RedisError:
        log.warning("widget.session_update_failed")
    await events.publish(
        redis, events.session_channel(sid), events.SESSION_TICKET, {"ticket_id": str(ticket_id)}
    )


@router.get("/sessions/{sid}/messages", response_model=WidgetMessagePage)
async def history(
    session: Session,
    factory: Factory,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> WidgetMessagePage:
    """The whole conversation, oldest first, public messages only (for reconnects).

    Spans every ticket of the session's thread: a closed ticket and its follow-ups.
    """
    after = pagination.decode(cursor) if cursor is not None else None
    async with tenant_session(factory, session.tenant_id) as db:
        rows = await tickets.list_thread_messages(
            db, channel="chat", external_ref=thread_ref(session.sid), limit=limit + 1, after=after
        )
    more, rows = len(rows) > limit, rows[:limit]
    return WidgetMessagePage(
        items=[WidgetMessageOut.model_validate(m) for m in rows],
        next_cursor=pagination.encode(rows[-1].created_at, rows[-1].id) if more else None,
    )


# ---------------------------------------------------------------- WebSocket


@ws_router.websocket("/ws/widget/{sid}")
async def stream(websocket: WebSocket, sid: str) -> None:
    """Streams the conversation's events. The first message must be {"type":"auth","token"}.

    Closes with 4401 (bad or expired session), 4403 (wrong origin), 4429 (too many connects
    from this IP, or too many open sockets for this session) or 1011 (no Redis).
    Sends {"event":"ready"} once subscribed and {"event":"resync"} when the conversation moved
    to another ticket: the client then refetches history (events published in between are
    not replayed). Sends {"event":"ping"} every heartbeat and renews the session meanwhile.
    """
    app = websocket.app
    settings: Settings = app.state.settings
    redis: Redis | None = getattr(app.state, "redis", None)
    if redis is None:
        await websocket.close(code=WS_UNAVAILABLE)
        return
    limiter: RateLimiter | None = app.state.rate_limiter
    ip = websocket.client.host if websocket.client else "unknown"
    if limiter is not None:
        decision = await limiter.hit(
            Limit("widget_ws_ip", settings.rate_limit_widget_ws_ip_per_min), ip
        )
        if decision is not None and not decision.allowed:
            await websocket.close(code=WS_TOO_MANY)
            return
    await websocket.accept()
    session = await _ws_authenticate(websocket, sid, settings)
    if session is None:
        return
    lease = Lease(redis, sid, settings)
    try:
        open_now = await lease.take()
    except RedisError:
        await _close(websocket, WS_UNAVAILABLE)
        return
    try:
        if open_now > settings.ws_max_per_session:
            await _close(websocket, WS_TOO_MANY)
            return
        await _serve(websocket, redis, sid, settings, lease)
    finally:
        try:
            await lease.release()
        except RedisError:
            log.warning("widget.ws_slot_release_failed")  # the lease lapses by itself


class Lease:
    """One open socket of a session: a ZSET `ws:conn:{sid}` member scored by its expiry.

    Renewed every heartbeat; a socket whose server died stops renewing and stops counting
    within two heartbeats, so a restart cannot lock a customer out of their own chat.
    """

    def __init__(self, redis: Redis, sid: str, settings: Settings) -> None:
        self._redis, self._key = redis, f"ws:conn:{sid}"
        self._member = uuid.uuid4().hex
        self._hold_s = 2 * settings.ws_heartbeat_s + 5
        self._ttl_s = settings.widget_session_ttl_s

    async def take(self) -> int:
        """Adds this socket and returns how many live sockets the session has, this included."""
        now = time.time()
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.zremrangebyscore(self._key, "-inf", now)
            pipe.zadd(self._key, {self._member: now + self._hold_s})
            pipe.zcard(self._key)
            pipe.expire(self._key, self._ttl_s)
            result = await pipe.execute()
        return int(result[2])

    async def renew(self) -> None:
        await self._redis.zadd(self._key, {self._member: time.time() + self._hold_s})

    async def release(self) -> None:
        await self._redis.zrem(self._key, self._member)


async def _serve(
    websocket: WebSocket, redis: Redis, sid: str, settings: Settings, lease: Lease
) -> None:
    sessions = WidgetSessions(redis, settings.widget_session_ttl_s)
    pubsub = redis.pubsub()
    try:
        await pubsub.subscribe(events.session_channel(sid))
        ticket = await sessions.ticket_of(sid)
        if ticket is not None:
            await pubsub.subscribe(events.ticket_channel(ticket))
        await websocket.send_json({"event": "ready", "data": {}})
        pump = asyncio.create_task(_pump(websocket, pubsub, sessions, sid, ticket, settings, lease))
        drain = asyncio.create_task(_drain(websocket))
        done, pending = await asyncio.wait({pump, drain}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, (WebSocketDisconnect, RedisError)):
                log.error("widget.ws_failed", error_type=type(exc).__name__)
    except (RedisError, WebSocketDisconnect):
        pass
    finally:
        try:
            await pubsub.aclose()
        except RedisError:
            pass
        await _close(websocket, WS_UNAVAILABLE)


async def _ws_authenticate(
    websocket: WebSocket, sid: str, settings: Settings
) -> WidgetSession | None:
    try:
        frame = await asyncio.wait_for(websocket.receive(), settings.ws_auth_timeout_s)
        raw = frame.get("text")
        if frame["type"] != "websocket.receive" or not isinstance(raw, str):
            raise ValueError("not a text frame")
        if len(raw) > MAX_AUTH_FRAME:
            raise ValueError("auth frame too large")
        auth = WsAuth.model_validate(json.loads(raw))
    except (TimeoutError, ValueError, ValidationError, WebSocketDisconnect, RuntimeError):
        await _close(websocket, WS_UNAUTHORIZED)
        return None
    try:
        session = await WidgetSessions(
            websocket.app.state.redis, settings.widget_session_ttl_s
        ).authenticate(sid, auth.token)
    except RedisError:
        await _close(websocket, WS_UNAVAILABLE)
        return None
    if session is None:
        await _close(websocket, WS_UNAUTHORIZED)
        return None
    origin = websocket.headers.get("origin")
    if origin is None or normalise_origin(origin) != session.origin:
        await _close(websocket, WS_FORBIDDEN)  # browsers always send Origin on WebSockets
        return None
    return session


async def _close(websocket: WebSocket, code: int) -> None:
    """Closes unless either side already has; never raises (a peer may be gone)."""
    if (
        websocket.application_state != WebSocketState.CONNECTED
        or websocket.client_state != WebSocketState.CONNECTED
    ):
        return
    try:
        await websocket.close(code=code)
    except (RuntimeError, WebSocketDisconnect):
        pass


async def _drain(websocket: WebSocket) -> None:
    """Reads (and ignores) client frames until the client goes away."""
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return


async def _pump(
    websocket: WebSocket,
    pubsub: Any,
    sessions: WidgetSessions,
    sid: str,
    ticket: uuid.UUID | None,
    settings: Settings,
    lease: Lease,
) -> None:
    next_beat = time.monotonic() + settings.ws_heartbeat_s
    while True:
        message = await pubsub.get_message(
            ignore_subscribe_messages=True, timeout=min(1.0, settings.ws_heartbeat_s)
        )
        if message is not None:
            try:
                ticket = await _forward(websocket, pubsub, message, ticket)
            except (AttributeError, KeyError, TypeError, ValueError):
                log.warning("widget.bad_event")  # a malformed publish: skip it, keep streaming
        if time.monotonic() >= next_beat:
            if not await sessions.touch(sid):
                await _close(websocket, WS_UNAUTHORIZED)  # the session expired
                return
            await lease.renew()
            await websocket.send_json({"event": "ping", "data": {}})
            next_beat = time.monotonic() + settings.ws_heartbeat_s


async def _forward(
    websocket: WebSocket, pubsub: Any, message: dict[str, Any], ticket: uuid.UUID | None
) -> uuid.UUID | None:
    event = json.loads(message["data"])
    if not isinstance(event, dict):
        return ticket
    channel = message["channel"]
    channel = channel.decode() if isinstance(channel, bytes) else channel
    if channel.startswith("ws:session:"):
        if event.get("event") == events.SESSION_TICKET:
            moved = uuid.UUID(str(event["data"]["ticket_id"]))
            if moved != ticket:
                if ticket is not None:
                    await pubsub.unsubscribe(events.ticket_channel(ticket))
                await pubsub.subscribe(events.ticket_channel(moved))
                await websocket.send_json({"event": "resync", "data": {}})
                return moved
        return ticket
    if ticket is not None and channel == events.ticket_channel(ticket):
        visible = customer_event(event)
        if visible is not None:
            await websocket.send_json(visible)
    return ticket
