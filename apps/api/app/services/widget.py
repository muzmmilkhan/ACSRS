"""Customer chat widget: sites, anonymous sessions, and what a customer may see (LLD §16.2, §19).

- A widget site (`widget_sites`) has a public site key and the exact origins it may run on.
  POST /widget/sessions finds the site through `widget_find_site` (it has no tenant yet).
- A session is anonymous (customer_jwt comes later): a Redis HASH `session:widget:{sid}`
  holding the tenant, site, origin, the sha256 of its bearer token and the ticket it is on.
  It lives 2 h from the last use. The token is shown once, when the session is created.
- Each session is one conversation: its messages go through ChannelService with
  `external_ref = widget:{sid}`, so concurrent first messages open one ticket and a closed
  ticket's next message opens a linked follow-up (§3.2).
- Customers get public messages only, and from the ticket stream only `token`,
  `message.completed`, `status` (known statuses only) and `escalated`, with internal fields
  dropped.
- The origin check stops other websites' browsers from using a site key. It authenticates
  nothing: any non-browser client can send the right Origin. Abuse is bounded by rate limits
  (per IP, per session, per site) and, for LLM spend, by the tenant token budget (§10).
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, cast

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import WidgetSite
from app.services import audit
from app.services.audit import Actor
from app.services.tickets import TRANSITIONS

SITE_KEY_PATTERN: Final = re.compile(r"wsk_[A-Za-z0-9_-]{22,64}")
SID_PATTERN: Final = re.compile(r"[0-9a-f]{32}")
TOKEN_PREFIX: Final = "wst_"  # noqa: S105 - a prefix, not a secret


def new_site_key() -> str:
    return f"wsk_{secrets.token_urlsafe(24)}"


def thread_ref(sid: str) -> str:
    """The ticket external_ref of a session's conversation."""
    return f"widget:{sid}"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def normalise_origin(origin: str) -> str:
    """Origins compare exactly, but scheme and host are case-insensitive."""
    return origin.strip().rstrip("/").lower()


# ---------------------------------------------------------------- sites

_ORIGIN = re.compile(r"(https://[a-z0-9.-]+|http://(localhost|127\.0\.0\.1))(:[0-9]{1,5})?")


def validate_origin(origin: str) -> str:
    """An exact browser origin: https://host[:port], or http://localhost for development."""
    value = normalise_origin(origin)
    if not _ORIGIN.fullmatch(value):
        raise ValueError(f"not an origin (https://host[:port], no path): {origin!r}")
    return value


async def add_site(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    name: str,
    origins: list[str],
    actor: Actor,
) -> WidgetSite:
    """Creates a widget site in the caller's transaction (tenant-scoped session). Audited."""
    if not name.strip():
        raise ValueError("name is blank")
    if not origins:
        raise ValueError("a site needs at least one allowed origin")
    site = WidgetSite(
        tenant_id=tenant_id,
        name=name.strip(),
        site_key=new_site_key(),
        allowed_origins=sorted({validate_origin(o) for o in origins}),
    )
    db.add(site)
    await db.flush()
    await audit.append(
        db,
        tenant_id,
        actor.event(
            "widget_site.created",
            "widget_site",
            str(site.id),
            {"name": site.name, "allowed_origins": site.allowed_origins},
        ),
    )
    return site


@dataclass(frozen=True)
class Site:
    site_id: uuid.UUID
    tenant_id: uuid.UUID
    allowed_origins: tuple[str, ...]
    enabled: bool

    def allows(self, origin: str | None) -> bool:
        if not self.enabled or not origin:
            return False
        return normalise_origin(origin) in {normalise_origin(o) for o in self.allowed_origins}


async def find_site(factory: async_sessionmaker[AsyncSession], site_key: str) -> Site | None:
    if not SITE_KEY_PATTERN.fullmatch(site_key):
        return None
    async with factory() as session, session.begin():
        row = (
            await session.execute(text("SELECT * FROM widget_find_site(:key)"), {"key": site_key})
        ).first()
    if row is None:
        return None
    return Site(row.site_id, row.tenant_id, tuple(row.allowed_origins or ()), row.enabled)


