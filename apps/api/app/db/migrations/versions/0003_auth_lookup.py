"""Staff login lookup across tenants (LLD §16.1).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-26

At login the tenant is not yet known, and RLS hides every user from app_role. The function
auth_find_staff(subject, email) finds invited users across tenants. It runs as auth_lookup, a
NOLOGIN role that may read five columns of users through its own policy and nothing else (no
BYPASSRLS). app_role may only call the function; it returns ids, tenant, status and whether the
row is already bound to an IdP subject, never other user data.

Ownership: ALTER FUNCTION ... OWNER needs the migrating role to be able to SET ROLE auth_lookup
and auth_lookup to hold CREATE on the schema, so both are granted for that statement only.
search_path ends with pg_temp and the table is schema-qualified, so a caller's temporary table
cannot stand in for `users` inside the definer function.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FUNCTION = "auth_find_staff(text, citext)"

CREATE_FUNCTION = """
CREATE FUNCTION auth_find_staff(p_subject text, p_email citext)
RETURNS TABLE (user_id uuid, tenant_id uuid, status text, bound boolean)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
  SELECT u.id, u.tenant_id, u.status, u.idp_subject IS NOT NULL
  FROM public.users u
  WHERE u.idp_subject = p_subject
     OR (p_email IS NOT NULL AND u.idp_subject IS NULL AND u.email = p_email)
$fn$
"""


def as_auth_lookup_member(body: str) -> str:
    """Runs `body` with the migrating role temporarily a member of auth_lookup, without
    removing a membership it already had."""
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
    op.execute(
        "DO $$ BEGIN CREATE ROLE auth_lookup NOLOGIN; "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    op.execute("GRANT SELECT (id, tenant_id, email, idp_subject, status) ON users TO auth_lookup")
    op.execute("CREATE POLICY auth_lookup_read ON users FOR SELECT TO auth_lookup USING (true)")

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
    op.execute(as_auth_lookup_member(f"DROP FUNCTION {FUNCTION};"))  # needs the owner's rights
    op.execute("DROP POLICY auth_lookup_read ON users")
    op.execute("REVOKE ALL ON users FROM auth_lookup")
    # The role stays: roles are cluster-wide (see 0002).
