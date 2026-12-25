"""Core schema: the LLD §4.2 DDL.

Revision ID: 0001
Revises:
Create Date: 2026-12-25

The statements below are the LLD §4.2 DDL, verbatim, one per entry (asyncpg runs one
statement per execute). Keep them in step with the LLD and with app/db/models; the
integration test (tests/integration/test_migrations.py) fails if models and database drift.

Partitions: messages and audit_log are RANGE-partitioned on created_at. The LLD plans
monthly partitions from pg_partman, which the stock postgres:16 image does not ship.
Until partition maintenance lands, a DEFAULT partition takes every row.

Not here: row-level security, roles and grants, and the tenant-consistency triggers
(LLD §4.3, task P1-03).
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = [
    """
CREATE EXTENSION IF NOT EXISTS "pgcrypto"
    """,
    """
CREATE EXTENSION IF NOT EXISTS "citext"
    """,
    """
CREATE TABLE tenants (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  name          TEXT NOT NULL,
  region        TEXT NOT NULL DEFAULT 'us' CHECK (region IN ('us','eu')),  -- home cell, immutable (HLD §14.4)
  retention_months INT NOT NULL DEFAULT 24,  -- RULE-10, per region/tenant
  legal_hold    BOOLEAN NOT NULL DEFAULT FALSE,
  settings      JSONB NOT NULL DEFAULT '{}',
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
)
    """,
    """
CREATE TABLE users (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     UUID NOT NULL REFERENCES tenants(id),
  email         CITEXT NOT NULL,
  display_name  TEXT,
  idp_subject   TEXT UNIQUE,                -- OIDC 'sub'
  status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','disabled')),
  skills        TEXT[] NOT NULL DEFAULT '{}',  -- routing skills: billing, technical, security...
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, email)
)
    """,
    """
CREATE TABLE roles (
  id    SMALLSERIAL PRIMARY KEY,
  name  TEXT UNIQUE NOT NULL   -- agent, senior_agent, supervisor, knowledge_manager, admin, auditor, service
)
    """,
    """
CREATE TABLE permissions (
  id    SMALLSERIAL PRIMARY KEY,
  code  TEXT UNIQUE NOT NULL   -- e.g. tickets:read, approvals:decide:high
)
    """,
    """
CREATE TABLE role_permissions (
  role_id       SMALLINT REFERENCES roles(id) ON DELETE CASCADE,
  permission_id SMALLINT REFERENCES permissions(id) ON DELETE CASCADE,
  PRIMARY KEY (role_id, permission_id)
)
    """,
    """
CREATE TABLE user_roles (
  user_id UUID REFERENCES users(id) ON DELETE CASCADE,
  role_id SMALLINT REFERENCES roles(id),
  PRIMARY KEY (user_id, role_id)
)
    """,
    """
CREATE TABLE api_keys (
  id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id    UUID NOT NULL REFERENCES tenants(id),
  name         TEXT NOT NULL,
  key_prefix   TEXT NOT NULL,               -- first 8 chars for lookup
  key_hash     TEXT NOT NULL,               -- argon2id
  scopes       TEXT[] NOT NULL,
  rate_limit_per_min INT NOT NULL DEFAULT 600,
  expires_at   TIMESTAMPTZ,
  revoked_at   TIMESTAMPTZ,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
)
    """,
    """
CREATE TABLE customers (
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id      UUID NOT NULL REFERENCES tenants(id),
  external_id    TEXT,                       -- CRM id
  email          CITEXT,
  name_enc       BYTEA,                      -- field-level encrypted
  phone_enc      BYTEA,
  tier           TEXT NOT NULL DEFAULT 'standard' CHECK (tier IN ('standard','pro','enterprise','vip')),
  locale         TEXT DEFAULT 'en',
  memory_opt_out BOOLEAN NOT NULL DEFAULT FALSE,  -- consent: no long-term memory (BR-24)
  anonymised_at  TIMESTAMPTZ,
  created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, external_id),
  UNIQUE (tenant_id, email)
)
    """,
    """
