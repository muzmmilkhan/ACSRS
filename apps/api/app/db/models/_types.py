"""Column helpers shared by the model modules."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

NOW = text("now()")
GEN_UUID = text("gen_random_uuid()")
EMPTY_OBJECT = text("'{}'::jsonb")
EMPTY_ARRAY_JSON = text("'[]'::jsonb")
EMPTY_TEXT_ARRAY = text("'{}'::text[]")

TZ = DateTime(timezone=True)

QUEUES = ("billing", "technical_l2", "security", "legal", "vip", "general")
SEVERITIES = ("P1", "P2", "P3", "P4")


def uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, primary_key=True, server_default=GEN_UUID)


def tenant_fk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, ForeignKey("tenants.id"), nullable=False)


def created_at() -> Mapped[datetime]:
    return mapped_column(TZ, nullable=False, server_default=NOW)