# ---------------------------------------------------------------- sessions


@dataclass(frozen=True)
class WidgetSession:
    sid: str
    tenant_id: uuid.UUID
    site_id: uuid.UUID
    origin: str
    ticket_id: uuid.UUID | None


def _key(sid: str) -> str:
    return f"session:widget:{sid}"


class WidgetSessions:
    def __init__(self, redis: Redis, ttl_s: int) -> None:
        self._redis = redis
        self._ttl_s = ttl_s

    async def create(self, site: Site, origin: str) -> tuple[WidgetSession, str]:
        sid = secrets.token_hex(16)
        token = f"{TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
        fields = {
            "token_hash": _hash(token),
            "tenant_id": str(site.tenant_id),
            "site_id": str(site.site_id),
            "origin": normalise_origin(origin),
            "ticket_id": "",
        }
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.hset(_key(sid), mapping=cast("Mapping[Any, Any]", fields))
            pipe.expire(_key(sid), self._ttl_s)
            await pipe.execute()
        return _session(sid, fields), token

    async def authenticate(self, sid: str, token: str) -> WidgetSession | None:
        """The session if the token is its own; renews its TTL. None otherwise."""
        if not SID_PATTERN.fullmatch(sid) or not token.startswith(TOKEN_PREFIX):
            return None
        raw = await self._redis.hgetall(_key(sid))
        fields = {_text(k): _text(v) for k, v in raw.items()}
        if not fields or not hmac.compare_digest(fields.get("token_hash", ""), _hash(token)):
            return None
        await self._redis.expire(_key(sid), self._ttl_s)
        return _session(sid, fields)

    async def touch(self, sid: str) -> bool:
        """Renews a live session (an open WebSocket). False once it has expired."""
        return bool(await self._redis.expire(_key(sid), self._ttl_s))

    async def set_ticket(self, sid: str, ticket_id: uuid.UUID) -> None:
        # Only on a live session: never recreate an expired one without its token.
        if await self._redis.exists(_key(sid)):
            await self._redis.hset(_key(sid), "ticket_id", str(ticket_id))

    async def ticket_of(self, sid: str) -> uuid.UUID | None:
        value = await self._redis.hget(_key(sid), "ticket_id")
        return uuid.UUID(_text(value)) if value else None


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def _session(sid: str, fields: Mapping[str, str]) -> WidgetSession:
    ticket = fields.get("ticket_id") or None
    return WidgetSession(
        sid=sid,
        tenant_id=uuid.UUID(fields["tenant_id"]),
        site_id=uuid.UUID(fields["site_id"]),
        origin=fields["origin"],
        ticket_id=uuid.UUID(ticket) if ticket else None,
    )


# ---------------------------------------------------------------- customer view

_MESSAGE_FIELDS: Final = frozenset({"message_id", "body", "sender_type", "created_at", "citations"})


def customer_event(event: Mapping[str, Any]) -> dict[str, Any] | None:
    """What a customer's widget may receive of a ticket event; None to drop it."""
    name, data = event.get("event"), event.get("data") or {}
    if not isinstance(data, Mapping):
        return None
    if name == "token":
        return {"event": "token", "data": {"text": str(data.get("text", ""))}}
    if name == "message.completed":
        if data.get("visibility", "public") != "public":
            return None
        return {"event": name, "data": {k: v for k, v in data.items() if k in _MESSAGE_FIELDS}}
    if name == "status":
        status = data.get("status")
        if status not in TRANSITIONS:  # only the known ticket statuses, nothing else
            return None
        return {"event": "status", "data": {"status": status}}
    if name == "escalated":
        return {"event": "escalated", "data": {}}
    return None  # approval.pending and anything new: staff only until decided otherwise
