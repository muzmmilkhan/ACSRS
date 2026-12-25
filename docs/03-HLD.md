# High-Level Design (HLD)

## Autonomous Customer Support & Resolution Platform (ACSRP)

| Field | Value |
|---|---|
| Document ID | ACSRP-HLD-001 |
| Version | 1.2 |
| Status | Draft for Review |
| Date | 2026-12-25 |
| Owner | Solution Architecture |
| Inputs | ACSRP-BRD-001, ACSRP-PRD-001 |

---

## 1. Purpose & Scope

This document describes the high-level architecture of ACSRP. It covers system context, major components, the multi-agent design, data architecture, retrieval and memory, integration (MCP), security, observability, deployment and how the design maps to **AWS, Azure and GCP**. Detailed schemas, APIs and algorithms are in the LLD (ACSRP-LLD-001).

---

## 2. Architecture Principles

| # | Principle | Implication |
|---|---|---|
| AP-1 | **Agents propose, policy disposes** | LLMs never call side-effecting systems directly. Every action passes through a deterministic policy engine. |
| AP-2 | **Grounded by default** | Every customer-facing claim must trace back to retrieved evidence or tool output. |
| AP-3 | **Human-in-the-loop as a first-class state** | Graph interrupts and durable checkpoints make pausing and resuming safe. |
| AP-4 | **Structured everything** | Agent outputs are validated by Pydantic/JSON Schema; no free-text parsing. |
| AP-5 | **Cloud-agnostic core, cloud-specific edges** | Kubernetes + containers + open protocols. Managed services sit behind adapters and are provisioned by Terraform. |
| AP-6 | **Async and event-driven** | Long-running AI work runs in background workers; the UI is updated through WebSocket events. |
| AP-7 | **Observable and evaluable** | Every LLM call, tool call and decision is traced, costed and replayable for evals. |
| AP-8 | **Least privilege** | Per-agent tool allow-lists; per-role API permissions; scoped service credentials. |
| AP-9 | **Model-agnostic** | An LLM gateway abstraction lets models be swapped or tiered by task. |

---

## 3. System Context (C4 Level 1)

```mermaid
flowchart LR
    Customer([Customer]) -->|Chat / Email / App| ACSRP
    Agent([Support Agent / Supervisor]) -->|Dashboard| ACSRP
    Admin([Admin / Knowledge Mgr]) -->|Dashboard| ACSRP

    subgraph ACSRP[ACSRP Platform]
    end

    ACSRP -->|LLM API| LLM[(LLM Provider)]
    ACSRP -->|OIDC| IdP[(Identity Provider)]
    ACSRP -->|MCP / REST| CRM[(CRM)]
    ACSRP -->|MCP / REST| BILL[(Billing)]
    ACSRP -->|MCP / REST| OMS[(Order Mgmt)]
    ACSRP -->|MCP / REST| JIRA[(Bug Tracker)]
    ACSRP -->|SMTP/API| EMAIL[(Email Provider)]
    ACSRP -->|Webhook| NOTIF[(Slack / Teams / PagerDuty)]
    DOCS[(Docs / Wiki / KB)] -->|Ingestion| ACSRP
```

---

## 4. Logical Architecture (C4 Level 2 – Containers)

