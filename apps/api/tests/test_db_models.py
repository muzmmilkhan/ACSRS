"""Models and the initial migration, without a database.

The model-vs-database comparison runs against real Postgres in
tests/integration/test_migrations.py.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import CheckConstraint, Index, Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from app.db.models import Base
from app.db.schema_filter import include_name, is_partition

API_DIR = Path(__file__).resolve().parents[1]
LLD = API_DIR.parents[1] / "docs" / "04-LLD.md"
VERSIONS = API_DIR / "app" / "db" / "migrations" / "versions"
# Migrations that create tables: the core schema, then tables added later.
TABLE_MIGRATIONS = ("0001_core_schema.py", "0008_widget_sites.py", "0009_email_channel.py")

# LLD §4.3: every table with tenant data has a non-null tenant_id.
TENANT_TABLES = {
    "users", "api_keys", "customers", "tickets", "messages", "agent_runs", "agent_steps",
    "proposed_actions", "approval_requests", "action_executions", "escalations",
    "ticket_summaries", "memory_facts", "memory_episodes", "kb_sources", "kb_documents",
    "kb_chunks", "feedback", "audit_log", "policies", "message_templates", "outbox",
    "widget_sites", "email_mailboxes", "email_message_ids",
}  # fmt: skip


def lld_tables() -> set[str]:
    text = LLD.read_text(encoding="utf-8")
    section = text.split("### 4.2 DDL", 1)[1].split("### 4.3", 1)[0]
    return set(re.findall(r"^CREATE TABLE (\w+) \(", section, flags=re.MULTILINE))


def table(name: str) -> Table:
    return Base.metadata.tables[name]


def test_models_cover_every_lld_table() -> None:
    assert set(Base.metadata.tables) == lld_tables()


def test_migration_creates_every_lld_table() -> None:
    created = {
        name
        for file in TABLE_MIGRATIONS
        for name in re.findall(
            r"^CREATE TABLE (\w+) \(", (VERSIONS / file).read_text(), re.MULTILINE
        )
    }
    assert created == lld_tables()


@pytest.mark.parametrize("name", sorted(TENANT_TABLES))
def test_tenant_tables_have_non_null_tenant_id(name: str) -> None:
    assert table(name).c.tenant_id.nullable is False


def test_eval_runs_tenant_is_nullable_for_platform_evals() -> None:
    assert table("eval_runs").c.tenant_id.nullable is True


@pytest.mark.parametrize("name", ["messages", "audit_log"])
def test_partitioned_tables_key_includes_created_at(name: str) -> None:
    t = table(name)
    assert t.dialect_options["postgresql"]["partition_by"] == "RANGE (created_at)"
    assert {c.name for c in t.primary_key.columns} == {"id", "created_at"}


def test_constraint_names_follow_postgres_defaults() -> None:
    checks = {c.name for c in table("tickets").constraints if isinstance(c, CheckConstraint)}
    assert "tickets_status_check" in checks
    assert table("users").primary_key.name == "users_pkey"
    uniques = {c.name for c in table("users").constraints if c.name and c.name.endswith("_key")}
    assert uniques == {"users_idp_subject_key", "users_tenant_id_email_key"}


def test_partial_indexes_match_lld() -> None:
    indexes = {ix.name: ix for t in Base.metadata.tables.values() for ix in t.indexes}
    expected = {
        "ix_approvals_pending": (False, "status = 'pending'"),
        "ux_memory_fact_active": (True, "is_active"),
        "ux_policies_active": (True, "is_active"),
        "ix_outbox_unpublished": (False, "published_at IS NULL"),
        "ix_tickets_external_ref": (False, "external_ref IS NOT NULL"),
        "ix_tickets_follows": (False, "follows_ticket_id IS NOT NULL"),
    }
    for name, (unique, where) in expected.items():
        ix: Index = indexes[name]
        assert ix.unique is unique, name
        assert str(ix.dialect_options["postgresql"]["where"]) == where, name
    assert indexes["ux_audit_chain"].unique is True


def test_metadata_compiles_for_postgres() -> None:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    for t in Base.metadata.sorted_tables:
        assert str(CreateTable(t).compile(dialect=dialect)).startswith("\nCREATE TABLE")
        for ix in t.indexes:
            CreateIndex(ix).compile(dialect=dialect)


def test_schema_filter_skips_partitions_and_version_table() -> None:
    assert is_partition("messages_default")
    assert is_partition("audit_log_2027_01")
    assert not is_partition("messages")
    assert not include_name("alembic_version", "table", {})
    assert not include_name("audit_log_default", "table", {})
    assert include_name("tickets", "table", {})


def test_offline_upgrade_renders_sql() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
        cwd=API_DIR,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    sql = result.stdout
    assert 'CREATE EXTENSION IF NOT EXISTS "pgcrypto"' in sql
    assert "CREATE TABLE messages_default PARTITION OF messages DEFAULT" in sql
    assert "CREATE TABLE audit_log_default PARTITION OF audit_log DEFAULT" in sql
    assert "INSERT INTO alembic_version (version_num) VALUES ('0001')" in sql
    assert ";;" not in sql


def test_desc_indexes_are_column_indexes() -> None:
    # A text() expression index would show as a false diff against the reflected index.
    from alembic.util.sqla_compat import is_expression_index

    indexes = {ix.name: ix for ix in table("tickets").indexes}
    for name in ("ix_tickets_tenant_status", "ix_tickets_customer"):
        assert not is_expression_index(indexes[name]), name
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    ddl = str(CreateIndex(indexes["ix_tickets_tenant_status"]).compile(dialect=dialect))
    assert "(tenant_id, status, severity, created_at DESC)" in ddl
