"""Operator commands. Run from apps/api:

  uv run python -m app.cli bootstrap --tenant-name "Acme" --admin-email admin@acme.test
  uv run python -m app.cli audit-verify --tenant-id <uuid>   # exit 3 if the chain is broken
  uv run python -m app.cli widget-site --tenant-id <uuid> --name Shop --origin https://shop.example
  uv run python -m app.cli email-mailbox --tenant-id <uuid> --address support@acme.example
  uv run python -m app.cli dlq list [--limit 50]       # dead-lettered jobs, newest first
  uv run python -m app.cli dlq requeue (--task-id <id> | --all)

`bootstrap` creates a tenant and invites its first admin, so the first person can log in (staff
accounts are invite-only, LLD §16.1). Later users are invited by that admin. It connects with
MIGRATION_DATABASE_URL (else DATABASE_URL): the owner role, since app_role cannot create tenants.
It is idempotent and atomic: everything is created in one transaction, and a run with the same
tenant name and email reports the existing rows. Downgrading migration 0004 removes every role
assignment, so run this again after re-seeding.

`widget-site` creates a chat widget site and prints its public site key; `--origin` (repeat it)
lists the exact origins the widget may run on (LLD §16.2).

`dlq` reads the dead-letter queue (REDIS_URL, LLD §18.2). `requeue` sends a job back to its
queue with the same arguments and removes it from the list; fix the cause first. Requeuing a
dead agent job does not undo its fallback: the ticket stays with a person (`mode = human`).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import uuid
from dataclasses import dataclass
from typing import Any

import redis
import redis.asyncio as aioredis
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.logging import get_logger
from app.core.security.rbac import ADMIN
from app.core.security.sessions import SessionStore
from app.db.models import Role, Tenant, User, UserRole
from app.db.tenant import SET_TENANT
from app.services import audit, email_inbound, widget
from app.services.audit import SYSTEM_BOOTSTRAP, Actor
from app.workers import dlq
from app.workers.queues import ROUTES

CLI_WIDGET_SITE = Actor("system", "cli:widget-site")
CLI_EMAIL_MAILBOX = Actor("system", "cli:email-mailbox")

log = get_logger("app.cli")


EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


@dataclass(frozen=True)
class Bootstrapped:
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    created: bool  # a new tenant and admin
    promoted: bool  # an existing user was given the admin role


async def bootstrap(
    factory: async_sessionmaker[AsyncSession],
    *,
    tenant_name: str,
    region: str,
    admin_email: str,
    display_name: str | None = None,
) -> Bootstrapped:
    """Creates the tenant and its first admin in one transaction, or reports them if they exist.

    Raises ValueError for anything the operator must resolve.
    """
    email = admin_email.strip()
    if not EMAIL.fullmatch(email):
        raise ValueError("admin email is not a valid email address")
    name = tenant_name.strip()
    if not name:
        raise ValueError("tenant name is empty")

    async with factory() as session, session.begin():
        # One bootstrap per tenant name at a time (tenants.name is not unique).
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('bootstrap:' || lower(:name)))"),
            {"name": name},
        )
        role_id = await session.scalar(select(Role.id).where(Role.name == ADMIN))
        if role_id is None:
            raise ValueError("roles are not seeded: run `alembic upgrade head` first")

        existing = (
            await session.scalars(select(Tenant).where(func.lower(Tenant.name) == name.lower()))
        ).all()
        for tenant in existing:
            await _scope(session, tenant.id)
            user = await session.scalar(select(User).where(func.lower(User.email) == email.lower()))
            if user is None:
                continue
            if tenant.region != region:
                raise ValueError(f"tenant {tenant.id} exists in region {tenant.region}")
            if user.status != "active":
                raise ValueError(f"user {user.id} is {user.status}; not granting admin")
            promoted = await _grant_admin(session, user.id, role_id)
            if promoted:
                await audit.append(
                    session,
                    tenant.id,
                    SYSTEM_BOOTSTRAP.event(
                        "user.role_granted", "user", str(user.id), {"role": ADMIN}
                    ),
                )
            return Bootstrapped(tenant.id, user.id, created=False, promoted=promoted)
        if existing:
            raise ValueError(
                f"{len(existing)} tenant(s) named {name!r} exist without this admin; "
                "invite them from the existing admin, or use another name"
            )

        tenant_id = uuid.uuid4()
        session.add(Tenant(id=tenant_id, name=name, region=region))
        await session.flush()
        await _scope(session, tenant_id)  # users and user_roles are FORCEd: scope this tenant
        user = User(tenant_id=tenant_id, email=email, display_name=display_name)
        session.add(user)
        await session.flush()
        await _grant_admin(session, user.id, role_id)
        user_id = user.id
        await audit.append(
            session,
            tenant_id,
            SYSTEM_BOOTSTRAP.event(
                "tenant.bootstrapped",
                "tenant",
                str(tenant_id),
                {"region": region, "admin_user_id": str(user_id), "role": ADMIN},
            ),
        )
    log.info("bootstrap.tenant_created", tenant_id=str(tenant_id), user_id=str(user_id))
    return Bootstrapped(tenant_id, user_id, created=True, promoted=False)


async def _scope(session: AsyncSession, tenant_id: uuid.UUID) -> None:
    await session.execute(SET_TENANT, {"tenant_id": str(tenant_id)})


async def _grant_admin(session: AsyncSession, user_id: uuid.UUID, role_id: int) -> bool:
    """Adds the admin role if missing. True if it was added."""
    present = await session.scalar(
        select(UserRole).where(UserRole.user_id == user_id, UserRole.role_id == role_id)
    )
    if present is not None:
        return False
    session.add(UserRole(user_id=user_id, role_id=role_id))
    await session.flush()
    return True


async def _bump_perms_ver(user_id: uuid.UUID) -> str | None:
    """Stops the user's current access tokens (their roles changed). Returns a problem or None."""
    url = os.environ.get("REDIS_URL")
    if not url:
        return "REDIS_URL is not set"
    try:
        client = aioredis.from_url(url)
        try:
            await SessionStore(client, refresh_ttl_s=1).bump_perms_ver(user_id)
        finally:
            await client.aclose()
    except Exception as exc:  # the DB change is committed: report it, don't fail
        return f"Redis failed ({type(exc).__name__})"
    return None