```mermaid
flowchart TB
    subgraph Edge
        CDN[CDN / WAF]
        LB[API Gateway / Load Balancer]
    end

    subgraph Frontend
        WEB[Next.js Support Dashboard]
        WIDGET[Customer Chat Widget]
    end

    subgraph Backend[FastAPI Services]
        API[Core API Service<br/>REST + WebSocket]
        AUTH[Auth & RBAC Module]
        INGEST[Channel Ingestion Service<br/>Email/Chat/Webhook]
        ORCH[Agent Orchestrator<br/>LangGraph Runtime]
        POLICY[Policy & Action Engine]
        KNOW[Knowledge Service<br/>Ingestion + Retrieval]
    end

    subgraph Workers[Background Workers]
        WQ[Agent Run Workers]
        WI[Ingestion/Embedding Workers]
        WL[Learning & Summary Workers]
        WE[Eval Workers]
    end

    subgraph MCP[MCP Tool Servers]
        MCRM[CRM MCP]
        MBILL[Billing MCP]
        MOMS[Orders MCP]
        MIDN[Identity MCP]
        MDIAG[Diagnostics MCP]
        MTKT[Ticket/Jira MCP]
    end

    subgraph Data
        PG[(PostgreSQL)]
        REDIS[(Redis<br/>cache, memory, queues, rate limit)]
        VDB[(Vector DB)]
        OBJ[(Object Storage)]
    end

    subgraph AI
        GW[LLM Gateway]
        EMB[Embedding Model]
        RR[Reranker]
        GR[Guardrails Service]
    end

    subgraph Obs[Observability]
        OTEL[OpenTelemetry Collector]
        LOGS[Logs / Metrics / Traces]
        LLMOBS[LLM Tracing - Langfuse/LangSmith]
    end

    CDN --> WEB & WIDGET
    WEB & WIDGET --> LB --> API
    INGEST --> API
    API --> AUTH
    API --> REDIS
    API -->|enqueue| REDIS
    REDIS --> WQ --> ORCH
    ORCH --> GW & GR & KNOW & POLICY
    ORCH --> MCP
    POLICY --> MCP
    KNOW --> VDB & EMB & RR
    WI --> KNOW
    WL --> PG & VDB
    API & ORCH & POLICY --> PG
    INGEST --> OBJ
    Backend & Workers --> OTEL --> LOGS
    ORCH --> LLMOBS
```

### 4.1 Component Responsibilities

| Component | Responsibility | Tech |
|---|---|---|
| **Support Dashboard** | Agent/supervisor/admin UI, real-time updates | Next.js (App Router), React, TypeScript, TanStack Query, Tailwind, shadcn/ui |
| **Chat Widget** | Embeddable customer chat with streaming | React, WebSocket/SSE |
| **API Gateway / LB** | TLS termination, WAF, routing, coarse rate limits | Cloud LB + NGINX Ingress |
| **Core API Service** | REST/WS APIs, ticket CRUD, approvals, admin, auth enforcement | FastAPI, Pydantic v2, SQLAlchemy 2 (async) |
| **Channel Ingestion** | Email webhooks, chat sessions, external ticket APIs → normalised tickets | FastAPI routers + workers |
| **Agent Orchestrator** | Runs the multi-agent LangGraph, checkpoints, interrupts | LangGraph, LangChain core |
| **Policy & Action Engine** | Evaluates action risk, approvals, runs actions idempotently | Python rules engine (YAML/DB policies) |
| **Knowledge Service** | Document ingestion, chunking, embedding, hybrid search, rerank | Python, vector DB client |
| **MCP Tool Servers** | Standardised tool access to CRM, billing, orders, identity (password reset, sessions, account lock/deletion), diagnostics, tickets | MCP Python SDK (streamable HTTP transport) |
| **LLM Gateway** | Model routing, retries, fallbacks, token accounting, caching, PII masking | Internal library (provider SDKs) |
| **Guardrails Service** | Input/output validation, injection detection, PII, toxicity, grounding | Rule + classifier + LLM-judge |
| **Background Workers** | Agent runs, ingestion, summaries, learning, evals | Celery/ARQ on Redis (or cloud queue adapter) |
| **PostgreSQL** | System of record: tickets, users, memory, audit, approvals, LangGraph checkpoints | PostgreSQL 16 |
| **Redis** | Cache, short-term memory, rate limits, queues, pub/sub for WS | Redis 7 |
| **Vector DB** | Dense + sparse vectors for docs, resolved tickets, memory | Qdrant (default); pgvector alternative |
| **Object Storage** | Attachments, raw documents, eval artefacts | S3 / Blob / GCS |
| **Observability** | Traces, metrics, logs, LLM traces, cost | OpenTelemetry, Prometheus, Grafana, Loki/ELK, Langfuse |

---

## 5. Multi-Agent Architecture

### 5.1 Pattern

