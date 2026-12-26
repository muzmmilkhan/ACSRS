# Phase & Task Tracker

## Autonomous Customer Support & Resolution Platform (ACSRP)

| Field | Value |
|---|---|
| Document ID | ACSRP-TRK-001 |
| Version | 1.0 |
| Date | 2026-12-25 |
| Owner | Delivery Lead / PM |
| Source | BRD §15 (roadmap), PRD §9 (release plan), HLD, LLD |

---

## 1. How to Use This Tracker

- **Status:** ⬜ Todo · 🟨 In progress · 🔍 In review · ✅ Done · ⛔ Blocked
- **Owner (role):** PM = Product/Delivery · BE = Backend · AI = AI/Agents · FE = Frontend · PLAT = Platform/DevOps · QA = Quality · SEC = Security
- **Wk:** target week from project start (W1 = first week of Phase 0).
- **Refs:** requirement IDs (BR/FR/NFR/RULE) and design sections (HLD §, LLD §).
- When you change a task's status, update the counts in §2.
- Task IDs are permanent. Add new tasks at the end of their phase; do not renumber.
- **Claude workflow:** `/plan P1-14` → `/implement` → `/review` → set status ✅.

---

## 2. Phase Summary

| Phase | Name | Weeks | Tasks | Done | Progress | Status |
|---|---|---|---|---|---|---|
| 0 | Discovery & Foundations | W1–W2 | 11 | 11 | 100% | ✅ |
| 1 | MVP – Co-pilot | W3–W12 | 43 | 13 | 30% | 🟨 |
| 2 | Autonomous Tier-1 | W13–W20 | 21 | 0 | 0% | ⬜ |
| 3 | GA & Multi-Cloud | W21–W24 | 16 | 0 | 0% | ⬜ |
| 4 | Optimise | W25+ | 7 | 0 | 0% | ⬜ |
| **Total** | | | **98** | **24** | **24%** | |

### Milestones

| ID | Milestone | Target | Exit Criteria | Status |
|---|---|---|---|---|
| M0 | Design sign-off | W2 | BRD/PRD/HLD/LLD approved; open questions answered | ✅ |
| M1 | MVP (v0.1) | W12 | AI drafts accepted ≥ 60%; eval gates pass | ⬜ |
| M2 | Beta (v0.5) | W20 | ≥ 30% autonomous resolution; 0 unauthorized actions | ⬜ |
| M3 | GA (v1.0) | W24 | 99.9% SLO in staging; pen test passed; 3 clouds deployed | ⬜ |
| M4 | KPI targets | W48 | BRD §9 targets met | ⬜ |

---

## 3. Phase 0 – Discovery & Foundations (W1–W2)

**Goal:** decisions made, repo and local stack ready, first eval data collected.

| ID | Task | Refs | Owner | Wk | Depends | Status |
|---|---|---|---|---|---|---|
| P0-01 | Resolve open questions Q1–Q6 (CRM/billing systems, currency thresholds, autopilot categories, primary cloud, residency, self-hosted models) | PRD §12 | PM | W1 | – | ✅ |
| P0-02 | Sign off business rules, approval thresholds and escalation rules | BRD §8, RULE-01..10 | PM | W1 | – | ✅ |
| P0-03 | Data audit: documentation sources and 12 months of historical tickets | BRD §10, `docs/08-DATA-AUDIT.md` | AI | W1 | – | ✅ |
| P0-04 | Choose the primary production cloud; create cloud accounts and quotas | HLD §15, BRD §12 | PLAT | W1 | P0-01 | ✅ |
| P0-05 | Architecture sign-off of BRD/PRD/HLD/LLD | BRD §1.2 | PM | W2 | P0-01, P0-02 | ✅ |
| P0-06 | `git init`, monorepo scaffold, branch protection, CODEOWNERS | LLD §2 | PLAT | W1 | – | ✅ |
| P0-07 | CI skeleton: ruff, mypy, pytest, eslint, tsc, vitest | LLD §25.5 | PLAT | W2 | P0-06 | ✅ |
| P0-08 | Docker Compose local stack (Postgres, Redis, Qdrant, OTel, Langfuse) | LLD §25.2 | PLAT | W2 | P0-06 | ✅ |
| P0-09 | Fill in the CLAUDE.md **Commands** section (build, test, lint, local stack) | CLAUDE.md | PLAT | W2 | P0-07, P0-08 | ✅ |
| P0-10 | Gold eval datasets v0: 200 classification items, 50 RAG Q&A items | LLD §21.1 | AI / QA | W2 | P0-03 | ✅ |
| P0-11 | Security & privacy kickoff: DPA with LLM provider, data classification, threat model | BRD §16, NFR-07/08, `docs/09-SECURITY-PRIVACY.md` | SEC | W2 | – | ✅ |

