"""Inbound email webhook (LLD §7.2, §17.3, FR-INT-02).

No staff permission: the provider adapter's HMAC signature authorises it (the RBAC route
check lists it). Answers 200 with a status for every well-signed email, including ones it
ignores (unknown mailbox, auto-reply), so the provider does not retry them forever; `401` for
a bad signature, `413` for an oversized body, `422` for a malformed payload.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import RegionLookup, region_lookup, sessionmaker_from
from app.core import webhooks
from app.core.config import Settings
from app.core.errors import AppError, ServiceUnavailable, Unprocessable
from app.core.logging import get_logger
from app.db.tenant import tenant_session
from app.schemas.email import InboundEmailIn, InboundEmailOut
from app.services import email_inbound

router = APIRouter(prefix="/channels/email", tags=["channels"])
log = get_logger(__name__)


class PayloadTooLarge(AppError):
    status, slug, title = 413, "payload-too-large", "Payload Too Large"


async def _signed_body(request: Request, settings: Settings) -> bytes:
    secrets = [
        s.get_secret_value()
        for s in (settings.email_webhook_secret, settings.email_webhook_previous_secret)
        if s is not None and s.get_secret_value().strip()
    ]
    if not secrets:
        raise ServiceUnavailable("The email channel is not configured")
    declared = request.headers.get("content-length")
    if (
        declared is not None
        and declared.isdigit()
        and int(declared) > settings.email_webhook_max_bytes
    ):
        raise PayloadTooLarge()
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > settings.email_webhook_max_bytes:
            raise PayloadTooLarge()
    webhooks.verify(
        secrets,
        request.headers.get(webhooks.TIMESTAMP_HEADER),
        request.headers.get(webhooks.SIGNATURE_HEADER),
        body,
        tolerance_s=settings.email_webhook_tolerance_s,
    )
    return body


@router.post("/inbound", response_model=InboundEmailOut)
async def inbound(
    request: Request,
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(sessionmaker_from)],
    regions: Annotated[RegionLookup, Depends(region_lookup)],
) -> InboundEmailOut:
    settings: Settings = request.app.state.settings
    body = await _signed_body(request, settings)
    try:
        mail = InboundEmailIn.model_validate_json(body)
    except ValidationError as exc:
        errors = [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()]
        raise Unprocessable("The email payload is invalid", errors=errors) from exc
    mailbox = await email_inbound.find_mailbox(factory, mail.recipient)
    if mailbox is None or not mailbox.enabled:
        log.warning("email.unknown_mailbox")  # not the address itself: it can be PII
        return InboundEmailOut(status="ignored", reason="unknown_mailbox")
    if await regions(mailbox.tenant_id) != settings.cell_region:
        log.error("email.wrong_region", tenant_id=str(mailbox.tenant_id))
        return InboundEmailOut(status="ignored", reason="other_region")
    async with tenant_session(factory, mailbox.tenant_id) as db:
        result = await email_inbound.receive(db, mailbox.tenant_id, mailbox.mailbox_id, mail)
    log.info("email.received", status=result.status, reason=result.reason)
    return InboundEmailOut(
        status=result.status,
        ticket_id=str(result.ticket_id) if result.ticket_id else None,
        reason=result.reason,
    )