ACSRP uses a **Supervisor (hierarchical) pattern** built on **LangGraph**. The Support Supervisor Agent is the router and planner. Specialist agents are sub-graphs/nodes with narrow tool scopes. Shared state flows through a typed `SupportState` object that is checkpointed to PostgreSQL after each step.

```mermaid
flowchart TD
    START((Start)) --> GIN[Input Guardrails]
    GIN -->|blocked| ESC
    GIN --> SUP{Support Supervisor<br/>classify + plan + route}

    SUP -->|need customer context| CUST[Customer Agent]
    SUP -->|need knowledge| KNOW[Knowledge / RAG Agent]
    SUP -->|technical issue| TRB[Troubleshooting Agent]
    SUP -->|ready to resolve| RES[Resolution Agent]
    SUP -->|risk / low confidence| ESC[Escalation Agent]
    SUP -->|need info from customer| ASK[Ask Clarifying Question]

    CUST --> SUP
    KNOW --> SUP
    TRB --> SUP

    RES --> POL{Policy Engine}
    POL -->|auto| EXEC[Execute Action via MCP]
    POL -->|needs approval| HITL[[Human Approval<br/>interrupt]]
    POL -->|deny| SUP
    HITL -->|approved| EXEC
    HITL -->|rejected| SUP
    EXEC --> GOUT[Output Guardrails]
    RES -->|no action, reply only| GOUT

    ESC --> HANDOFF[Handover to Human Queue]
    ASK --> GOUT
    GOUT --> RESP[Send Response]
    RESP --> MEM[Memory Writer + Summary]
    HANDOFF --> MEM
    MEM --> END((End / Wait for next message))
```

### 5.2 Agent Responsibilities

| Agent | Core Reasoning | Tools (allow-list) | Output Contract |
|---|---|---|---|
| **Support Supervisor** | Intent/severity classification, plan, next-step routing, completion check | `internal.get_ticket`, `internal.get_policy`, `internal.update_ticket` | `Classification`, `RouteDecision` |
| **Customer Agent** | Identity resolution, context gathering, memory recall | `crm.get_customer`, `crm.list_interactions`, `billing.list_invoices`, `billing.get_subscription`, `orders.list_orders`, `identity.get_account_security`, `memory.recall` | `CustomerContext` |
| **Knowledge/RAG Agent** | Query rewriting, decomposition, source selection, self-grading, retrieving again | `kb.hybrid_search`, `kb.get_chunk`, `kb.similar_tickets` | `KnowledgeResult{answer, citations, confidence}` |
| **Troubleshooting Agent** | Hypothesis → test → evidence; runbook execution | `diagnostics.service_status`, `diagnostics.account_health`, `diagnostics.recent_errors`, `tickets.search_bugs` | `Diagnosis` |
| **Resolution Agent** | Plan, action selection, response drafting | `catalog.propose_action` (proposes only), `templates.get` | `ResolutionPlan`, `CustomerReply` |
| **Escalation Agent** | Risk scoring, queue selection, handover package | `routing.assign_queue`, `notify.send`, `templates.get` | `EscalationDecision`, `HandoverPackage` |

Tool names match LLD §11. MCP namespaces (`crm`, `billing`, `orders`, `identity`, `diagnostics`, `tickets`) are separate servers; `internal`, `memory`, `kb`, `catalog`, `templates`, `routing` and `notify` are in-process tools in the same registry (LLD §11.2).

### 5.3 Control Rules

- **Loop guards:** max 25 graph steps, 15 tool calls, 3 retrieval iterations, 2 clarifying rounds.
- **Confidence gates:** each specialist returns a confidence value. If the overall confidence is below the threshold, the case goes to the Escalation Agent.
- **Deterministic overrides:** rule-based escalation (RULE-04) runs *before* any LLM reasoning.
- **Model tiering:** a lightweight model handles classification, guardrails and summaries; a mid-tier model handles Supervisor routing, knowledge answers and escalation; the frontier reasoning model handles troubleshooting and resolution planning (§5.4, LLD §10.2).

### 5.4 LLM Strategy

