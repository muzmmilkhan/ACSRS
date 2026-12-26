"""API key request and response bodies (LLD §7.2, §17.1)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from app.core.security import rbac

# Keys are for system integrations: they may hold only what the service role may (§16.3).
ALLOWED_SCOPES = rbac.ROLE_PERMISSIONS[rbac.SERVICE]


class ApiKeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(min_length=1, max_length=len(ALLOWED_SCOPES))
    rate_limit_per_min: int = Field(default=600, ge=1, le=10_000)
    expires_at: AwareDatetime | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("name is blank")
        return v.strip()

    @field_validator("scopes")
    @classmethod
    def _scopes(cls, v: list[str]) -> list[str]:
        if not_allowed := sorted(set(v) - ALLOWED_SCOPES):
            raise ValueError(
                f"not allowed for API keys: {not_allowed}; allowed: {sorted(ALLOWED_SCOPES)}"
            )
        return sorted(set(v))

    @field_validator("expires_at")
    @classmethod
    def _expires(cls, v: datetime | None) -> datetime | None:
        if v is not None and v <= datetime.now(UTC):
            raise ValueError("expires_at is in the past")
        return v


class ApiKeyOut(BaseModel):
    """A key as listed. Never carries the secret or its hash."""

    id: uuid.UUID
    name: str
    key_prefix: str
    scopes: list[str]
    rate_limit_per_min: int
    expires_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class ApiKeyCreatedOut(ApiKeyOut):
    key: str  # the full key, shown in this response only