CREATE TABLE tickets (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id       UUID NOT NULL REFERENCES tenants(id),
  number          BIGSERIAL UNIQUE,
  customer_id     UUID REFERENCES customers(id),
  channel         TEXT NOT NULL CHECK (channel IN ('chat','email','api','app')),
  subject         TEXT,
  status          TEXT NOT NULL DEFAULT 'new'
                  CHECK (status IN ('new','ai_processing','awaiting_customer','awaiting_approval',
                                    'escalated','human_handling','resolved','closed')),  -- §3.3
  category        TEXT,
  intent          TEXT,
  severity        TEXT CHECK (severity IN ('P1','P2','P3','P4')),
  sentiment       NUMERIC(3,2),
  language        TEXT,
  classification_confidence NUMERIC(4,3),
  mode            TEXT NOT NULL DEFAULT 'copilot' CHECK (mode IN ('copilot','autopilot','human')),
  assignee_id     UUID REFERENCES users(id),
  queue           TEXT CHECK (queue IN ('billing','technical_l2','security','legal','vip','general')),  -- §9 EscalationDecision.queue
  sla_due_at      TIMESTAMPTZ,
  resolution_type TEXT CHECK (resolution_type IN ('auto','assisted','human')),
  clarify_rounds  INT NOT NULL DEFAULT 0,      -- per ticket, survives runs (§8.3); reset on resolve/takeover
  human_confirm_asked_at TIMESTAMPTZ,          -- RULE-09: AI already asked "do you want a person?"
  risk_flags      TEXT[] NOT NULL DEFAULT '{}',  -- sticky hard flags seen on this ticket (§8.6)
  external_ref    TEXT,                       -- email thread id / ext ticket id
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  resolved_at     TIMESTAMPTZ,
  closed_at       TIMESTAMPTZ
)
    """,
    """
CREATE INDEX ix_tickets_tenant_status ON tickets (tenant_id, status, severity, created_at DESC)
    """,
    """
CREATE INDEX ix_tickets_customer ON tickets (customer_id, created_at DESC)
    """,
    """
CREATE TABLE messages (
  id           UUID NOT NULL DEFAULT gen_random_uuid(),
  ticket_id    UUID NOT NULL REFERENCES tickets(id),
  tenant_id    UUID NOT NULL,
  sender_type  TEXT NOT NULL CHECK (sender_type IN ('customer','ai','agent','system')),
  sender_id    UUID,
  body         TEXT NOT NULL,
  body_redacted TEXT,                         -- PII-masked version for LLM/logs
  attachments  JSONB NOT NULL DEFAULT '[]',
  metadata     JSONB NOT NULL DEFAULT '{}',   -- citations, model, guardrail flags
  visibility   TEXT NOT NULL DEFAULT 'public' CHECK (visibility IN ('public','internal')),
  consumed_by_run UUID,                       -- set when a run reads the message (§18.2)
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (id, created_at)
) PARTITION BY RANGE (created_at)
    """,
    """
CREATE TABLE messages_default PARTITION OF messages DEFAULT
    """,
    """
CREATE TABLE agent_runs (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     UUID NOT NULL REFERENCES tenants(id),
  ticket_id     UUID NOT NULL REFERENCES tickets(id),
  thread_id     TEXT NOT NULL,               -- LangGraph thread id = ticket id
  trigger       TEXT NOT NULL,               -- new_message, resume, manual
  status        TEXT NOT NULL CHECK (status IN ('queued','running','interrupted','completed','failed','cancelled')),
  graph_version TEXT NOT NULL,
  steps_count   INT NOT NULL DEFAULT 0,
  tool_calls    INT NOT NULL DEFAULT 0,
  tokens_in     INT NOT NULL DEFAULT 0,
  tokens_out    INT NOT NULL DEFAULT 0,
  cost_usd      NUMERIC(10,5) NOT NULL DEFAULT 0,
  error         JSONB,
  trace_id      TEXT,
  started_at    TIMESTAMPTZ,
  finished_at   TIMESTAMPTZ
)
    """,
    """