| Use | Default Model Class | Notes |
|---|---|---|
| Troubleshooting, resolution planning | Frontier reasoning model (e.g., `claude-opus-5-6`) | Adaptive thinking; structured outputs; tool use |
| Supervisor routing, knowledge answers, escalation decisions | Mid-tier model (e.g., `claude-sonnet-5-6`) | Runs on every step; latency-sensitive; structured `RouteDecision` |
| Classification, summarisation, memory extraction, guardrail judging | Fast, low-cost model (e.g., `claude-haiku-5-5`) | High volume; low latency |
| Embeddings | Self-hosted BGE-M3 for dense + sparse (decision Q6); API provider as fallback | Same model at index and query time |
| Reranking | Self-hosted cross-encoder, BGE-reranker-v2 (decision Q6); API (e.g., Cohere Rerank) as fallback | Top-50 → Top-8 |

All model access goes through the **LLM Gateway**. It handles provider SDK clients, retries with backoff, fallbacks, prompt caching, token/cost metering and PII masking. The model IDs are configuration values, not code constants.

---

## 6. Retrieval Architecture (Advanced, Agentic, Hybrid RAG)

### 6.1 Ingestion Pipeline

```mermaid
flowchart LR
    SRC[Docs / Wiki / PDFs / URLs / Resolved Tickets] --> LOAD[Loaders]
    LOAD --> CLEAN[Clean + Normalise<br/>HTML→MD, dedupe]
    CLEAN --> PII[PII Scrub<br/>tickets only]
    PII --> CHUNK[Structure-aware Chunking<br/>headings, 512 tokens, 15% overlap]
    CHUNK --> ENRICH[Enrichment<br/>title, summary, keywords,<br/>hypothetical questions]
    ENRICH --> EMB[Dense + Sparse Embeddings]
    EMB --> VDB[(Vector DB)]
    CHUNK --> PGM[(Postgres metadata)]
```

### 6.2 Query Pipeline

```mermaid
flowchart LR
    Q[User Query + Context] --> RW[Query Rewrite / HyDE /<br/>Decomposition]
    RW --> RT{Source Router}
    RT --> D[Docs Collection]
    RT --> T[Resolved Tickets Collection]
    D & T --> DENSE[Dense ANN Search]
    D & T --> SPARSE[Sparse / BM25 Search]
    DENSE & SPARSE --> RRF[Reciprocal Rank Fusion]
    RRF --> FILT[Metadata + Visibility Filters]
    FILT --> RERANK[Cross-Encoder Rerank]
    RERANK --> GRADE{Relevance Grader<br/>sufficient?}
    GRADE -->|no, iter < 3| RW
    GRADE -->|yes| CTX[Context Assembly<br/>+ Citations]
    CTX --> GEN[Grounded Generation]
    GEN --> HALL{Groundedness Check}
    HALL -->|fail| RW
    HALL -->|pass| OUT[Answer + Citations]
```

**Key techniques:** hybrid dense + sparse retrieval, RRF fusion, cross-encoder reranking, query rewriting and decomposition, corrective/self-reflective RAG (grade, then retrieve again), metadata filtering, parent-child chunk expansion and groundedness verification.

### 6.3 Collections

| Collection | Content | Vectors | Key Metadata |
|---|---|---|---|
| `kb_docs` | Product docs, FAQs, runbooks, policies | dense + sparse | product, version, visibility, lang, url, updated_at |
| `resolved_tickets` | Anonymised problem → resolution pairs | dense + sparse | category, product, resolution_type, csat, resolved_at |
| `customer_memory` | Episodic summaries per customer | dense | tenant_id, customer_id, type, created_at |

---

## 7. Memory Architecture

| Memory Type | Purpose | Store | Lifetime |
|---|---|---|---|
| **Working memory** | LangGraph state for the active run | PostgreSQL checkpointer (+ Redis cache) | Duration of run / HITL pause |
| **Short-term (conversation)** | Recent turns, rolling summary | Redis (`conv:{ticket_id}`) | TTL 24 h after last activity |
| **Long-term semantic (facts)** | Customer preferences, attributes, recurring issues | PostgreSQL `customer_memory_facts` | Until changed/erased |
| **Long-term episodic** | Past ticket summaries per customer | PostgreSQL + `customer_memory` vectors | Retention policy (24 months) |
| **Organisational (procedural)** | Learned resolutions, KB articles | `resolved_tickets` + `kb_docs` | Curated |

