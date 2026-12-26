"""Auth request and response bodies (LLD §7.2, §16.1)."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field


class ExchangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id_token: str = Field(min_length=1, max_length=8192)
    # The nonce is not sent here: it comes from the `acsrp_login` cookie set by /auth/nonce.
    tenant_id: uuid.UUID | None = None  # needed only if the email is invited to several tenants


class NonceOut(BaseModel):
    nonce: str  # pass as `nonce` in the IdP authorization request


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "Bearer"  # noqa: S105 - the OAuth token type, not a secret
    expires_in: int


class MeOut(BaseModel):
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    display_name: str | None
    roles: list[str]
    permissions: list[str]