---

## 4. Phase 1 – MVP Co-pilot (W3–W12)

**Goal:** chat, email and API intake; classification; RAG over docs and tickets; read-only customer context; AI drafts reviewed by agents; rule-based escalation; dashboard basics.

### E1.1 Backend Foundation

| ID | Task | Refs | Owner | Wk | Depends | Status |
|---|---|---|---|---|---|---|
| P1-01 | FastAPI skeleton: config, structured logging, RFC 7807 errors, `/healthz` `/readyz` | LLD §3, §20.1, §26 | BE | W3 | P0-08 | ✅ |
| P1-02 | SQLAlchemy models + Alembic migrations for the core DDL | LLD §4.2 | BE | W3 | P1-01 | ✅ |
| P1-03 | Tenant context middleware + Postgres row-level security | LLD §4.3, FR-ADM-06 | BE | W4 | P1-02 | ✅ |
| P1-04 | OIDC token exchange, access JWT, refresh rotation, revocation | LLD §16.1, FR-ADM-01 | BE | W4 | P1-02 | ✅ |
| P1-05 | RBAC: seed roles/permissions, `require()` dependency | LLD §16.3–16.4, BR-22 | BE | W4 | P1-04 | ✅ |
| P1-06 | API keys (argon2id, prefix lookup, scopes) | LLD §17.1 | BE | W5 | P1-05 | ✅ |
| P1-07 | Redis sliding-window rate limiter + rate-limit headers | LLD §17.2, FR-ADM-03 | BE | W5 | P1-01 | ✅ |
| P1-08 | Hash-chained, append-only audit log service | LLD §4.2, BR-23 | BE | W5 | P1-02 | ✅ |

### E1.2 Intake & Workers

| ID | Task | Refs | Owner | Wk | Depends | Status |
|---|---|---|---|---|---|---|
| P1-09 | Ticket & message services + ticket state machine | LLD §3.3, FR-INT-04 | BE | W5 | P1-02 | ✅ |
| P1-10 | Ticket REST endpoints (create, list, detail, reply, takeover) | LLD §7.2, FR-INT-03 | BE | W6 | P1-09, P1-05 | ✅ |
| P1-11 | Widget sessions, messages and WebSocket streaming via Redis pub/sub | LLD §7.2, §19, FR-INT-01 | BE | W6 | P1-09 | ✅ |
| P1-12 | Inbound email webhook: HMAC check, threading, outbound adapter | FR-INT-02, LLD §17.1 | BE | W7 | P1-09 | ✅ |
| P1-13 | Celery workers, queues, per-ticket lock, DLQ | LLD §18 | BE | W6 | P1-01 | ✅ |

### E1.3 LLM Gateway & Guardrails

| ID | Task | Refs | Owner | Wk | Depends | Status |
|---|---|---|---|---|---|---|
| P1-14 | LLM gateway: task→model routing, structured outputs, streaming, retries, token/cost accounting | LLD §10 | AI | W4 | P1-01 | ⬜ |
| P1-15 | PII masking / unmasking with Presidio | LLD §10.3, §15, RULE-07 | AI | W5 | P1-14 | ⬜ |
| P1-16 | Input guardrails: size limits, prompt-injection detection, risk keywords | LLD §15, FR-UND-06 | AI | W6 | P1-14 | ⬜ |
| P1-17 | Output guardrails v1: schema validation, PII leakage, AI disclosure | LLD §15, BR-25 | AI | W7 | P1-14 | ⬜ |

### E1.4 Knowledge / RAG