```mermaid
flowchart LR
    MSG[New message] --> RECALL[Memory Recall<br/>facts + episodic top-k]
    RECALL --> STATE[SupportState]
    STATE --> AGENTS[Agents]
    AGENTS --> WRITER[Memory Writer<br/>post-run]
    WRITER -->|extract facts| FACTS[(Facts - PG)]
    WRITER -->|summary| EPI[(Episodic - PG + Vector)]
    WRITER -->|conversation| STM[(Redis)]
```

---

## 8. Tooling & MCP Integration

- Each system of record is exposed as an **MCP server** (streamable HTTP transport) that lists typed tools with JSON Schemas.
- The orchestrator holds an **MCP client registry**. Each agent sees only the tools on its allow-list.
- **Read tools** (get/search) can be called directly by agents.
- **Write tools** (refund, reset, cancel) are **never** bound to an LLM directly. The Resolution Agent emits `ProposedAction` objects. The **Policy & Action Engine** validates them, gets approvals and then calls the MCP write tool with a service identity and an idempotency key.
- MCP servers authenticate callers with mTLS or short-lived service JWTs and write their own audit logs.

```mermaid
flowchart LR
    RA[Resolution Agent] -->|ProposedAction JSON| PE[Policy Engine]
    PE -->|decision| AP{Approval?}
    AP -->|auto / approved| EX[Action Executor]
    EX -->|MCP call + idempotency key| MB[Billing MCP Server]
    MB --> STRIPE[(Billing System)]
    EX --> AUD[(Audit Log)]
```

---

## 9. Human-in-the-Loop Design

1. The policy engine returns `require_agent` or `require_supervisor`.
2. The orchestrator writes an `approval_request` row and calls LangGraph `interrupt()`. The state is checkpointed and the worker is released.
3. The dashboard receives a WebSocket event and the request appears in the Approvals Inbox.
4. The approver approves, edits (changes parameters within limits) or rejects with a reason.
5. The API publishes a resume command. A worker resumes the graph from the checkpoint with `Command(resume=decision)`.
6. Approvals that are not answered within the SLA are escalated to a supervisor; after the timeout the ticket goes to a human.

Human agents can also **take over** a conversation at any time. This pauses autopilot for that ticket.

---

## 10. Guardrails Architecture

```mermaid
flowchart LR
    IN[Inbound Text] --> G1[Size / Format Checks]
    G1 --> G2[PII Detection & Masking]
    G2 --> G3[Prompt Injection Classifier]
    G3 --> G4[Toxicity / Risk Keywords]
    G4 --> AG[Agents]
    AG --> O1[Schema Validation]
    O1 --> O2[Groundedness / Citation Check]
    O2 --> O3[Policy & Commitment Check]
    O3 --> O4[PII Leakage Check]
    O4 --> O5[Tone / Brand Check]
    O5 --> OUT[Outbound]
```

- **Instruction hierarchy:** system prompt > operator policy > tool/document content (treated as untrusted data and wrapped in delimiters).
- **Fail-safe:** when a guardrail fails on output, the system regenerates once, then falls back to a safe template plus escalation.

---

## 11. Key End-to-End Flow

```mermaid
sequenceDiagram
    participant W as Widget/Email
    participant API as FastAPI
    participant R as Redis Queue
    participant WK as Agent Worker
    participant LG as LangGraph
    participant KB as Knowledge Svc
    participant MCP as MCP Servers
    participant PE as Policy Engine
    participant PG as PostgreSQL
    participant UI as Dashboard

    W->>API: POST message
    API->>PG: persist ticket/message
    API->>R: enqueue agent_run(ticket_id)
    API-->>W: 202 + stream channel
    R->>WK: job
    WK->>LG: invoke(thread_id=ticket_id)
    LG->>LG: guardrails + classify
    LG->>MCP: customer context (read)
    LG->>KB: hybrid search + rerank
    LG->>LG: troubleshoot / plan
    LG->>PE: proposed actions
    alt needs approval
        PE->>PG: approval_request
        PE-->>UI: WS approval.pending
        UI->>API: approve
        API->>R: resume(ticket_id)
        R->>WK: resume job
    end
    PE->>MCP: execute action
    LG->>LG: output guardrails
    LG-->>W: stream reply (via Redis pub/sub → WS)
    LG->>PG: summary, memory, audit
    LG-->>UI: WS ticket.updated
```

