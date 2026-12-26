"""Admin endpoints for API keys (LLD §7.2, §17.1). All need admin:api_keys."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from app.api.deps import Caller, TenantDB, TenantId, actor_of, require
from app.schemas.api_keys import ApiKeyCreatedOut, ApiKeyIn, ApiKeyOut
from app.services.api_keys import create_api_key, list_api_keys, revoke_api_key

router = APIRouter(prefix="/admin/api-keys", tags=["admin"])
Admin = Annotated[Caller, Depends(require("admin:api_keys"))]


@router.post("", status_code=201, response_model=ApiKeyCreatedOut)
async def create(
    request: Request, body: ApiKeyIn, caller: Admin, tenant_id: TenantId, db: TenantDB
) -> ApiKeyCreatedOut:
    row, token = await create_api_key(db, tenant_id, body, actor_of(request, caller))
    out = ApiKeyOut.model_validate(row, from_attributes=True)
    return ApiKeyCreatedOut(**out.model_dump(), key=token)


@router.get("", response_model=list[ApiKeyOut])
async def list_keys(_: Admin, db: TenantDB) -> list[ApiKeyOut]:
    return [ApiKeyOut.model_validate(r, from_attributes=True) for r in await list_api_keys(db)]


@router.delete("/{key_id}", status_code=204)
async def revoke(
    request: Request, key_id: uuid.UUID, caller: Admin, tenant_id: TenantId, db: TenantDB
) -> Response:
    await revoke_api_key(db, tenant_id, key_id, actor_of(request, caller))
    return Response(status_code=204)
