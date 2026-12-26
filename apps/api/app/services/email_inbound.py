"""Inbound email: from a verified webhook payload to a ticket message (FR-INT-02, LLD §3.2).

Threading. Every Message-ID the platform sees or sends is kept in `email_message_ids` with its
ticket. A reply joins the ticket of its In-Reply-To, else of its newest known References entry,
else of a `[#<number>]` tag in the subject; and only if it comes from that ticket's customer
(case-insensitive). Any other sender opens a new ticket: knowing a Message-ID or a ticket
number must not let someone write into another customer's conversation. A closed ticket's
reply goes to its follow-up (ChannelService).

Dedup and loops. The same Message-ID twice (provider retries) is a no-op, under a lock per
(tenant, Message-ID). Auto-replies and bounces are ignored and not stored, so two
auto-responders cannot ping-pong through a ticket.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Final

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Customer, EmailMailbox, EmailMessageId, Ticket
from app.schemas.email import InboundEmailIn
from app.services import audit, channels
from app.services.audit import Actor
from app.services.channels import MAX_BODY, InboundMessage
from app.services.tickets import CustomerRef

SUBJECT_TAG: Final = re.compile(r"\[#(\d{1,18})\]")
_AUTO_PRECEDENCE: Final = frozenset({"bulk", "junk", "list", "auto_reply"})
_BOUNCE_SENDERS: Final = re.compile(r"^(mailer-daemon|postmaster)@", re.IGNORECASE)
_QUOTE_HEADERS: Final = (
    re.compile(r"^On .{1,300}wrote:\s*$"),
    re.compile(r"^-{2,}\s*Original Message\s*-{2,}\s*$", re.IGNORECASE),
    re.compile(r"^_{10,}\s*$"),  # Outlook's separator before "From: ..."
)


@dataclass(frozen=True)
class Mailbox:
    mailbox_id: uuid.UUID
    tenant_id: uuid.UUID
    enabled: bool


@dataclass(frozen=True)
class Received:
    status: str  # created | added | duplicate | ignored
    ticket_id: uuid.UUID | None = None
    reason: str | None = None


async def find_mailbox(factory: async_sessionmaker[AsyncSession], address: str) -> Mailbox | None:
    async with factory() as session, session.begin():
        row = (
            await session.execute(
                text("SELECT * FROM email_find_mailbox(:address)"), {"address": address.strip()}
            )
        ).first()
    return Mailbox(row.mailbox_id, row.tenant_id, row.enabled) if row is not None else None


# ---------------------------------------------------------------- parsing


def message_id(value: str) -> str:
    """A Message-ID without angle brackets or whitespace (how it is stored and compared)."""
    return value.strip().strip("<>").strip()


def references(mail: InboundEmailIn) -> list[str]:
    """Candidate parent ids, best first: In-Reply-To, then References newest to oldest."""
    # A References entry may carry several ids (a raw header value): flatten, oldest first.
    chain = [part for raw in mail.references for part in raw.split()]
    found: list[str] = []
    for part in ([mail.in_reply_to] if mail.in_reply_to else []) + list(reversed(chain)):
        mid = message_id(part)
        if mid and mid not in found:
            found.append(mid)
    return found


def is_auto_reply(mail: InboundEmailIn) -> bool:
    headers = {k.strip().lower(): v.strip().lower() for k, v in mail.headers.items()}
    if (headers.get("auto-submitted") or "no") != "no":
        return True
    if headers.get("precedence") in _AUTO_PRECEDENCE:
        return True
    if "x-autoreply" in headers or "x-autorespond" in headers:
        return True
    return bool(_BOUNCE_SENDERS.match(mail.from_address))


class _TextExtractor(HTMLParser):
    _BLOCKS: Final = frozenset(
        {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: object) -> None:
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "head"):
            self._skip = max(0, self._skip - 1)
        elif tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def strip_quoted(body: str) -> str:
    """Drops the quoted earlier conversation under a reply; keeps the text if nothing is left."""
    lines = body.splitlines()
    cut = len(lines)
    for i, line in enumerate(lines):
        if any(p.match(line.strip()) for p in _QUOTE_HEADERS):
            cut = i
            break
    else:
        # A trailing block of "> " lines.
        j = len(lines)
        while j > 0 and (not lines[j - 1].strip() or lines[j - 1].lstrip().startswith(">")):
            j -= 1
        if j < len(lines) and any(line.lstrip().startswith(">") for line in lines[j:]):
            cut = j
    kept = "\n".join(lines[:cut]).strip()
    return kept or body.strip()


def body_of(mail: InboundEmailIn) -> str:
    raw = mail.text if mail.text and mail.text.strip() else html_to_text(mail.html or "")
    return strip_quoted(raw.replace("\r\n", "\n"))[:MAX_BODY]


# ---------------------------------------------------------------- receiving


async def _lock(db: AsyncSession, key: str) -> None:
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key})


async def _thread_ticket(db: AsyncSession, mail: InboundEmailIn) -> Ticket | None:
    candidates = references(mail)
    if candidates:
        rows = (
            await db.execute(
                select(EmailMessageId.message_id, EmailMessageId.ticket_id).where(
                    EmailMessageId.message_id.in_(candidates)
                )
            )
        ).all()
        by_id = {r.message_id: r.ticket_id for r in rows}
        for mid in candidates:
            if mid in by_id:
                return await db.get(Ticket, by_id[mid])
    if mail.subject and (tag := SUBJECT_TAG.search(mail.subject)):
        found: Ticket | None = await db.scalar(
            select(Ticket).where(Ticket.number == int(tag.group(1)), Ticket.channel == "email")
        )
        return found
    return None


async def _same_customer(db: AsyncSession, ticket: Ticket, sender: str) -> bool:
    if ticket.customer_id is None:
        return False
    email = await db.scalar(select(Customer.email).where(Customer.id == ticket.customer_id))
    return email is not None and email.lower() == sender.strip().lower()


async def add_mailbox(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    address: str,
    display_name: str | None,
    actor: Actor,
) -> EmailMailbox:
    """Registers an inbound address for the tenant, in the caller's transaction. Audited."""
    address = address.strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", address):
        raise ValueError(f"not an email address: {address!r}")
    mailbox = EmailMailbox(tenant_id=tenant_id, address=address, display_name=display_name)
    db.add(mailbox)
    await db.flush()
    await audit.append(
        db,
        tenant_id,
        actor.event("email_mailbox.created", "email_mailbox", str(mailbox.id), {}),
    )
    return mailbox