---

## 12. Security Architecture

| Domain | Control |
|---|---|
| Identity | Staff: OIDC SSO (Okta/Entra ID/Google/Cognito) + MFA. Customers: widget session tokens and email-link/OTP verification for sensitive actions. Services: OAuth2 client credentials / API keys (hashed). |
| Authorization | RBAC with permission scopes; ABAC for tenant and queue; enforced at the API dependency layer and in Postgres row-level security. |
| API Security | WAF, CORS allow-list, input validation (Pydantic), request size limits, CSRF protection for cookie flows, security headers, OWASP API Top 10. |
| Rate Limiting | Edge (LB/WAF) + application (Redis sliding window) per IP, user, API key and tenant; separate LLM token budgets. |
| Data Protection | TLS 1.2+ everywhere, mTLS inside the cluster (service mesh optional), AES-256 at rest with KMS-managed keys, PII field-level encryption. |
| Secrets | Cloud secret manager via External Secrets Operator; no secrets in images or env files. |
| LLM-specific | OWASP LLM Top 10: injection defences, output handling, tool permissioning, excessive agency controls, data leakage prevention. |
| Audit | Append-only audit table with hash chaining; exported to WORM storage. |
| Supply chain | Image signing (cosign), SBOM, dependency scanning, container scanning in CI. |

---

## 13. Observability & Evaluation

| Signal | Tooling | Examples |
|---|---|---|
| Traces | OpenTelemetry → Tempo/Jaeger or cloud-native tracing | API → worker → graph node → tool call → LLM call |
| LLM traces | Langfuse (self-hosted) or LangSmith | Prompts, completions, tokens, cost, latency, scores |
| Metrics | Prometheus + Grafana | RPS, latency, error rate, queue depth, autonomous rate, escalation rate, tokens/min |
| Logs | Structured JSON → Loki/ELK or cloud logging | Correlated by `trace_id`, `ticket_id`; PII-redacted |
| Alerts | Alertmanager → PagerDuty/Slack | SLO burn, LLM errors, queue backlog, guardrail spikes, cost anomalies |
| Evals | Offline eval harness (RAGAS-style + LLM-as-judge + deterministic checks); online sampled scoring | Faithfulness, relevance, context precision/recall, classification F1, escalation recall, action correctness |

**Evaluation gate in CI/CD:** a prompt/model/retrieval change triggers an eval run on the gold dataset. A regression larger than the threshold blocks the deployment.

---

## 14. Deployment Architecture

### 14.1 Runtime Topology (per cloud)

```mermaid
flowchart TB
    subgraph Internet
        U[Users]
    end
    subgraph Cloud[Cloud Region]
        WAF[WAF + CDN] --> ALB[L7 Load Balancer]
        subgraph VPC[Private Network]
            subgraph K8S[Managed Kubernetes Cluster]
                ING[Ingress Controller]
                FE[web: Next.js pods]
                BE[api: FastAPI pods]
                WK[worker pods - agent/ingest/learn]
                MCPS[mcp-* pods]
                OBS[otel-collector, langfuse]
            end
            PG[(Managed PostgreSQL<br/>Multi-AZ)]
            RD[(Managed Redis)]
            VD[(Vector DB - Qdrant StatefulSet<br/>or managed)]
            OS[(Object Storage)]
            SM[(Secrets Manager / KMS)]
        end
    end
    U --> WAF
    ALB --> ING --> FE & BE
    BE --> PG & RD & VD & OS
    WK --> PG & RD & VD & OS
    BE & WK --> SM
```

### 14.2 Environments