| ID | Task | Refs | Owner | Wk | Depends | Status |
|---|---|---|---|---|---|---|
| P1-18 | Qdrant collections and payload indexes (`kb_docs`, `resolved_tickets`, `customer_memory`) | LLD §6 | AI | W4 | P0-08 | ⬜ |
| P1-19 | Ingestion pipeline: loaders, structure-aware chunking, enrichment, dense + sparse embeddings | LLD §12.1, FR-KNW-01/02 | AI | W5 | P1-18 | ⬜ |
| P1-20 | Hybrid search (dense + sparse, RRF) + cross-encoder rerank + parent expansion | LLD §12.2, FR-KNW-03/04 | AI | W6 | P1-19 | ⬜ |
| P1-21 | Build the resolved-tickets index from historical tickets (PII-scrubbed) | FR-KNW-06, LLD §12.1 | AI | W7 | P1-19, P1-15 | ⬜ |
| P1-22 | Knowledge agent: agentic retrieval loop, citations, groundedness check | LLD §12.3, FR-KNW-05/07 | AI | W8 | P1-20, P1-14 | ⬜ |
| P1-23 | KB admin APIs: sources, sync, upload, debug search | LLD §7.2 | BE | W7 | P1-19 | ⬜ |

### E1.5 Agents & Orchestration

| ID | Task | Refs | Owner | Wk | Depends | Status |
|---|---|---|---|---|---|---|
| P1-24 | `SupportState`, graph skeleton, Postgres checkpointer, run/step persistence | LLD §8.1–8.2, §4.4 | AI | W6 | P1-13, P1-14 | ⬜ |
| P1-25 | Supervisor: classification + routing + loop guards | LLD §8.3, §8.5, FR-UND-01..07 | AI | W7 | P1-24 | ⬜ |
| P1-26 | MCP servers with read tools for CRM, billing and orders (mock adapters) | LLD §11.1 | BE | W7 | P1-01 | ⬜ |
| P1-27 | Customer agent (read-only context through MCP, Redis cache) | FR-CUS-01..05, LLD §11.2 | AI | W8 | P1-26, P1-24 | ⬜ |
| P1-28 | Resolution agent v1: plan + draft reply only (co-pilot mode) | FR-RES-01/05/06 | AI | W9 | P1-22, P1-27 | ⬜ |
| P1-29 | Rule-based escalation + Escalation agent + handover package + holding message + P1 on-call paging with 5-min re-page | FR-ESC-01..06, RULE-03, RULE-04 | AI | W9 | P1-25, P1-16 | ⬜ |
| P1-30 | Ticket summaries (handover, closure) | FR-LRN-01, LLD §9 | AI | W10 | P1-24 | ⬜ |
| P1-31 | Short-term conversation memory in Redis + rolling summary | FR-MEM-01, LLD §5, §13.1 | AI | W8 | P1-24 | ⬜ |

### E1.6 Frontend

| ID | Task | Refs | Owner | Wk | Depends | Status |
|---|---|---|---|---|---|---|
| P1-32 | Next.js scaffold, Auth.js OIDC, `<Can>` RBAC guards, API client | LLD §23.1 | FE | W4 | P1-04 | ⬜ |
| P1-33 | Ticket inbox with filters and SLA timers | FR-UI-02 | FE | W7 | P1-10, P1-32 | ⬜ |
| P1-34 | Ticket workspace: thread, AI analysis panel, customer panel, draft editor | FR-UI-03, LLD §23.2 | FE | W9 | P1-33, P1-28 | ⬜ |
| P1-35 | Agent trace viewer (nodes, tool calls, tokens, latency) | FR-UI-04 | FE | W10 | P1-24, P1-34 | ⬜ |
| P1-36 | Escalation queue | FR-UI-06 | FE | W10 | P1-29 | ⬜ |
| P1-37 | Admin basics: users, roles, channel modes | FR-UI-11 | FE | W10 | P1-05 | ⬜ |
| P1-38 | Customer chat widget: streaming, AI disclosure, "Talk to a human", CSAT prompt | FR-UI-14, BR-17 | FE | W8 | P1-11 | ⬜ |
| P1-39 | Dashboard WebSocket live updates | FR-UI-13, LLD §19 | FE | W9 | P1-11, P1-32 | ⬜ |

### E1.7 Quality & Operations

| ID | Task | Refs | Owner | Wk | Depends | Status |
|---|---|---|---|---|---|---|
| P1-40 | OpenTelemetry tracing + Langfuse LLM traces | LLD §20.2, NFR-09 | PLAT | W6 | P1-01 | ⬜ |
| P1-41 | Eval harness v1 + CI eval gate (classification, RAG) | LLD §21, NFR-10 | AI | W9 | P0-10, P1-22 | ⬜ |
| P1-42 | Graph tests with scripted LLM; integration tests with testcontainers | LLD §27 | QA | W11 | P1-28, P1-29 | ⬜ |
| P1-43 | **MVP exit review (M1)** | BRD §15 | PM | W12 | all P1 | ⬜ |