async def receive(
    db: AsyncSession, tenant_id: uuid.UUID, mailbox_id: uuid.UUID, mail: InboundEmailIn
) -> Received:
    """Stores one inbound email in one transaction (tenant-scoped session)."""
    mid = message_id(mail.message_id)
    if not mid:
        return Received("ignored", reason="no_message_id")
    async with db.begin():
        await _lock(db, f"email:{tenant_id}:{mid}")
        seen = await db.scalar(
            select(EmailMessageId.ticket_id).where(EmailMessageId.message_id == mid)
        )
        if seen is not None:
            return Received("duplicate", seen)
        if is_auto_reply(mail):
            return Received("ignored", reason="auto_reply")
        body = body_of(mail)
        attachments = [a.model_dump() for a in mail.attachments]
        if not body.strip() and not attachments:
            return Received("ignored", reason="empty")
        thread = await _thread_ticket(db, mail)
        joins = thread is not None and await _same_customer(db, thread, mail.from_address)
        done = await channels.ingest_in_tx(
            db,
            tenant_id,
            InboundMessage(
                channel="email",
                body=body,
                customer=CustomerRef(email=mail.from_address),
                subject=mail.subject,
                ticket_id=thread.id if joins and thread is not None else None,
                attachments=attachments,
                metadata={
                    "email": {
                        "message_id": mid,
                        "from": mail.from_address,
                        **({"from_name": mail.from_name} if mail.from_name else {}),
                        "mailbox_id": str(mailbox_id),
                        **({"other_sender_in_thread": True} if thread and not joins else {}),
                    }
                },
            ),
        )
        db.add(
            EmailMessageId(
                tenant_id=tenant_id,
                message_id=mid,
                ticket_id=done.ticket.id,
                mailbox_id=mailbox_id,
                direction="in",
            )
        )
        await db.flush()
        return Received("created" if done.created else "added", done.ticket.id)
