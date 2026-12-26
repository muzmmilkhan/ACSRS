"""Signed inbound webhooks (LLD §17.3): HMAC-SHA256 plus a timestamp window against replays.

The sender sends `X-ACSRP-Timestamp: <unix seconds>` and
`X-ACSRP-Signature: v1=<hex hmac_sha256(secret, "<timestamp>.<raw body>")>`. Several `v1=`
values (comma-separated) are allowed, so a sender can sign with the old and new secret during
a rotation; the receiver also accepts its previous secret.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from collections.abc import Sequence
from typing import Final

from app.core.errors import AuthError

TIMESTAMP_HEADER: Final = "X-ACSRP-Timestamp"
SIGNATURE_HEADER: Final = "X-ACSRP-Signature"


def sign(secret: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return f"v1={mac.hexdigest()}"


def verify(
    secrets: Sequence[str],
    timestamp: str | None,
    signature: str | None,
    body: bytes,
    *,
    tolerance_s: int,
    now: float | None = None,
) -> None:
    """Raises AuthError unless one of `secrets` signed this body within the window."""
    if (
        not timestamp
        or not signature
        or not (timestamp.isascii() and timestamp.isdigit())
        or len(timestamp) > 12
    ):
        raise AuthError("Missing or malformed webhook signature")
    sent = int(timestamp)
    if abs((now if now is not None else time.time()) - sent) > tolerance_s:
        raise AuthError("Webhook timestamp outside the allowed window")
    offered = [
        part.strip().removeprefix("v1=")
        for part in signature.split(",")
        if part.strip().startswith("v1=")
    ]
    for secret in secrets:
        expected = sign(secret, sent, body).removeprefix("v1=").encode()
        if any(
            hmac.compare_digest(expected, value.encode("utf-8", "replace")) for value in offered
        ):
            return
    raise AuthError("Invalid webhook signature")