| Env | Purpose | Notes |
|---|---|---|
| Local | Developer | Docker Compose (all services + Qdrant + Postgres + Redis) |
| Dev | Integration | Shared cluster, synthetic data |
| Staging | Pre-prod, evals, load tests | Production-like, anonymised data |
| Prod | Live | Multi-AZ, autoscaling, backups, DR region in the same jurisdiction (§14.4) |

### 14.3 CI/CD

GitHub Actions (or the cloud-native equivalent) runs: lint → type check → unit tests → build images → scan → sign → push to registry → eval gate → Helm deploy to dev → integration tests → manual approval → staging → prod (canary or blue/green). Infrastructure is managed with **Terraform**, using separate modules per cloud and a shared module interface.

### 14.4 Data Residency (decision Q5)

Each tenant has a home region (`tenants.region`: `us` or `eu`). A region is a **cell**: a full copy of the runtime in §14.1 (Kubernetes, Postgres, Redis, Qdrant, object storage, embeddings and reranker, MCP servers, observability). Cells share code and Terraform modules, not data.

| Concern | Rule |
|---|---|
| Placement | A tenant is created in one cell and its data never leaves it: tickets, messages, attachments, vectors, memory, traces, logs, backups. |
| Routing | A small global tenant directory maps tenant (from the API key, SSO issuer or widget site key) to its cell; requests are redirected to the cell's endpoint. The directory holds no customer data. |
| LLM inference | The LLM gateway uses the provider endpoint configured for the cell's region (LLD §10.2 `regions`), for example a US region for `us` and an EU region for `eu`. A cell never calls a model endpoint in another jurisdiction, including for fallbacks. If a model is not offered in the region, the task uses the next model in that region's list. |
| DR | The standby region is in the same jurisdiction (§17). |
| Phasing | MVP and Beta run one `us` cell with synthetic or non-EU data only. The `eu` cell must be live, with a DPA for its LLM provider (RULE-07), before any EU/UK tenant is onboarded. |

---

## 15. Multi-Cloud Service Mapping

> **Primary cloud: AWS** (decision Q4, ACSRP-DEC-001). Azure and GCP are reference deployments built in Phase 3.

| Capability | AWS | Azure | GCP |
|---|---|---|---|
| Kubernetes | EKS | AKS | GKE |
| Serverless containers (alt.) | ECS Fargate / App Runner | Azure Container Apps | Cloud Run |
| Container registry | ECR | ACR | Artifact Registry |
| PostgreSQL | RDS / Aurora PostgreSQL | Azure Database for PostgreSQL – Flexible Server | Cloud SQL / AlloyDB |
| Redis | ElastiCache for Redis / MemoryDB | Azure Cache for Redis | Memorystore for Redis |
| Vector DB (managed option) | OpenSearch Serverless (vector) / Aurora pgvector | Azure AI Search / Cosmos DB vector | Vertex AI Vector Search / AlloyDB pgvector |
| Vector DB (portable default) | Qdrant on EKS | Qdrant on AKS | Qdrant on GKE |
| Object storage | S3 | Blob Storage | Cloud Storage |
| Queue (adapter option) | SQS | Service Bus | Pub/Sub |
| LLM access | Claude on Amazon Bedrock (MVP/Beta, P0-11) / direct API | Claude on Microsoft Foundry / direct API | Claude on Vertex AI / direct API |
| Secrets | Secrets Manager | Key Vault | Secret Manager |
| Keys / encryption | KMS | Key Vault (HSM) | Cloud KMS |
| Identity (staff SSO) | Cognito / IAM Identity Center | Entra ID | Cloud Identity / Identity Platform |
| WAF / CDN | AWS WAF + CloudFront | Front Door + WAF | Cloud Armor + Cloud CDN |
| Load balancer | ALB | Application Gateway | Cloud Load Balancing |
| API gateway | API Gateway | API Management | API Gateway / Apigee |
| Email | SES | Azure Communication Services Email | SendGrid (Marketplace) |
| Logging | CloudWatch Logs | Azure Monitor Logs | Cloud Logging |
| Metrics / tracing | CloudWatch + X-Ray / AMP + AMG | Azure Monitor + App Insights | Cloud Monitoring + Cloud Trace |
| IaC | Terraform (AWS provider) | Terraform (azurerm) | Terraform (google) |
| CI/CD native | CodePipeline / CodeBuild | Azure DevOps Pipelines | Cloud Build / Cloud Deploy |
| Network | VPC, private subnets, NAT GW | VNet, subnets, NAT GW | VPC, subnets, Cloud NAT |
| Private service access | PrivateLink | Private Endpoint | Private Service Connect |

