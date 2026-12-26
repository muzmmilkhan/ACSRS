"""Outbound email replies (FR-INT-02, LLD §19): queued with the message, sent by a worker.

A public staff or AI reply on an email ticket (TicketService.add_in_tx) calls `queue_reply`
in the same transaction: it reserves the reply's Message-ID in `email_message_ids` (so the
customer's answer threads back) and writes `{"task": "send_email", ...}` to the outbox
(`queue:notify`). The notify worker (P1-13) calls `deliver`, which builds the email from the
database at send time: To the ticket's customer, From the mailbox the ticket's mail came to,
`In-Reply-To` the newest inbound Message-ID, `References` the thread (newest 20), and the
subject `Re: <subject> [#<number>]` so a reply that lost its headers still threads.

Delivery is at least once: a worker that crashes after sending and before acknowledging sends
again, with the same Message-ID, which most mail clients collapse.
"""

from __future__ import annotations

import asyncio
import re
import smtplib
import ssl
import uuid
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any, Final, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.core.mailaddr import ADDRESS_PATTERN
from app.db.models import Customer, EmailMailbox, EmailMessageId, Message, Outbox, Ticket
from app.db.tenant import tenant_session

NOTIFY_QUEUE: Final = "queue:notify"
MAX_REFERENCES: Final = 20
SUBJECT_TAG_RE: Final = re.compile(r"\s*\[#\d{1,18}\]")
_RE_PREFIX: Final = re.compile(r"^\s*((re|fw|fwd|aw|sv)\s*:\s*)+", re.IGNORECASE)

MAX_SUBJECT: Final = 200
_ADDRESS_RE: Final = re.compile(ADDRESS_PATTERN)

log = get_logger(__name__)


def _one_line(text: str | None) -> str:
    """Header text from stored data: no CR/LF (EmailMessage refuses them), whitespace collapsed."""
    return " ".join((text or "").split())


def is_email_reply(ticket: Ticket, message: Message) -> bool:
    return (
        ticket.channel == "email"
        and message.visibility == "public"
        and message.sender_type in ("agent", "ai")
    )


async def _reply_mailbox(db: AsyncSession, ticket: Ticket) -> uuid.UUID | None:
    """The mailbox the customer last wrote to, else the tenant's only enabled mailbox."""
    mailbox_id = await db.scalar(
        select(EmailMessageId.mailbox_id)
        .where(EmailMessageId.ticket_id == ticket.id, EmailMessageId.direction == "in")
        .order_by(EmailMessageId.created_at.desc())
        .limit(1)
    )
    if mailbox_id is not None:
        return mailbox_id
    enabled = (await db.scalars(select(EmailMailbox.id).where(EmailMailbox.enabled).limit(2))).all()
    return enabled[0] if len(enabled) == 1 else None


async def queue_reply(db: AsyncSession, ticket: Ticket, message: Message) -> str | None:
    """Reserves the reply's Message-ID and queues its delivery, in the caller's transaction.

    None (and nothing queued) when the ticket has no mailbox to answer from: an email
    ticket opened another way in a tenant with several mailboxes, or none.
    """
    mailbox_id = await _reply_mailbox(db, ticket)
    if mailbox_id is None:
        log.warning("email.not_queued", ticket_id=str(ticket.id), reason="no_mailbox")
        return None
    domain = get_settings().email_message_id_domain
    reply_id = f"{uuid.uuid4().hex}@{domain}"
    db.add(
        EmailMessageId(
            tenant_id=ticket.tenant_id,
            message_id=reply_id,
            ticket_id=ticket.id,
            mailbox_id=mailbox_id,
            direction="out",
        )
    )
    db.add(
        Outbox(
            tenant_id=ticket.tenant_id,
            topic=NOTIFY_QUEUE,
            payload={
                "task": "send_email",
                "ticket_id": str(ticket.id),
                "message_id": str(message.id),
                "email_message_id": reply_id,
            },
        )
    )
    return reply_id


@dataclass(frozen=True)
class OutgoingEmail:
    to: str
    from_address: str
    from_name: str | None
    subject: str
    body: str
    message_id: str
    in_reply_to: str | None
    references: tuple[str, ...]
    auto_generated: bool  # AI replies: Auto-Submitted, so auto-responders do not answer

    def to_mime(self) -> EmailMessage:
        mime = EmailMessage()
        mime["From"] = formataddr((_one_line(self.from_name), self.from_address))
        mime["To"] = formataddr(("", self.to))
        mime["Subject"] = _one_line(self.subject)
        mime["Message-ID"] = f"<{self.message_id}>"
        if self.in_reply_to:
            mime["In-Reply-To"] = f"<{self.in_reply_to}>"
        if self.references:
            mime["References"] = " ".join(f"<{r}>" for r in self.references)
        if self.auto_generated:
            mime["Auto-Submitted"] = "auto-generated"
        mime.set_content(self.body)
        return mime


