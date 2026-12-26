"""Widget request/response bodies (LLD §7.2, §16.2)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas.tickets import MessageIn


class SessionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site_key: Annotated[str, StringConstraints(min_length=1, max_length=100)]


class SessionOut(BaseModel):
    session_id: str
    token: str  # shown once; send as `Authorization: Bearer <token>` and in the WS auth message
    expires_in_s: int  # renewed on every use
    heartbeat_s: float


class WidgetMessageIn(MessageIn):
    pass


class WidgetMessageOut(BaseModel):
    """What a customer sees of a message: no ticket internals, no staff ids."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    sender_type: str
    body: str
    created_at: datetime


class WidgetMessagePage(BaseModel):
    items: list[WidgetMessageOut]
    next_cursor: str | None


class WsAuth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Annotated[str, Field(pattern="^auth$")]
    token: Annotated[str, StringConstraints(max_length=200)]
