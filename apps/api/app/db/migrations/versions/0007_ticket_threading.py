"""Ticket threading: the external_ref index and the closed-ticket follow-up link (LLD §3.2, §4.2).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-26
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Same check as the 0002 parent-reference triggers: the linked ticket is in this tenant.
PARENT_REFS = (("tickets", "follows_ticket_id", "tickets"),)
TRIGGER = "tickets_follows_ticket_id_tenant"


def upgrade() -> None:
    op.create_index(
        "ix_tickets_external_ref",
        "tickets",
        ["tenant_id", "channel", "external_ref"],
        postgresql_where=sa.text("external_ref IS NOT NULL"),
    )
    op.add_column(
        "tickets",
        sa.Column(
            "follows_ticket_id",
            sa.Uuid(),
            sa.ForeignKey("tickets.id", name="tickets_follows_ticket_id_fkey", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_tickets_follows",
        "tickets",
        ["follows_ticket_id"],
        postgresql_where=sa.text("follows_ticket_id IS NOT NULL"),
    )
    op.execute(
        f"CREATE TRIGGER {TRIGGER} "
        "BEFORE INSERT OR UPDATE OF follows_ticket_id, tenant_id ON tickets "
        "FOR EACH ROW EXECUTE FUNCTION enforce_parent_tenant('tickets', 'follows_ticket_id')"
    )


def downgrade() -> None:
    op.execute(f"DROP TRIGGER {TRIGGER} ON tickets")
    op.drop_index("ix_tickets_follows", table_name="tickets")
    op.drop_column("tickets", "follows_ticket_id")
    op.drop_index("ix_tickets_external_ref", table_name="tickets")
