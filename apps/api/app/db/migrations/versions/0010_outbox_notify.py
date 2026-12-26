"""Outbox wake-up: NOTIFY the relay when outbox rows are committed (LLD §18.2).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-26

A statement-level trigger sends `NOTIFY outbox` (no payload) after inserts. Postgres
delivers notifications only when the transaction commits, and folds duplicates within one
transaction, so the relay wakes once per committed change and never sees an uncommitted row.
The relay still polls every second, as a NOTIFY can be missed while it reconnects.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CREATE_FUNCTION = """
CREATE FUNCTION outbox_notify() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $fn$
BEGIN
  PERFORM pg_notify('outbox', '');
  RETURN NULL;
END
$fn$
"""

CREATE_TRIGGER = """
CREATE TRIGGER outbox_notify AFTER INSERT ON outbox
FOR EACH STATEMENT EXECUTE FUNCTION outbox_notify()
"""


def upgrade() -> None:
    op.execute(CREATE_FUNCTION)
    op.execute(CREATE_TRIGGER)


def downgrade() -> None:
    op.execute("DROP TRIGGER outbox_notify ON outbox")
    op.execute("DROP FUNCTION outbox_notify()")
