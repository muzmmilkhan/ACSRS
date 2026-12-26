"""Email channel: mailboxes and the Message-ID map used for threading (LLD §4.2, FR-INT-02).

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-26

An inbound email arrives with a recipient address and no tenant. email_find_mailbox(address)
returns the one matching mailbox; like widget_find_site (0008) it runs as auth_lookup, which may
read only these columns through its own policy, and app_role may only call it.

email_message_ids maps every Message-ID the platform has seen or sent to its ticket: replies
thread through In-Reply-To/References, and a provider's retry of the same email is a no-op.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_EXPR = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
TENANT_TABLES = ("email_mailboxes", "email_message_ids")  # read by tests/test_db_rls.py
# (child, column, parent): the 0002 tenant-consistency trigger, for the new references.
PARENT_REFS = (
    ("email_message_ids", "ticket_id", "tickets"),
    ("email_message_ids", "mailbox_id", "email_mailboxes"),
)
FUNCTION = "email_find_mailbox(text)"
COLUMNS = "id, tenant_id, address, enabled"

CREATE_MAILBOXES = """
CREATE TABLE email_mailboxes (
  id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id    UUID NOT NULL REFERENCES tenants(id),
  address      CITEXT NOT NULL UNIQUE,
  display_name TEXT,
  enabled      BOOLEAN NOT NULL DEFAULT true,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

CREATE_MESSAGE_IDS = """
CREATE TABLE email_message_ids (
  tenant_id   UUID NOT NULL REFERENCES tenants(id),
  message_id  TEXT NOT NULL,
  ticket_id   UUID NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
  mailbox_id  UUID REFERENCES email_mailboxes(id),
  direction   TEXT NOT NULL CHECK (direction IN ('in','out')),
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, message_id)
)
"""

CREATE_FUNCTION = """
CREATE FUNCTION email_find_mailbox(p_address text)
RETURNS TABLE (mailbox_id uuid, tenant_id uuid, enabled boolean)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
  SELECT m.id, m.tenant_id, m.enabled
  FROM public.email_mailboxes m
  WHERE m.address = p_address::citext
$fn$
"""


def as_auth_lookup_member(body: str) -> str:
    """Runs `body` with the migrating role temporarily a member of auth_lookup (as in 0005)."""
    return f"""
DO $$
DECLARE was_member boolean := pg_has_role(current_user, 'auth_lookup', 'MEMBER');
BEGIN
  IF NOT was_member THEN EXECUTE format('GRANT auth_lookup TO %I', current_user); END IF;
  {body}
  IF NOT was_member THEN EXECUTE format('REVOKE auth_lookup FROM %I', current_user); END IF;
END $$
"""


def upgrade() -> None:
    op.execute(CREATE_MAILBOXES)
    op.execute(CREATE_MESSAGE_IDS)
    op.execute("CREATE INDEX ix_email_message_ids_ticket ON email_message_ids (ticket_id)")
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING (tenant_id = {TENANT_EXPR}) WITH CHECK (tenant_id = {TENANT_EXPR})"
        )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON email_mailboxes TO app_role")
    op.execute("GRANT SELECT, INSERT ON email_message_ids TO app_role")  # a map, never edited
    for child, column, parent in PARENT_REFS:
        op.execute(
            f"CREATE TRIGGER {child}_{column}_tenant "
            f"BEFORE INSERT OR UPDATE OF {column}, tenant_id ON {child} "
            f"FOR EACH ROW EXECUTE FUNCTION enforce_parent_tenant('{parent}', '{column}')"
        )

    op.execute(f"GRANT SELECT ({COLUMNS}) ON email_mailboxes TO auth_lookup")
    op.execute(
        "CREATE POLICY auth_lookup_read ON email_mailboxes FOR SELECT TO auth_lookup USING (true)"
    )
    op.execute(CREATE_FUNCTION)
    op.execute(
        as_auth_lookup_member(f"""
        GRANT CREATE ON SCHEMA public TO auth_lookup;
        ALTER FUNCTION {FUNCTION} OWNER TO auth_lookup;
        REVOKE CREATE ON SCHEMA public FROM auth_lookup;
    """)
    )
    op.execute(f"REVOKE ALL ON FUNCTION {FUNCTION} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {FUNCTION} TO app_role")


def downgrade() -> None:
    op.execute(as_auth_lookup_member(f"DROP FUNCTION {FUNCTION};"))
    op.execute("DROP TABLE email_message_ids")
    op.execute("DROP TABLE email_mailboxes")
