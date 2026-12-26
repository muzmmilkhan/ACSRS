"""Make audit_log refuse UPDATE, DELETE and TRUNCATE for every role (BR-23, LLD §4.2).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-26

app_role already has only SELECT and INSERT (0002). These triggers also stop the owner role, so
a migration or an operator cannot edit history by mistake. The row trigger is cloned onto every
partition, present and future; the TRUNCATE trigger is not (statement triggers are per table), so
monthly partitions must be made with audit_log_add_partition(), which adds it. Retention is by
detaching or dropping old monthly partitions (DDL, not blocked); verify_chain then reports where
the remaining chain starts. A superuser can still
disable triggers: the hash chain and the WORM export (HLD §12) are what make tampering evident.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
CREATE FUNCTION audit_log_refuse_change() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $fn$
BEGIN
  RAISE EXCEPTION 'audit_log is append-only (% refused)', TG_OP
    USING ERRCODE = 'insufficient_privilege';
END
$fn$
""")
    op.execute(
        "CREATE TRIGGER audit_log_no_change BEFORE UPDATE OR DELETE ON audit_log "
        "FOR EACH ROW EXECUTE FUNCTION audit_log_refuse_change()"
    )
    op.execute(
        "CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log "
        "FOR EACH STATEMENT EXECUTE FUNCTION audit_log_refuse_change()"
    )
    op.execute(
        "CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log_default "
        "FOR EACH STATEMENT EXECUTE FUNCTION audit_log_refuse_change()"
    )
    op.execute(ADD_PARTITION)
    op.execute("REVOKE ALL ON FUNCTION audit_log_add_partition(date) FROM PUBLIC")


# For partition maintenance (owner only): the month's partition, with the TRUNCATE trigger.
ADD_PARTITION = """
CREATE FUNCTION audit_log_add_partition(p_month date) RETURNS text
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $fn$
DECLARE
  first_day date := date_trunc('month', p_month)::date;
  name text := format('audit_log_%s', to_char(first_day, 'YYYY_MM'));
BEGIN
  EXECUTE format(
    'CREATE TABLE public.%I PARTITION OF public.audit_log FOR VALUES FROM (%L) TO (%L)',
    name, first_day, (first_day + interval '1 month')::date);
  EXECUTE format(
    'CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON public.%I '
    'FOR EACH STATEMENT EXECUTE FUNCTION audit_log_refuse_change()', name);
  RETURN name;
END
$fn$
"""


def downgrade() -> None:
    op.execute("DROP FUNCTION audit_log_add_partition(date)")
    op.execute("DROP TRIGGER audit_log_no_truncate ON audit_log_default")
    op.execute("DROP TRIGGER audit_log_no_truncate ON audit_log")
    op.execute("DROP TRIGGER audit_log_no_change ON audit_log")
    # CASCADE: also the TRUNCATE triggers audit_log_add_partition() put on monthly partitions.
    op.execute("DROP FUNCTION audit_log_refuse_change() CASCADE")