---

## 5. Phase 2 – Autonomous Tier-1 (W13–W20)

**Goal:** governed action execution with HITL, troubleshooting, long-term memory, guardrails v2, learning loop, primary-cloud deployment.

| ID | Task | Refs | Owner | Wk | Depends | Status |
|---|---|---|---|---|---|---|
| P2-01 | Action catalogue with strict parameter schemas | PRD §4.6.1, BR-13 | BE | W13 | – | ⬜ |
| P2-02 | Policy engine: versioned policies, sandboxed expressions, decisions, overrides | LLD §14.1–14.2, RULE-01/02 | BE | W14 | P2-01 | ⬜ |
| P2-03 | Action executor: idempotency, retries, failure handling, audit | LLD §14.3, FR-RES-04 | BE | W15 | P2-02, P1-08 | ⬜ |
| P2-04 | MCP write tools: billing, orders, identity, tickets | LLD §11.1 | BE | W15 | P1-26 | ⬜ |
| P2-05 | MCP service auth (service JWT / mTLS) + circuit breaker | LLD §11.3 | PLAT | W15 | P2-04 | ⬜ |
| P2-06 | HITL approvals: `interrupt()`/resume, approval service, expiry job | LLD §8.4, §18, BR-12 | AI / BE | W16 | P2-03 | ⬜ |
| P2-07 | Approvals inbox UI (approve / edit / reject with reason) | FR-UI-05 | FE | W16 | P2-06 | ⬜ |
| P2-08 | Customer identity verification (OTP / signed host JWT) | LLD §16.2 | BE | W14 | P1-11 | ⬜ |
| P2-09 | Troubleshooting agent + diagnostics MCP server | FR-TRB-01..06 | AI | W15 | P1-25 | ⬜ |
| P2-10 | Clarify node with round limits | LLD §8.3, FR-TRB-04 | AI | W14 | P1-25 | ⬜ |
| P2-11 | Autopilot mode per intent (Q3 list, entry gate), optionally restricted by channel | FR-RES-06, LLD §8.6 | AI / BE | W17 | P2-06 | ⬜ |
| P2-12 | Long-term memory: fact extraction, episodes, recall, versioning | LLD §13, FR-MEM-02..04 | AI | W16 | P1-31 | ⬜ |
| P2-13 | Customer 360 page with memory editor + GDPR erasure | FR-UI-07, FR-MEM-05 | FE / BE | W17 | P2-12 | ⬜ |
| P2-14 | Guardrails v2: groundedness, commitment check, cross-customer leakage, toxicity | LLD §15, RULE-06 | AI | W17 | P1-17 | ⬜ |
| P2-15 | Feedback capture: thumbs, CSAT, draft-edit tracking | FR-LRN-02 | FE / BE | W17 | P1-34 | ⬜ |
| P2-16 | Learning jobs: index resolved tickets, nightly KB mining | FR-LRN-03, LLD §18 | AI | W18 | P1-21, P2-15 | ⬜ |
| P2-17 | KB review workflow UI (publish / reject AI-drafted articles) | FR-UI-08, RULE-08 | FE | W18 | P2-16 | ⬜ |
| P2-18 | Escalation notifications (Slack/Teams/email) + SLA monitor and re-escalation | FR-ESC-06/07 | BE | W18 | P1-29 | ⬜ |
| P2-19 | Eval datasets: e2e scenarios + safety red-team; action-correctness metrics | LLD §21.1–21.2 | AI / QA | W18 | P1-41 | ⬜ |
| P2-20 | Helm chart; deploy to primary cloud (dev, staging) | LLD §25.3, HLD §14 | PLAT | W19 | P0-04 | ⬜ |
| P2-21 | **Beta exit review (M2)** | BRD §15 | PM | W20 | all P2 | ⬜ |

---

## 6. Phase 3 – GA & Multi-Cloud (W21–W24)

**Goal:** hardened, observable and deployed on AWS, Azure and GCP.

