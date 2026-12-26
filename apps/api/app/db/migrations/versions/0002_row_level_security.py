"""Row-level security, database roles and tenant-consistency triggers (LLD §4.3).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-26

Roles (cluster-wide, NOLOGIN group roles; deployments create login users IN ROLE them):
- app_role:     the API. No BYPASSRLS, does not own the tables, so every query is tenant-scoped.
- graph_role:   the workers. Member of app_role; gets the LangGraph checkpoint tables later (§4.4).
- outbox_relay: SELECT and UPDATE (published_at) on outbox only (§18.2).
- eval_writer:  platform rows (tenant_id IS NULL) of eval_runs only (§21.1).

Tenant scoping: policies compare tenant_id with current_setting('app.tenant_id', true), which
the app sets per transaction (app/db/tenant.py). Unset (NULL or '') matches nothing.

Partitions: policies live on the partitioned parents (messages, audit_log) and apply to queries
through them. app_role has no grant on the partitions, so they cannot be read around the policy.

Foreign-key checks run without RLS, so on their own they would accept a reference to another
tenant's row. Each child-to-parent reference below gets a trigger that looks the parent up under
the caller's RLS, copies its tenant_id when the child has none, and rejects a mismatch.

Every later migration that adds a tenant table must enable RLS, add the policy, the grants and
its parent triggers in the same way; tests/test_db_rls.py fails if it does not.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLES = ("app_role", "graph_role", "outbox_relay", "eval_writer")

# Tables with tenant_id NOT NULL (LLD §4.3).
TENANT_TABLES = (
    "users",
    "api_keys",
    "customers",
    "tickets",
    "messages",
    "agent_runs",
    "agent_steps",
    "proposed_actions",
    "approval_requests",
    "action_executions",
    "escalations",
    "ticket_summaries",
    "memory_facts",
    "memory_episodes",
    "kb_sources",
    "kb_documents",
    "kb_chunks",
    "feedback",
    "audit_log",
    "policies",
    "message_templates",
    "outbox",
)

# Append-only (BR-23): app_role may read and insert, never update or delete.
APPEND_ONLY = ("audit_log",)

# Global lookups, readable by the app, written by migrations and platform admin only.
# tenants is also global but holds per-tenant settings, so the app sees only its own row.
READ_ONLY_GLOBAL = ("roles", "permissions", "role_permissions")

SEQUENCES = ("tickets_number_seq", "agent_steps_id_seq", "audit_log_id_seq", "outbox_id_seq")

# (child table, foreign-key column, parent table): references between tenant tables.
PARENT_REFS = (
    ("tickets", "customer_id", "customers"),
    ("tickets", "assignee_id", "users"),
    ("messages", "ticket_id", "tickets"),
    ("agent_runs", "ticket_id", "tickets"),
    ("agent_steps", "run_id", "agent_runs"),
    ("proposed_actions", "run_id", "agent_runs"),
    ("proposed_actions", "ticket_id", "tickets"),
    ("approval_requests", "run_id", "agent_runs"),
    ("approval_requests", "action_id", "proposed_actions"),
    ("approval_requests", "decided_by", "users"),
    ("action_executions", "action_id", "proposed_actions"),
    ("escalations", "ticket_id", "tickets"),
    ("escalations", "acknowledged_by", "users"),
    ("ticket_summaries", "ticket_id", "tickets"),
    ("memory_facts", "customer_id", "customers"),
    ("memory_facts", "source_ticket", "tickets"),
    ("memory_episodes", "customer_id", "customers"),
    ("memory_episodes", "ticket_id", "tickets"),
    ("kb_documents", "source_id", "kb_sources"),
    ("kb_chunks", "document_id", "kb_documents"),
    ("feedback", "ticket_id", "tickets"),
)

# After a transaction that set it ends, the setting reads back as '' (not NULL) on that
# connection; NULLIF keeps "unset" meaning "no rows" instead of a uuid cast error.
TENANT_EXPR = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
USER_VISIBLE = "EXISTS (SELECT 1 FROM users u WHERE u.id = user_roles.user_id)"

ENFORCE_PARENT_TENANT = """
CREATE FUNCTION enforce_parent_tenant() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $fn$
DECLARE
  parent_table  text := TG_ARGV[0];
  fk_column     text := TG_ARGV[1];
  parent_id     uuid := (to_jsonb(NEW) ->> fk_column)::uuid;
  parent_tenant uuid;
BEGIN
  IF parent_id IS NULL THEN
    RETURN NEW;
  END IF;
  -- Runs as the caller, so RLS hides another tenant's parent: not found means "not yours".
  EXECUTE format('SELECT tenant_id FROM %I WHERE id = $1', parent_table)
    INTO parent_tenant USING parent_id;
  IF parent_tenant IS NULL THEN
    RAISE EXCEPTION '%.% references a % row that does not exist in this tenant',
      TG_TABLE_NAME, fk_column, parent_table USING ERRCODE = 'foreign_key_violation';
  END IF;
  IF NEW.tenant_id IS NULL THEN
    NEW.tenant_id := parent_tenant;
  ELSIF NEW.tenant_id <> parent_tenant THEN
    RAISE EXCEPTION '%.tenant_id differs from the tenant of its % row',
      TG_TABLE_NAME, parent_table USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END