def _database_url() -> str:
    url = os.environ.get("MIGRATION_DATABASE_URL")
    if url:
        return url
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("Set MIGRATION_DATABASE_URL (the owner role)")
    print(
        "warning: MIGRATION_DATABASE_URL is not set; using DATABASE_URL, which must be the "
        "owner role (app_role cannot create tenants)",
        file=sys.stderr,
    )
    return url


async def _run_bootstrap(args: argparse.Namespace) -> int:
    engine = create_async_engine(_database_url())
    try:
        result = await bootstrap(
            async_sessionmaker(engine, expire_on_commit=False),
            tenant_name=args.tenant_name,
            region=args.region,
            admin_email=args.admin_email,
            display_name=args.display_name,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        # No traceback: it can carry the connection URL or the email.
        print(f"error: database error ({type(exc).__name__}); nothing was changed", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
    problem = await _bump_perms_ver(result.user_id) if result.promoted else None
    if problem:
        print(
            f"warning: the promotion is saved, but {problem}, so the user's current access "
            "tokens keep their old roles until they expire (up to 15 min)",
            file=sys.stderr,
        )
    state = "created" if result.created else ("promoted" if result.promoted else "already exists")
    print(f"tenant {result.tenant_id} / admin {result.user_id} ({state})")
    return 0


async def _run_widget_site(args: argparse.Namespace) -> int:
    try:
        tenant_id = uuid.UUID(args.tenant_id)
        for origin in args.origin:
            widget.validate_origin(origin)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    engine = create_async_engine(_database_url())
    try:
        async with async_sessionmaker(engine)() as session, session.begin():
            await _scope(session, tenant_id)  # widget_sites is FORCEd: scope this tenant
            site = await widget.add_site(
                session, tenant_id, name=args.name, origins=args.origin, actor=CLI_WIDGET_SITE
            )
            key, origins = site.site_key, site.allowed_origins
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        print(f"error: database error ({type(exc).__name__}); nothing was changed", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
    print(f"site key: {key}")  # public: embed it in the widget snippet
    print(f"origins: {', '.join(origins)}")
    return 0


async def _run_email_mailbox(args: argparse.Namespace) -> int:
    try:
        tenant_id = uuid.UUID(args.tenant_id)
    except ValueError:
        print("error: --tenant-id is not a UUID", file=sys.stderr)
        return 1
    engine = create_async_engine(_database_url())
    try:
        async with async_sessionmaker(engine)() as session, session.begin():
            await _scope(session, tenant_id)  # email_mailboxes is FORCEd: scope this tenant
            mailbox = await email_inbound.add_mailbox(
                session,
                tenant_id,
                address=args.address,
                display_name=args.display_name,
                actor=CLI_EMAIL_MAILBOX,
            )
            address = mailbox.address
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        print(f"error: database error ({type(exc).__name__}); nothing was changed", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
    print(f"mailbox: {address}")
    return 0


async def _run_audit_verify(args: argparse.Namespace) -> int:
    try:
        tenant_id = uuid.UUID(args.tenant_id)
    except ValueError:
        print("error: --tenant-id is not a UUID", file=sys.stderr)
        return 1
    expected: tuple[int, str] | None = None
    if args.expect_head:
        seq, _, digest = args.expect_head.partition(":")
        if not seq.isdigit() or not re.fullmatch(r"[0-9a-f]{64}", digest):
            print("error: --expect-head must be SEQ:SHA256HEX", file=sys.stderr)
            return 1
        expected = (int(seq), digest)
    engine = create_async_engine(_database_url())
    try:
        async with async_sessionmaker(engine)() as session, session.begin():
            await _scope(session, tenant_id)  # audit_log is FORCEd: scope this tenant
            report = await audit.verify_chain(session, tenant_id, expected_head=expected)
    except SQLAlchemyError as exc:
        print(f"error: database error ({type(exc).__name__})", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
    if report.ok:
        start = f" from #{report.first_seq}" if report.first_seq not in (None, 1) else ""
        print(f"ok: {report.checked} audit rows verified{start}")
        if report.head_seq is not None:
            # Keep this line outside the database; pass it as --expect-head next time to also
            # detect rows removed from the end.
            print(f"head: {report.head_seq}:{report.head_hash}")
        return 0
    print(f"BROKEN at #{report.broken_at}: {report.reason} ({report.checked} rows ok before it)")
    return 3


def _redis_sync() -> redis.Redis:
    url = os.environ.get("REDIS_URL")
    if not url:
        raise SystemExit("Set REDIS_URL")
    return redis.Redis.from_url(url)


def run_dlq(args: argparse.Namespace, client: redis.Redis, sender: Any | None = None) -> int:
    if args.action == "list":
        for _, job in dlq.entries(client, args.limit):
            print(job.dumps())
        return 0
    if not args.all and not args.task_id:
        print("give --task-id or --all", file=sys.stderr)
        return 2
    if sender is None:
        from app.workers import celery  # the broker settings

        sender = celery
    task_sender: Any = sender
    requeued = skipped = 0
    for raw, job in dlq.entries(client, 1_000_000):
        if not args.all and job.task_id != args.task_id:
            continue
        if ROUTES.get(job.task) is None:
            print(f"skipped {job.task_id}: {job.task!r} is not a known task", file=sys.stderr)
            skipped += 1
            continue
        # Send first: if the broker is down the entry stays. Two operators requeuing at once
        # send it twice, which idempotent jobs tolerate.
        task_sender.send_task(job.task, kwargs=dict(job.kwargs), queue=ROUTES[job.task])
        dlq.remove(client, raw)
        requeued += 1
    print(json.dumps({"requeued": requeued, "skipped": skipped}))
    return 0 if requeued or not args.task_id else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    boot = commands.add_parser("bootstrap", help="create a tenant and invite its first admin")
    boot.add_argument("--tenant-name", required=True)
    boot.add_argument("--admin-email", required=True)
    boot.add_argument("--region", choices=["us", "eu"], default="us")
    boot.add_argument("--display-name")
    check = commands.add_parser("audit-verify", help="recompute a tenant's audit hash chain")
    check.add_argument("--tenant-id", required=True)
    check.add_argument("--expect-head", help="SEQ:HASH printed by an earlier run")
    site = commands.add_parser("widget-site", help="create a chat widget site and its key")
    site.add_argument("--tenant-id", required=True)
    site.add_argument("--name", required=True)
    site.add_argument(
        "--origin", action="append", required=True, help="allowed origin; repeat for several"
    )
    box = commands.add_parser("email-mailbox", help="route an inbound email address to a tenant")
    box.add_argument("--tenant-id", required=True)
    box.add_argument("--address", required=True)
    box.add_argument("--display-name", help="the From name on replies")
    dead = commands.add_parser("dlq", help="list or requeue dead-lettered jobs")
    dead.add_argument("action", choices=["list", "requeue"])
    dead.add_argument("--limit", type=int, default=50)
    dead.add_argument("--task-id")
    dead.add_argument("--all", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "dlq":
        client = _redis_sync()
        try:
            return run_dlq(args, client)
        finally:
            client.close()
    if args.command == "email-mailbox":
        return asyncio.run(_run_email_mailbox(args))
    if args.command == "widget-site":
        return asyncio.run(_run_widget_site(args))
    if args.command == "bootstrap":
        return asyncio.run(_run_bootstrap(args))
    if args.command == "audit-verify":
        return asyncio.run(_run_audit_verify(args))
    return 2  # pragma: no cover - argparse rejects unknown commands


if __name__ == "__main__":
    raise SystemExit(main())
