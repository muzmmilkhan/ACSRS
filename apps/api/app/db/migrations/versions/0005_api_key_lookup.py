"""API key lookup across tenants (LLD §17.1).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-26

An API key arrives without a tenant, and RLS hides every key from app_role. key_prefix becomes
unique, and auth_find_api_key(prefix) returns the one matching key, including its argon2id hash,
which the API verifies. Like auth_find_staff (0003) it runs as auth_lookup, which may read only
these columns of api_keys through its own policy; app_role may only call it.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FUNCTION = "auth_find_api_key(text)"
COLUMNS = "id, tenant_id, key_prefix, key_hash, scopes, rate_limit_per_min, expires_at, revoked_at"

CREATE_FUNCTION = """
CREATE FUNCTION auth_find_api_key(p_prefix text)
RETURNS TABLE (key_id uuid, tenant_id uuid, key_hash text, scopes text[],
               rate_limit_per_min int, expires_at timestamptz, revoked_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
  SELECT k.id, k.tenant_id, k.key_hash, k.scopes, k.rate_limit_per_min, k.expires_at,
         k.revoked_at
  FROM public.api_keys k
  WHERE k.key_prefix = p_prefix
$fn$
"""


def as_auth_lookup_member(body: str) -> str:
    """Runs `body` with the migrating role temporarily a member of auth_lookup (as in 0003)."""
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
    op.create_unique_constraint("api_keys_key_prefix_key", "api_keys", ["key_prefix"])
    op.execute(f"GRANT SELECT ({COLUMNS}) ON api_keys TO auth_lookup")
    op.execute("CREATE POLICY auth_lookup_read ON api_keys FOR SELECT TO auth_lookup USING (true)")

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
    op.execute("DROP POLICY auth_lookup_read ON api_keys")
    op.execute("REVOKE ALL ON api_keys FROM auth_lookup")
    op.drop_constraint("api_keys_key_prefix_key", "api_keys", type_="unique")