| ID | Task | Refs | Owner | Wk | Depends | Status |
|---|---|---|---|---|---|---|
| P3-01 | Terraform module interface + AWS implementation | LLD §25.4, HLD §15 | PLAT | W21 | P2-20 | ⬜ |
| P3-02 | Terraform Azure implementation | LLD §25.4, HLD §15 | PLAT | W22 | P3-01 | ⬜ |
| P3-03 | Terraform GCP implementation | LLD §25.4, HLD §15 | PLAT | W22 | P3-01 | ⬜ |
| P3-04 | Cloud adapters: object storage, queue, secrets, email | HLD §15, BR-28 | BE | W21 | – | ⬜ |
| P3-05 | CI/CD multi-cloud matrix + canary rollouts | LLD §25.5 | PLAT | W23 | P3-01..03 | ⬜ |
| P3-06 | Grafana dashboards + alert rules | LLD §20.3–20.4 | PLAT | W21 | P1-40 | ⬜ |
| P3-07 | Analytics page + KPI APIs | FR-UI-09, BR-26 | FE / BE | W21 | P2-15 | ⬜ |
| P3-08 | Evals page + online sampling and QA review | FR-UI-10, LLD §21.3 | FE / AI | W22 | P2-19 | ⬜ |
| P3-09 | Audit log UI + export | FR-UI-12 | FE | W22 | P1-08 | ⬜ |
| P3-10 | Load test: 500 concurrent chats, 50k tickets/day | NFR-01..04 | QA | W23 | P2-20 | ⬜ |
| P3-11 | Chaos tests for degradation paths (LLM, MCP, Redis, Qdrant outages) | HLD §17 | QA | W23 | P2-20 | ⬜ |
| P3-12 | Security: SAST/DAST, red-team run, external pen test | LLD §27, NFR-07 | SEC | W23 | P2-20 | ⬜ |
| P3-13 | Backups, PITR, DR drill (RPO 15 min / RTO 1 h) | HLD §17, NFR-06 | PLAT | W24 | P3-01 | ⬜ |
| P3-14 | Accessibility audit (WCAG 2.1 AA) | NFR-12 | FE | W23 | P1-34 | ⬜ |
| P3-15 | Agent training, runbooks, change management | BRD §10, R-07 | PM | W24 | – | ⬜ |
| P3-16 | **GA go/no-go (M3)** | BRD §15 | PM | W24 | all P3 | ⬜ |

---

## 7. Phase 4 – Optimise (W25+)

| ID | Task | Refs | Owner | Wk | Depends | Status |
|---|---|---|---|---|---|---|
| P4-01 | Multilingual support (5 additional languages) | BR-04, FR-UND-05 | AI | W26 | M3 | ⬜ |
| P4-02 | KB gap report | FR-KNW-11 | AI | W26 | P1-22 | ⬜ |
| P4-03 | Cost optimisation: prompt caching, model tiering and effort review | NFR-11, BRD R-06 | AI | W28 | M3 | ⬜ |
| P4-04 | Multi-tenant hardening | FR-ADM-06 | BE | W30 | P1-03 | ⬜ |
| P4-05 | Voice channel discovery | BRD §5.2 | PM | W30 | – | ⬜ |
| P4-06 | Quarterly LLM-judge calibration against human labels | LLD §21.3 | AI | W36 | P3-08 | ⬜ |
| P4-07 | KPI review against BRD targets (M4) | BRD §9 | PM | W48 | – | ⬜ |

---

## 8. Critical Path

```mermaid
flowchart LR
    P0-08 --> P1-01 --> P1-14 --> P1-24 --> P1-25 --> P1-28 --> P1-43
    P1-18 --> P1-19 --> P1-20 --> P1-22 --> P1-28
    P1-43 --> P2-02 --> P2-03 --> P2-06 --> P2-11 --> P2-21
    P2-21 --> P3-01 --> P3-05 --> P3-16
```

---

## 9. Risks & Blockers Log

| Date | Task | Issue | Impact | Owner | Resolution | Status |
|---|---|---|---|---|---|---|
| 2026-12-25 | P0-07 | Local package indexes (uv and npm) are internal mirrors; lock files built from them point at URLs GitHub Actions can't reach, and the uv mirror lacks `langchain>=1.7.1` | CI can't run until `apps/api/uv.lock` and `apps/web/package-lock.json` are generated against public PyPI / npmjs | Repo owner | Both lock files regenerated against PyPI / npmjs (all entries resolved + integrity) | ✅ Resolved |
| 2026-12-25 | P0-03 | No real docs or historical tickets are available; the audit kit was only run on synthetic data | P1-21 (resolved-tickets index), eval sets v1 and volume sizing (NFR-04, BR-29) rest on synthetic data until exports arrive | Support Ops | Get read-only US exports and run the audit (docs/08-DATA-AUDIT.md §7) before P1-21 and P1-41 | ⬜ Open |
| 2026-12-25 | P0-11 | AWS / Bedrock data processing terms not yet reviewed against the DPA checklist | No real customer data may be processed (RULE-07) | Legal / Repo owner | SP-01 in docs/09-SECURITY-PRIVACY.md | ⬜ Open |

