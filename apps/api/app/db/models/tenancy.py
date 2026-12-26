"""Tenancy and identity tables (LLD §4.2)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    SmallInteger,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, CITEXT, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, in_list
from app.db.models._types import (
    EMPTY_OBJECT,
    EMPTY_TEXT_ARRAY,
    TZ,
    created_at,
    tenant_fk,
    uuid_pk,
)


class Tenant(Base):
    __tablename__ = "tenants"
    __table_args__ = (CheckConstraint(in_list("region", "us", "eu"), name="region"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # Home cell, immutable (HLD §14.4).
    region: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'us'"))
    retention_months: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("24")
    )  # RULE-10
    legal_hold: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    settings: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=EMPTY_OBJECT
    )
    created_at: Mapped[datetime] = created_at()


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(in_list("status", "active", "disabled"), name="status"),
        UniqueConstraint("tenant_id", "email"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    email: Mapped[str] = mapped_column(CITEXT, nullable=False)
    display_name: Mapped[str | None] = mapped_column(Text)
    idp_subject: Mapped[str | None] = mapped_column(Text, unique=True)  # OIDC 'sub'
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'active'"))
    skills: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=EMPTY_TEXT_ARRAY
    )
    created_at: Mapped[datetime] = created_at()


class WidgetSite(Base):
    """A tenant's chat widget: the public site key it embeds and the origins it may run on."""

    __tablename__ = "widget_sites"

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    site_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    allowed_origins: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=EMPTY_TEXT_ARRAY
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = created_at()


class EmailMailbox(Base):
    """An inbound address (support@acme.example) and the tenant its mail belongs to."""

    __tablename__ = "email_mailboxes"

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    address: Mapped[str] = mapped_column(CITEXT, nullable=False, unique=True)
    display_name: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = created_at()


class Role(Base):
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)  # SMALLSERIAL
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)


class Permission(Base):
    __tablename__ = "permissions"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)  # SMALLSERIAL
    code: Mapped[str] = mapped_column(Text, nullable=False, unique=True)


class RolePermission(Base):
    __tablename__ = "role_permissions"

    role_id: Mapped[int] = mapped_column(
        SmallInteger, ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True
    )
    permission_id: Mapped[int] = mapped_column(
        SmallInteger, ForeignKey("permissions.id", ondelete="CASCADE"), primary_key=True
    )


class UserRole(Base):
    __tablename__ = "user_roles"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role_id: Mapped[int] = mapped_column(SmallInteger, ForeignKey("roles.id"), primary_key=True)


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = uuid_pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    key_prefix: Mapped[str] = mapped_column(Text, nullable=False, unique=True)  # for lookup
    key_hash: Mapped[str] = mapped_column(Text, nullable=False)  # argon2id
    scopes: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    rate_limit_per_min: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("600")
    )
    expires_at: Mapped[datetime | None] = mapped_column(TZ)
    revoked_at: Mapped[datetime | None] = mapped_column(TZ)
    created_at: Mapped[datetime] = created_at()