$fn$
"""


def trigger_name(table: str, column: str) -> str:
    return f"{table}_{column}_tenant"


def upgrade() -> None:
    for role in ROLES:
        op.execute(
            f"DO $$ BEGIN CREATE ROLE {role} NOLOGIN; "
            "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
        )
    op.execute("GRANT app_role TO graph_role")

    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING (tenant_id = {TENANT_EXPR}) WITH CHECK (tenant_id = {TENANT_EXPR})"
        )
        privileges = "SELECT, INSERT" if table in APPEND_ONLY else "SELECT, INSERT, UPDATE, DELETE"
        op.execute(f"GRANT {privileges} ON {table} TO app_role")

    # eval_runs: tenants read platform rows (tenant_id IS NULL) and their own, but write only
    # their own. One policy per command, so an UPDATE cannot reach a platform row and move it
    # into a tenant. Scoped TO app_role so eval_writer cannot act as a tenant here.
    op.execute("ALTER TABLE eval_runs ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_read ON eval_runs FOR SELECT TO app_role "
        f"USING (tenant_id IS NULL OR tenant_id = {TENANT_EXPR})"
    )
    op.execute(
        "CREATE POLICY tenant_insert ON eval_runs FOR INSERT TO app_role "
        f"WITH CHECK (tenant_id = {TENANT_EXPR})"
    )
    op.execute(
        "CREATE POLICY tenant_update ON eval_runs FOR UPDATE TO app_role "
        f"USING (tenant_id = {TENANT_EXPR}) WITH CHECK (tenant_id = {TENANT_EXPR})"
    )
    op.execute(
        "CREATE POLICY platform_write ON eval_runs TO eval_writer "
        "USING (tenant_id IS NULL) WITH CHECK (tenant_id IS NULL)"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON eval_runs TO app_role, eval_writer")

    # Outbox relay: reads every tenant's events and marks them published, nothing else (§18.2).
    op.execute("CREATE POLICY relay_read ON outbox FOR SELECT TO outbox_relay USING (true)")
    op.execute(
        "CREATE POLICY relay_mark ON outbox FOR UPDATE TO outbox_relay "
        "USING (true) WITH CHECK (true)"
    )
    op.execute("GRANT SELECT, UPDATE (published_at) ON outbox TO outbox_relay")

    # tenants: no tenant_id column; the app may read only its own row (residency lookup).
    # Not FORCEd: the owner provisions tenants without a tenant scope.
    op.execute("ALTER TABLE tenants ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY own_tenant ON tenants FOR SELECT TO app_role USING (id = {TENANT_EXPR})"
    )
    op.execute("GRANT SELECT ON tenants TO app_role")

    for table in READ_ONLY_GLOBAL:
        op.execute(f"GRANT SELECT ON {table} TO app_role")
    # user_roles has no tenant_id; it is scoped through users, whose own policy hides other
    # tenants' users inside this subquery.
    op.execute("ALTER TABLE user_roles ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE user_roles FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON user_roles USING ({USER_VISIBLE}) "
        f"WITH CHECK ({USER_VISIBLE})"
    )
    op.execute("GRANT SELECT, INSERT, DELETE ON user_roles TO app_role")
    # USAGE allows nextval (inserts); without SELECT the app cannot read the shared counters.
    op.execute(f"GRANT USAGE ON SEQUENCE {', '.join(SEQUENCES)} TO app_role")

    op.execute(ENFORCE_PARENT_TENANT)
    for child, column, parent in PARENT_REFS:
        op.execute(
            f"CREATE TRIGGER {trigger_name(child, column)} "
            f"BEFORE INSERT OR UPDATE OF {column}, tenant_id ON {child} "
            f"FOR EACH ROW EXECUTE FUNCTION enforce_parent_tenant('{parent}', '{column}')"
        )


def downgrade() -> None:
    for child, column, _ in reversed(PARENT_REFS):
        op.execute(f"DROP TRIGGER {trigger_name(child, column)} ON {child}")
    op.execute("DROP FUNCTION enforce_parent_tenant()")

    op.execute(f"REVOKE ALL ON SEQUENCE {', '.join(SEQUENCES)} FROM app_role")
    op.execute("REVOKE ALL ON user_roles FROM app_role")
    op.execute("DROP POLICY tenant_isolation ON user_roles")
    op.execute("ALTER TABLE user_roles NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE user_roles DISABLE ROW LEVEL SECURITY")
    for table in READ_ONLY_GLOBAL:
        op.execute(f"REVOKE ALL ON {table} FROM app_role")
    op.execute("REVOKE ALL ON tenants FROM app_role")
    op.execute("DROP POLICY own_tenant ON tenants")
    op.execute("ALTER TABLE tenants DISABLE ROW LEVEL SECURITY")

    op.execute("REVOKE ALL ON outbox FROM outbox_relay")
    op.execute("DROP POLICY relay_mark ON outbox")
    op.execute("DROP POLICY relay_read ON outbox")
    op.execute("REVOKE ALL ON eval_runs FROM app_role, eval_writer")
    for policy in ("platform_write", "tenant_update", "tenant_insert", "tenant_read"):
        op.execute(f"DROP POLICY {policy} ON eval_runs")
    op.execute("ALTER TABLE eval_runs DISABLE ROW LEVEL SECURITY")

    for table in reversed(TENANT_TABLES):
        op.execute(f"REVOKE ALL ON {table} FROM app_role")
        op.execute(f"DROP POLICY tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")

    # The roles and graph_role's membership in app_role stay: roles are cluster-wide, and
    # login users or other databases may use them.
