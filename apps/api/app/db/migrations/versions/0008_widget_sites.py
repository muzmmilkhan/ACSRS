"""Widget sites: the public site key that identifies a tenant's chat widget (LLD §4.2, §16.2).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-26

POST /widget/sessions arrives with a site key and no tenant. widget_find_site(key) returns the
one matching site; like auth_find_api_key (0005) it runs as auth_lookup, which may read only
these columns through its own policy, and app_role may only call it. The site's
allowed_origins is checked against the browser's Origin.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_EXPR = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
TENANT_TABLES = ("widget_sites",)  # read by tests/test_db_rls.py with 0002's list
FUNCTION = "widget_find_site(text)"
COLUMNS = "id, tenant_id, site_key, allowed_origins, enabled"

CREATE_TABLE = """
CREATE TABLE widget_sites (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id       UUID NOT NULL REFERENCES tenants(id),
  name            TEXT NOT NULL,
  site_key        TEXT NOT NULL UNIQUE,
  allowed_origins TEXT[] NOT NULL DEFAULT '{}',
  enabled         BOOLEAN NOT NULL DEFAULT true,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

CREATE_FUNCTION = """
CREATE FUNCTION widget_find_site(p_key text)
RETURNS TABLE (site_id uuid, tenant_id uuid, allowed_origins text[], enabled boolean)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $fn$
  SELECT s.id, s.tenant_id, s.allowed_origins, s.enabled
  FROM public.widget_sites s
  WHERE s.site_key = p_key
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
    op.execute(CREATE_TABLE)
    op.execute("ALTER TABLE widget_sites ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE widget_sites FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON widget_sites "
        f"USING (tenant_id = {TENANT_EXPR}) WITH CHECK (tenant_id = {TENANT_EXPR})"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON widget_sites TO app_role")

    op.execute(f"GRANT SELECT ({COLUMNS}) ON widget_sites TO auth_lookup")
    op.execute(
        "CREATE POLICY auth_lookup_read ON widget_sites FOR SELECT TO auth_lookup USING (true)"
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
    op.execute("DROP TABLE widget_sites")