## 10. Decisions Log

| Date | Decision | Context / Task | Decided by |
|---|---|---|---|
| 2026-12-25 | Backend lives in `apps/api/` (uv app, not a package) on Python 3.13; HLD §18, LLD §25.1 and CLAUDE.md updated from 3.12 | P0-07 | Repo owner |
| 2026-12-25 | Frontend CI runs on a minimal TypeScript skeleton until the Next.js app lands; TypeScript pinned to `~6.0.3` because typescript-eslint 8 supports `<6.1` | P0-07 | Repo owner |
| 2026-12-25 | `main` protected: PR + both CI checks required, 0 approving reviews (single maintainer), no force push or deletion; `@muzmmilkhan` owns all paths in CODEOWNERS | P0-06 | Repo owner |
| 2026-12-25 | Local stack in `infra/compose`: localhost-only ports, Postgres on host port 5433 in local `.env` (5432 taken); Langfuse v3 under `observability` profile; MinIO via `cgr.dev/chainguard/minio` pinned by digest (`minio/minio` no longer on Docker Hub) | P0-08 | Repo owner |
| 2026-12-25 | Eval datasets v0 are synthetic (fictional company Nimbus, 10-doc KB incl. 1 internal doc) because the data audit (P0-03) isn't done; replace or extend with real/anonymised data in v1. Validator runs in CI | P0-10 | Repo owner |
| 2026-12-25 | All Phase 0 decision-sheet recommendations approved (Q1–Q6, RULE-01–10): mocks modelled on Stripe/HubSpot; USD thresholds with daily FX and region overrides; 6 autopilot intents behind an eval gate; AWS primary; US-only until EU customers; self-hosted embeddings/reranker; RULE-01/-04/-07/-09 conflicts resolved. See docs/06-PHASE0-DECISIONS.md | P0-01, P0-02, P0-04 | Repo owner |
| 2026-12-25 | Architecture review decisions approved: Supervisor routing on the mid-tier model, troubleshooting/resolution on the frontier model (AR-14); autopilot for the Q3 intents may start in Beta per intent once gated, BR-04 languages in Phase 4 (AR-21); category accuracy ≥ 92%, intent macro-F1 ≥ 0.90, P1 recall ≥ 0.98, faithfulness ≥ 0.95 before guardrails, hallucination < 2% of sent answers (AR-22). See docs/07-ARCHITECTURE-REVIEW.md | P0-05 | Repo owner |
| 2026-12-25 | Architecture signed off (BRD/PRD/HLD v1.2, LLD v1.2): all 29 review findings and all 24 verification findings fixed; no open blockers. See docs/07-ARCHITECTURE-REVIEW.md (ACSRP-REV-001) | P0-05 | Repo owner |
| 2026-12-25 | P0-03 closed with the audit method and tooling (`docs/08-DATA-AUDIT.md`, `scripts/data_audit/audit.py`, tests in CI) because no real data exists yet; the audit runs on real exports as a follow-up before P1-21 and P1-41 | P0-03 | Repo owner |
| 2026-12-25 | MVP/Beta reach Claude through Amazon Bedrock in the US cell (`us-east-1`), not the direct Anthropic API: in-region inference (Q5) and one processor agreement with AWS. Direct API needs its own DPA before it is enabled. LLD §10.2/§24 and HLD §15 updated | P0-11 | Repo owner |
| 2026-12-26 | Staff accounts are invite-only: a tenant admin creates the user first, the first login with a verified email binds the IdP subject, and logging in never creates users. One platform IdP (`OIDC_ISSUER`); an email invited to several tenants picks one with `tenant_id`. LLD §16.1 | P1-04 | Repo owner |
| 2026-12-26 | P1-05 includes a bootstrap command (`python -m app.cli bootstrap`) that creates a tenant and invites its first admin, since login is invite-only. The backend `/admin/users` endpoints (invite, set roles, disable; must bump `permsver`) have no tracker task yet; P1-37 is frontend only. Bootstrap writes no audit row yet; P1-08 adds one | P1-05 | Repo owner |
| 2026-12-26 | P1-06 adds list (`GET`) and revoke (`DELETE /admin/api-keys/{id}`) next to create, and limits API key scopes to the `service` role's permissions (no admin, approval or privacy permissions on keys) | P1-06 | Repo owner |
| 2026-12-26 | P1-07: auth endpoint limits are 10/min per IP per endpoint (not shared); a new 30/min limit on failed API key authentications (malformed/unknown keys per IP, wrong secrets per key and IP; after review, access tokens and expired or revoked credentials are not counted, so shared office IPs are not locked out); the limiter fails open when Redis is down; no tenant-wide request cap (FR-ADM-03's tenant scope is the LLM token budget). Deployments must set `FORWARDED_ALLOW_IPS` | P1-07 | Repo owner |
| 2026-12-26 | P1-08 audits bootstrap, API key create/revoke, login, logout and refresh-token reuse; builds the backend `GET /audit` (no tracker task had it; P3-09 is the UI); adds triggers so even the owner role cannot update, delete or truncate audit rows. A failed audit write refuses a login; logout and reuse events are best effort. Partition maintenance (no task yet) must create monthly partitions with `audit_log_add_partition()`, which adds the TRUNCATE trigger. Removing rows from the end of a chain is only detected against a head kept outside the DB (`audit-verify --expect-head`) until the WORM export exists (no task yet) | P1-08 | Repo owner |
| 2026-12-26 | P1-09 ticket rules: takeover from any open status; when a person owns the ticket (`mode = human`) a customer reply goes back to `human_handling`, not the AI; a message after `closed` opens a new ticket linked to the old one (`tickets.follows_ticket_id`; later messages to the closed ticket follow the link); staff and API key changes to tickets are audited, AI and customer-driven ones are not. LLD §3.3 diagram updated | P1-09 | Repo owner |
| 2026-12-26 | P1-10 ticket API: Idempotency-Key built now (both POSTs); PATCH changes status and assignee only (mode via takeover; AI hand-back and autopilot later); API-key messages are customer messages through ChannelService, and keys see public messages only; `POST /tickets` returns `status: new` and `run_queued`, `agent_run_id` comes with P1-24. Open: attachments accepted only as an empty list until an upload + malware-scan task exists (no task yet) | P1-10 | Repo owner |
| 2026-12-26 | P1-11 widget: tenants identified by a public site key (`widget_sites`) checked against exact allowed origins, created by CLI (admin API/UI with P1-37); host-app `customer_jwt` deferred (sessions are anonymous; no task yet); `POST /widget/sessions/{sid}/handoff` deferred to P1-29; added `GET /widget/sessions/{sid}/messages` for reconnects and live push of staff public replies | P1-11 | Repo owner |
| 2026-12-26 | P1-12 email: one provider-neutral signed JSON payload (HMAC-SHA256 over `{timestamp}.{body}`, per-provider adapters translate); recipient routing through an `email_mailboxes` table (CLI-managed) with one platform webhook secret; outbound replies queued as `send_email` on the outbox with SMTP and log backends (delivered once the P1-13 workers run); a thread reply joins a ticket only from the ticket customer's address, otherwise it opens a new ticket; attachments are metadata only (no task yet); known gap: the payload has no SPF/DKIM/DMARC result, so provider adapters must drop unauthenticated mail (an `auth_results` field can come with the first adapter) | P1-12 | Repo owner |
| 2026-12-26 | P1-13 workers: Celery 5 on the Redis broker (one asyncio loop per worker process); the outbox relay is its own process (`python -m app.workers.relay`, `outbox_relay` login, LISTEN/NOTIFY from migration 0010 plus a 1 s poll, `SKIP LOCKED`); `send_email` delivers for real, `run_agent`/`resume_agent` take the ticket lock and gate on mode/status until the graph exists (P1-24); dead letters go to the Redis list `queue:dlq` with `dlq list/requeue` CLI, and a dead agent job queues `ticket_fallback`, which sets `mode = human` and moves an AI-owned ticket to `escalated` with a dashboard event (review finding: `mode` alone left it in no queue; handover package with P1-29); beat schedules come with their tasks; published outbox rows are kept until the retention sweep | P1-13 | Repo owner |
