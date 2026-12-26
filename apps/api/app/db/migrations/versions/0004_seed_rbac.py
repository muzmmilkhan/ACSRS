"""Seed roles, permissions and the role-permission matrix (LLD §16.3, BR-22).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-26

A frozen copy of the matrix in app/core/security/rbac.py at this revision. A later change to the
matrix is a new migration that adds or removes rows; tests/test_rbac.py fails if the code and the
seeded data (this migration plus later ones) disagree.

The tables are a mirror of the code, kept for reporting and audit; authorisation reads the code.
The downgrade is destructive: it deletes every user_roles row for the seeded roles, so after an
upgrade again each tenant's admin must be re-granted (python -m app.cli bootstrap).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLES = (
    "agent",
    "senior_agent",
    "supervisor",
    "knowledge_manager",
    "admin",
    "auditor",
    "service",
)

PERMISSIONS = (
    "tickets:read",
    "tickets:reply",
    "tickets:update",
    "tickets:create",
    "agent_runs:read",
    "agent_runs:create",
    "agent_runs:cancel",
    "approvals:read",
    "approvals:decide:medium",
    "approvals:decide:high",
    "escalations:read",
    "escalations:update",
    "customers:read",
    "memory:read",
    "memory:write",
    "memory:erase",
    "privacy:export",
    "privacy:erase",
    "feedback:create",
    "kb:read",
    "kb:manage",
    "kb:publish",
    "analytics:read",
    "evals:run",
    "evals:read",
    "admin:policies",
    "admin:users",
    "admin:api_keys",
    "admin:autopilot",
    "admin:templates",
    "audit:read",
)

# (role, permission)
GRANTS = (
    ("agent", "tickets:read"),
    ("agent", "tickets:reply"),
    ("agent", "tickets:update"),
    ("agent", "tickets:create"),
    ("agent", "agent_runs:read"),
    ("agent", "agent_runs:create"),
    ("agent", "approvals:read"),
    ("agent", "approvals:decide:medium"),
    ("agent", "escalations:read"),
    ("agent", "escalations:update"),
    ("agent", "customers:read"),
    ("agent", "memory:read"),
    ("agent", "feedback:create"),
    ("agent", "kb:read"),
    ("senior_agent", "tickets:read"),
    ("senior_agent", "tickets:reply"),
    ("senior_agent", "tickets:update"),
    ("senior_agent", "tickets:create"),
    ("senior_agent", "agent_runs:read"),
    ("senior_agent", "agent_runs:create"),
    ("senior_agent", "agent_runs:cancel"),
    ("senior_agent", "approvals:read"),
    ("senior_agent", "approvals:decide:medium"),
    ("senior_agent", "approvals:decide:high"),
    ("senior_agent", "escalations:read"),
    ("senior_agent", "escalations:update"),
    ("senior_agent", "customers:read"),
    ("senior_agent", "memory:read"),
    ("senior_agent", "memory:write"),
    ("senior_agent", "feedback:create"),
    ("senior_agent", "kb:read"),
    ("senior_agent", "analytics:read"),
    ("supervisor", "tickets:read"),
    ("supervisor", "tickets:reply"),
    ("supervisor", "tickets:update"),
    ("supervisor", "tickets:create"),
    ("supervisor", "agent_runs:read"),
    ("supervisor", "agent_runs:create"),
    ("supervisor", "agent_runs:cancel"),
    ("supervisor", "approvals:read"),
    ("supervisor", "approvals:decide:medium"),
    ("supervisor", "approvals:decide:high"),
    ("supervisor", "escalations:read"),
    ("supervisor", "escalations:update"),
    ("supervisor", "customers:read"),
    ("supervisor", "memory:read"),
    ("supervisor", "memory:write"),
    ("supervisor", "memory:erase"),
    ("supervisor", "privacy:export"),
    ("supervisor", "privacy:erase"),
    ("supervisor", "feedback:create"),
    ("supervisor", "kb:read"),
    ("supervisor", "analytics:read"),
    ("supervisor", "evals:run"),
    ("supervisor", "evals:read"),
    ("supervisor", "audit:read"),
    ("knowledge_manager", "feedback:create"),
    ("knowledge_manager", "kb:read"),
    ("knowledge_manager", "kb:manage"),
    ("knowledge_manager", "kb:publish"),
    ("knowledge_manager", "analytics:read"),
    ("knowledge_manager", "evals:run"),
    ("knowledge_manager", "evals:read"),
    ("admin", "tickets:read"),
    ("admin", "tickets:reply"),
    ("admin", "tickets:update"),
    ("admin", "tickets:create"),
    ("admin", "agent_runs:read"),
    ("admin", "agent_runs:create"),
    ("admin", "agent_runs:cancel"),
    ("admin", "approvals:read"),
    ("admin", "escalations:read"),
    ("admin", "escalations:update"),
    ("admin", "customers:read"),
    ("admin", "memory:read"),
    ("admin", "memory:write"),
    ("admin", "memory:erase"),
    ("admin", "privacy:export"),
    ("admin", "privacy:erase"),
    ("admin", "feedback:create"),
    ("admin", "kb:read"),
    ("admin", "kb:manage"),
    ("admin", "analytics:read"),
    ("admin", "evals:run"),
    ("admin", "evals:read"),
    ("admin", "admin:policies"),
    ("admin", "admin:users"),
    ("admin", "admin:api_keys"),
    ("admin", "admin:autopilot"),
    ("admin", "admin:templates"),
    ("admin", "audit:read"),
    ("auditor", "tickets:read"),
    ("auditor", "agent_runs:read"),
    ("auditor", "approvals:read"),
    ("auditor", "escalations:read"),
    ("auditor", "customers:read"),
    ("auditor", "memory:read"),
    ("auditor", "kb:read"),
    ("auditor", "analytics:read"),
    ("auditor", "evals:read"),
    ("auditor", "audit:read"),
    ("service", "tickets:read"),
    ("service", "tickets:reply"),
    ("service", "tickets:update"),
    ("service", "tickets:create"),
    ("service", "agent_runs:create"),
    ("service", "customers:read"),
    ("service", "feedback:create"),
)


def _in(values: Sequence[str]) -> str:
    """SQL list literal of the constant names above (no user input)."""
    return ", ".join("'" + v.replace("'", "''") + "'" for v in values)


def upgrade() -> None:
    # bindparams with values, so `alembic upgrade --sql` renders literals instead of NULL.
    for name in ROLES:
        op.execute(
            sa.text(
                "INSERT INTO roles (name) VALUES (:name) ON CONFLICT (name) DO NOTHING"
            ).bindparams(name=name)
        )
    for code in PERMISSIONS:
        op.execute(
            sa.text(
                "INSERT INTO permissions (code) VALUES (:code) ON CONFLICT (code) DO NOTHING"
            ).bindparams(code=code)
        )
    for role, code in GRANTS:
        op.execute(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission_id) "
                "SELECT r.id, p.id FROM roles r, permissions p "
                "WHERE r.name = :role AND p.code = :code ON CONFLICT DO NOTHING"
            ).bindparams(role=role, code=code)
        )


def downgrade() -> None:
    roles = f"SELECT id FROM roles WHERE name IN ({_in(ROLES)})"  # noqa: S608 - constants
    # Assignments to the seeded roles go too: they cannot outlive the roles.
    op.execute(f"DELETE FROM user_roles WHERE role_id IN ({roles})")  # noqa: S608 - constants
    op.execute(f"DELETE FROM role_permissions WHERE role_id IN ({roles})")  # noqa: S608
    op.execute(f"DELETE FROM permissions WHERE code IN ({_in(PERMISSIONS)})")  # noqa: S608
    op.execute(f"DELETE FROM roles WHERE name IN ({_in(ROLES)})")  # noqa: S608