CREATE TABLE agent_steps (
  id           BIGSERIAL PRIMARY KEY,
  tenant_id    UUID NOT NULL REFERENCES tenants(id),
  run_id       UUID NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
  seq          INT NOT NULL,
  node         TEXT NOT NULL,                -- supervisor, knowledge, ...
  kind         TEXT NOT NULL CHECK (kind IN ('llm','tool','guardrail','decision')),
  input        JSONB,
  output       JSONB,
  latency_ms   INT,
  model        TEXT,
  tokens_in    INT, tokens_out INT,
  status       TEXT NOT NULL,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
)
    """,
    """
CREATE TABLE proposed_actions (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id       UUID NOT NULL REFERENCES tenants(id),
  run_id          UUID NOT NULL REFERENCES agent_runs(id),
  ticket_id       UUID NOT NULL REFERENCES tickets(id),
  action_type     TEXT NOT NULL,             -- issue_refund, send_password_reset...
  params          JSONB NOT NULL,
  amount_usd      NUMERIC(12,2),              -- money actions: amount converted to USD (decision Q2)
  fx_rate         NUMERIC(14,6),              -- rate used for the conversion
  fx_rate_date    DATE,
  rationale       TEXT NOT NULL,
  evidence        JSONB NOT NULL DEFAULT '[]',
  risk_level      TEXT NOT NULL CHECK (risk_level IN ('low','medium','high','critical')),
  policy_decision TEXT NOT NULL CHECK (policy_decision IN ('auto_approve','require_agent','require_supervisor','deny')),
  policy_rule_id  TEXT,
  status          TEXT NOT NULL DEFAULT 'proposed'
                  CHECK (status IN ('proposed','pending_approval','approved','rejected','executing','succeeded','failed','denied','expired','cancelled')),
  final_params    JSONB,                      -- params to execute: approver's edit or params (§14.3)
  executing_since TIMESTAMPTZ,
  idempotency_key TEXT UNIQUE NOT NULL,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
)
    """,
    """
CREATE TABLE approval_requests (
  id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id       UUID NOT NULL REFERENCES tenants(id),
  run_id          UUID NOT NULL REFERENCES agent_runs(id),
  interrupt_id    TEXT NOT NULL,             -- LangGraph interrupt this request belongs to (§8.4)
  action_id       UUID UNIQUE NOT NULL REFERENCES proposed_actions(id),
  required_role   TEXT NOT NULL CHECK (required_role IN ('agent','senior_agent','supervisor')),  -- lowest role that may decide (§14.2)
  status          TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected','expired')),
  decided_by      UUID REFERENCES users(id),
  decision_reason TEXT,
  edited_params   JSONB,
  expires_at      TIMESTAMPTZ NOT NULL,
  decided_at      TIMESTAMPTZ,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
)
    """,
    """
CREATE INDEX ix_approvals_pending ON approval_requests (status, expires_at) WHERE status = 'pending'
    """,
    """
CREATE INDEX ix_approvals_interrupt ON approval_requests (run_id, interrupt_id)
    """,
    """
CREATE TABLE action_executions (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     UUID NOT NULL REFERENCES tenants(id),
  action_id     UUID NOT NULL REFERENCES proposed_actions(id),
  attempt       INT NOT NULL,
  mcp_server    TEXT NOT NULL,
  tool_name     TEXT NOT NULL,
  request       JSONB NOT NULL,
  response      JSONB,
  status        TEXT NOT NULL CHECK (status IN ('succeeded','failed','compensated')),
  error         TEXT,
  executed_at   TIMESTAMPTZ NOT NULL DEFAULT now()
)
    """,
    """