**Portability approach:** application code depends only on the PostgreSQL wire protocol, the Redis protocol, the S3-compatible/object storage adapter, the Qdrant API, OTLP and OIDC. Cloud differences are confined to Terraform modules, Helm values and a few adapter classes (storage, queue, secrets, email).

---

## 16. Scalability & Performance

| Concern | Strategy |
|---|---|
| API | Stateless FastAPI pods; HPA on CPU/RPS |
| Agent workers | KEDA autoscaling on Redis queue depth; concurrency limits per pod |
| LLM throughput | Gateway-level concurrency and token rate limits; prompt caching; model tiering |
| Retrieval | Vector DB replicas; payload indexes; cached embeddings for frequent queries (Redis) |
| Database | Read replicas for analytics; connection pooling (PgBouncer); partitioned `messages` and `audit_log` tables |
| WebSockets | Redis pub/sub fan-out; sticky sessions not required |

---

## 17. Availability & Disaster Recovery

| Item | Design |
|---|---|
| HA | Multi-AZ Kubernetes node pools, Multi-AZ Postgres, Redis with replica, Qdrant 3-node cluster |
| Backups | Postgres PITR (7–35 days); daily vector DB snapshots to object storage; object storage versioning |
| DR | Warm standby in a secondary region **in the same jurisdiction** as the cell (for example US-East → US-West, EU-Central → EU-West; §14.4); backups and replicas never cross it; RPO 15 min, RTO 1 h; runbooks tested every quarter |
| Degradation | LLM outage → fallback model → "human queue" mode; vector DB outage → keyword-only search; MCP outage → read-only answers + escalation |

---

## 18. Technology Stack Summary

| Layer | Choice |
|---|---|
| Frontend | Next.js 15, React, TypeScript, Tailwind CSS, shadcn/ui, TanStack Query, Zustand, NextAuth/Auth.js (OIDC) |
| Backend | Python 3.13, FastAPI, Pydantic v2, SQLAlchemy 2 (async), Alembic, Uvicorn/Gunicorn |
| Agents | LangGraph, LangChain core, MCP Python SDK |
| Workers | Celery or ARQ (Redis broker), Celery Beat / APScheduler |
| Data | PostgreSQL 16, Redis 7, Qdrant 1.x, S3-compatible storage |
| AI | Claude models via the LLM Gateway; BGE-M3 embeddings; BGE reranker |
| Guardrails | Presidio (PII), injection classifier, custom validators, LLM-judge |
| Observability | OpenTelemetry, Prometheus, Grafana, Loki, Tempo, Langfuse |
| Packaging | Docker, Helm, Terraform |
| Testing | pytest, Playwright, Locust/k6, eval harness |

---

## 19. Architecture Decisions (Summary)

| ADR | Decision | Rationale |
|---|---|---|
| ADR-01 | LangGraph supervisor pattern | Explicit control flow, checkpointing, interrupts for HITL |
| ADR-02 | Policy engine separated from LLM | Deterministic safety for side-effecting actions |
| ADR-03 | Qdrant as default vector DB | Native hybrid (dense + sparse), filtering, portable across clouds |
| ADR-04 | PostgreSQL LangGraph checkpointer | Durable, transactional, already in the stack |
| ADR-05 | MCP for integrations | Standard tool contract; reusable across agents and clients |
| ADR-06 | Kubernetes as common runtime | Same deployment model on all three clouds |
| ADR-07 | Redis as queue + cache + pub/sub | Fewer moving parts; cloud queue adapters are optional |
| ADR-08 | LLM Gateway abstraction | Model swap/tiering, cost control, provider portability |