def reply_subject(subject: str | None, number: int) -> str:
    base = _one_line(SUBJECT_TAG_RE.sub("", _RE_PREFIX.sub("", _one_line(subject))))
    base = base[:MAX_SUBJECT].rstrip() or "Your request"
    return f"Re: {base} [#{number}]"


async def build(db: AsyncSession, payload: dict[str, Any]) -> OutgoingEmail | None:
    """The email for a queued `send_email` task; None if it can no longer be sent."""
    async with db.begin():
        ticket = await db.get(Ticket, uuid.UUID(payload["ticket_id"]))
        message = await db.scalar(
            select(Message).where(Message.id == uuid.UUID(payload["message_id"]))
        )
        if ticket is None or message is None or ticket.customer_id is None:
            return None
        to = await db.scalar(select(Customer.email).where(Customer.id == ticket.customer_id))
        known = (
            await db.execute(
                select(
                    EmailMessageId.message_id,
                    EmailMessageId.direction,
                    EmailMessageId.mailbox_id,
                )
                .where(EmailMessageId.ticket_id == ticket.id)
                .order_by(EmailMessageId.created_at, EmailMessageId.message_id)
            )
        ).all()
        reply_id = payload["email_message_id"]
        inbound = [r for r in known if r.direction == "in"]
        mailbox_id = next((r.mailbox_id for r in known if r.message_id == reply_id), None)
        mailbox = await db.get(EmailMailbox, mailbox_id) if mailbox_id else None
    if not to or not _ADDRESS_RE.match(to) or mailbox is None or not mailbox.enabled:
        return None
    thread = [r.message_id for r in known if r.message_id != reply_id]
    return OutgoingEmail(
        to=to,
        from_address=mailbox.address,
        from_name=mailbox.display_name,
        subject=reply_subject(ticket.subject, ticket.number),
        body=message.body,
        message_id=reply_id,
        in_reply_to=inbound[-1].message_id if inbound else None,
        references=tuple(thread[-MAX_REFERENCES:]),
        auto_generated=message.sender_type == "ai",
    )


# ---------------------------------------------------------------- senders


class EmailSender(Protocol):
    async def send(self, email: OutgoingEmail) -> None: ...


class LogSender:
    """Development: records that a reply would be sent, without its content (PII)."""

    def __init__(self) -> None:
        self.sent: list[OutgoingEmail] = []

    async def send(self, email: OutgoingEmail) -> None:
        self.sent.append(email)
        log.info("email.sent", backend="log", message_id=email.message_id)


class SmtpSender:
    def __init__(self, settings: Settings) -> None:
        if not settings.smtp_host:
            raise ValueError("SMTP_HOST is required for EMAIL_BACKEND=smtp")
        self._settings = settings

    def _send_sync(self, email: OutgoingEmail) -> None:
        s = self._settings
        assert s.smtp_host is not None  # noqa: S101 - checked in __init__
        smtp = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_s)
        try:
            if s.smtp_starttls:
                smtp.starttls(context=ssl.create_default_context())
            if s.smtp_username and s.smtp_password is not None:
                smtp.login(s.smtp_username, s.smtp_password.get_secret_value())
            smtp.send_message(email.to_mime())
        except BaseException:
            smtp.close()
            raise
        try:
            smtp.quit()  # the message is accepted: a failure from here on must not resend it
        except (smtplib.SMTPException, OSError):
            smtp.close()

    async def send(self, email: OutgoingEmail) -> None:
        await asyncio.to_thread(self._send_sync, email)
        log.info("email.sent", backend="smtp", message_id=email.message_id)


def sender_from(settings: Settings) -> EmailSender:
    return SmtpSender(settings) if settings.email_backend == "smtp" else LogSender()


async def deliver(
    factory: async_sessionmaker[AsyncSession],
    tenant_id: uuid.UUID,
    payload: dict[str, Any],
    sender: EmailSender,
) -> bool:
    """Sends one queued reply (the notify worker's `send_email` task). False if skipped."""
    async with tenant_session(factory, tenant_id) as db:
        email = await build(db, payload)
    if email is None:
        log.warning("email.skipped", ticket_id=payload.get("ticket_id"))
        return False
    try:
        email.to_mime()  # header values that cannot be encoded: retrying will not help
    except ValueError:
        log.warning("email.unsendable", ticket_id=payload.get("ticket_id"))
        return False
    await sender.send(email)
    return True