CREATE TABLE escalations (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     UUID NOT NULL REFERENCES tenants(id),
  ticket_id     UUID NOT NULL REFERENCES tickets(id),
  reason_codes  TEXT[] NOT NULL,             -- SECURITY, LEGAL, LOW_CONFIDENCE, VIP_NEGATIVE, CUSTOMER_REQUEST...
  risk_score    NUMERIC(4,3) NOT NULL,
  queue         TEXT NOT NULL CHECK (queue IN ('billing','technical_l2','security','legal','vip','general')),
  priority      TEXT NOT NULL CHECK (priority IN ('P1','P2','P3','P4')),
  handover      JSONB NOT NULL,              -- HandoverPackage
  status        TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','acknowledged','resolved')),
  sla_due_at    TIMESTAMPTZ NOT NULL,
  acknowledged_by UUID REFERENCES users(id),
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
)
    """,
    """
CREATE TABLE ticket_summaries (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   UUID NOT NULL REFERENCES tenants(id),
  ticket_id   UUID NOT NULL REFERENCES tickets(id),
  kind        TEXT NOT NULL CHECK (kind IN ('handover','closure','rolling')),
  summary     JSONB NOT NULL,                -- TicketSummary schema
  model       TEXT,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
)
    """,
    """
CREATE TABLE memory_facts (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     UUID NOT NULL,
  customer_id   UUID NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  key           TEXT NOT NULL,               -- preferred_channel, os, recurring_issue...
  value         TEXT NOT NULL,
  confidence    NUMERIC(4,3) NOT NULL,
  source_ticket UUID REFERENCES tickets(id),
  version       INT NOT NULL DEFAULT 1,
  is_active     BOOLEAN NOT NULL DEFAULT TRUE,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
)
    """,
    """
CREATE UNIQUE INDEX ux_memory_fact_active ON memory_facts (customer_id, key) WHERE is_active
    """,
    """
CREATE TABLE memory_episodes (
  id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id    UUID NOT NULL,
  customer_id  UUID NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  ticket_id    UUID REFERENCES tickets(id),
  summary      TEXT NOT NULL,
  outcome      TEXT,
  vector_id    UUID,                         -- id in Qdrant customer_memory
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
)
    """,
    """
CREATE TABLE kb_sources (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   UUID NOT NULL,
  type        TEXT NOT NULL CHECK (type IN ('upload','url','confluence','notion','git','tickets')),
  config      JSONB NOT NULL,
  visibility  TEXT NOT NULL DEFAULT 'public',
  schedule    TEXT,                          -- cron for re-sync
  last_synced_at TIMESTAMPTZ
)
    """,
    """
CREATE TABLE kb_documents (
  id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id    UUID NOT NULL REFERENCES tenants(id),
  source_id    UUID NOT NULL REFERENCES kb_sources(id) ON DELETE CASCADE,
  title        TEXT NOT NULL,
  uri          TEXT,
  product      TEXT, version TEXT, language TEXT DEFAULT 'en',
  visibility   TEXT NOT NULL DEFAULT 'public',
  content_hash TEXT NOT NULL,
  status       TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('draft','pending_review','active','archived')),
  origin       TEXT NOT NULL DEFAULT 'human' CHECK (origin IN ('human','ai_generated')),
  updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
)
    """,
    """
CREATE TABLE kb_chunks (
  id           UUID PRIMARY KEY,             -- same as Qdrant point id
  tenant_id    UUID NOT NULL REFERENCES tenants(id),
  document_id  UUID NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
  parent_id    UUID,                         -- parent section for context expansion
  ordinal      INT NOT NULL,
  heading_path TEXT[],
  text         TEXT NOT NULL,
  token_count  INT NOT NULL
)
    """,
    """
CREATE TABLE feedback (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   UUID NOT NULL REFERENCES tenants(id),
  ticket_id   UUID REFERENCES tickets(id),
  message_id  UUID,
  source      TEXT NOT NULL CHECK (source IN ('customer','agent')),
  type        TEXT NOT NULL CHECK (type IN ('thumbs','csat','correction','rejection_reason')),
  score       INT,
  comment     TEXT,
  original    TEXT, corrected TEXT,
  created_by  UUID,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
)
    """,
    """
CREATE TABLE audit_log (
  id          BIGSERIAL,
  tenant_id   UUID NOT NULL,
  actor_type  TEXT NOT NULL CHECK (actor_type IN ('user','ai','system','service')),
  actor_id    TEXT NOT NULL,
  action      TEXT NOT NULL,                 -- approval.decided, action.executed, policy.updated...
  resource    TEXT NOT NULL,
  resource_id TEXT,
  details     JSONB NOT NULL,
  ip          INET,
  trace_id    TEXT,
  prev_hash   TEXT,
  chain_seq   BIGINT NOT NULL,               -- position in the tenant's chain
  hash        TEXT NOT NULL,                 -- sha256(prev_hash || canonical_json(row))
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (id, created_at)
) PARTITION BY RANGE (created_at)
    """,
    """
CREATE TABLE audit_log_default PARTITION OF audit_log DEFAULT
    """,
    """
CREATE UNIQUE INDEX ux_audit_chain ON audit_log (tenant_id, chain_seq, created_at)
    """,
    """
CREATE TABLE policies (
  tenant_id   UUID NOT NULL REFERENCES tenants(id),
  id          TEXT NOT NULL,                 -- refund.tiered
  version     INT NOT NULL,
  definition  JSONB NOT NULL,                -- see §14.1
  is_active   BOOLEAN NOT NULL DEFAULT FALSE,
  updated_by  UUID,
  updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id, version)
)
    """,
    """
CREATE UNIQUE INDEX ux_policies_active ON policies (tenant_id, id) WHERE is_active
    """,
    """
CREATE TABLE outbox (                        -- transactional outbox (§18.2)
  id           BIGSERIAL PRIMARY KEY,
  tenant_id    UUID NOT NULL REFERENCES tenants(id),
  topic        TEXT NOT NULL,                 -- queue:agent, ws:tenant, ...
  payload      JSONB NOT NULL,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  published_at TIMESTAMPTZ
)
    """,
    """
CREATE INDEX ix_outbox_unpublished ON outbox (id) WHERE published_at IS NULL
    """,
    """
CREATE TABLE message_templates (             -- holding and handoff messages (RULE-04, FR-ESC-05)
  tenant_id   UUID NOT NULL REFERENCES tenants(id),
  id          TEXT NOT NULL,                 -- holding.security, holding.human_handoff, ...
  language    TEXT NOT NULL,
  version     INT NOT NULL,
  body        TEXT NOT NULL,                 -- only {ticket_number} and {eta} placeholders
  legal_approved_by UUID,                    -- required for RULE-04 risk types
  is_active   BOOLEAN NOT NULL DEFAULT FALSE,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id, language, version)
)
    """,
    """
CREATE TABLE eval_runs (
  id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id   UUID REFERENCES tenants(id),   -- NULL = platform eval on the shared gold sets (§21.1)
  dataset     TEXT NOT NULL,
  git_sha     TEXT NOT NULL,
  config      JSONB NOT NULL,                -- models, prompts version, retrieval params
  metrics     JSONB,
  status      TEXT NOT NULL,
  started_at  TIMESTAMPTZ, finished_at TIMESTAMPTZ
)
    """,
]

# Reverse dependency order. Dropping a partitioned table drops its partitions.
# The extensions stay: other schemas in the database may use them.
TABLES = [
    "eval_runs",
    "message_templates",
    "outbox",
    "policies",
    "audit_log",
    "feedback",
    "kb_chunks",
    "kb_documents",
    "kb_sources",
    "memory_episodes",
    "memory_facts",
    "ticket_summaries",
    "escalations",
    "action_executions",
    "approval_requests",
    "proposed_actions",
    "agent_steps",
    "agent_runs",
    "messages",
    "tickets",
    "customers",
    "api_keys",
    "user_roles",
    "role_permissions",
    "permissions",
    "roles",
    "users",
    "tenants",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"DROP TABLE {table}")
