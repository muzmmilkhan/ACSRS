# Product Requirements Document (PRD)

## Autonomous Customer Support & Resolution Platform (ACSRP)

| Field | Value |
|---|---|
| Document ID | ACSRP-PRD-001 |
| Version | 1.2 |
| Status | Draft for Review |
| Date | 2026-12-25 |
| Owner | Product Manager, AI Support |
| Source BRD | ACSRP-BRD-001 |

---

## 1. Product Overview

### 1.1 Vision

> *"Every customer issue understood, investigated and resolved in seconds, with humans in control of what matters."*

### 1.2 Product Summary

ACSRP is a multi-agent AI platform that sits between customer channels and the business's systems of record. A **Support Supervisor Agent** coordinates specialist agents (Customer, Knowledge/RAG, Troubleshooting, Resolution, Escalation). Together they resolve tickets from start to finish. Human agents work in a **Next.js Support Dashboard** where they review AI work, approve risky actions, take over conversations and give feedback.

### 1.3 Product Goals (from BRD)

| Goal | Product Lever |
|---|---|
| Lower cost per ticket | Autonomous resolution of Tier-1 issues |
| Faster response | Real-time AI first response on chat/email |
| Higher CSAT | Personalised, memory-aware, accurate answers |
| Safety & compliance | Guardrails, HITL approvals, audit trail |
| Portability | Containerised, cloud-agnostic architecture |

---

## 2. Personas

### P1 – Customer (Casey)
- **Context:** Uses the product and contacts support through chat or email.
- **Needs:** A fast, accurate fix; not having to repeat themselves; a human when needed.
- **Pain:** Long waits; generic bot answers; being bounced between agents.

### P2 – L1 Support Agent (Aisha)
- **Context:** Handles 60–80 tickets a day.
- **Needs:** Pre-triaged tickets, suggested replies, one-click actions, a full customer context view.
- **Pain:** Repetitive tickets; switching between CRM, billing and docs.

### P3 – L2/L3 Specialist (Marco)
- **Context:** Handles escalated technical or complex cases.
- **Needs:** A complete investigation summary, troubleshooting steps already tried, logs and evidence.
- **Pain:** Poor handover notes; re-investigating from scratch.

### P4 – Support Supervisor (Priya)
- **Context:** Manages a team and SLAs.
- **Needs:** Live queue health, AI performance, approvals for high-value actions, QA sampling.
- **Pain:** No visibility into AI behaviour; SLA breaches found too late.

### P5 – Knowledge Manager (Lee)
- **Context:** Owns docs and the KB.
- **Needs:** Ingestion control, KB gap reports, review of AI-suggested articles.
- **Pain:** Outdated docs; not knowing what is missing.

### P6 – Platform Admin (Sam)
- **Context:** Configures the system.
- **Needs:** User and role management, policy/threshold configuration, integrations, API keys, audit logs.

### P7 – Auditor / Compliance (Jordan)
- **Needs:** Read-only access to AI decision trails, actions and approvals; data exports.

---

## 3. User Journeys

### 3.1 Journey A – Autonomous Resolution (Password reset / Billing question)

```mermaid
sequenceDiagram
    actor C as Customer
    participant CH as Chat Widget
    participant SUP as Supervisor Agent
    participant CA as Customer Agent
    participant KA as Knowledge Agent
    participant RA as Resolution Agent
    C->>CH: "I was charged twice this month"
    CH->>SUP: New message (ticket created)
    SUP->>SUP: Classify: Billing / P3 / Negative sentiment
    SUP->>CA: Fetch customer profile + invoices
    CA-->>SUP: 2 charges found, same amount, 2 min apart
    SUP->>KA: Retrieve duplicate charge policy + similar tickets
    KA-->>SUP: Policy: auto-refund duplicates ≤ $50
    SUP->>RA: Build plan: refund duplicate $19.99
    RA->>RA: Policy check → auto-approved
    RA-->>C: "Refund of $19.99 issued, 3–5 days"
    SUP->>SUP: Summarise, close ticket, update memory
```

### 3.2 Journey B – Human-Approved Action (High-value refund)
1. A customer asks for a USD 320 refund for a service outage.
2. The AI verifies the outage, the customer's plan and the SLA credit policy.
3. The Resolution Agent proposes a refund of USD 320. The risk is **Medium** (above the auto-approval limit).
4. An approval request appears in the agent's **Approvals Inbox** with rationale and evidence.
5. The agent approves (or edits/rejects). The action runs, the customer is notified, and the decision is logged.

### 3.3 Journey C – Escalation (Security incident)
1. The customer writes: "I think my account was hacked; there are logins from another country."
2. Guardrails and the Escalation Agent detect a **security** risk, so RULE-04 applies and the case is escalated immediately.
3. The AI sends a safe holding response ("We've escalated to our security team...") and runs only the pre-approved protective action (forced session logout), if enabled.
4. The case goes to the Security queue with a P1 tag, a summary, login evidence and the customer timeline.

### 3.4 Journey D – Technical Troubleshooting
1. "The API returns 503 when I upload files over 10 MB."
2. The Troubleshooting Agent checks the service status, looks up the error code in runbooks, queries recent logs for the tenant (read-only tool) and finds that a configuration limit was exceeded.
3. It proposes a fix (multipart upload). If a known bug matches, it links the bug and escalates to L2 with diagnostics.

### 3.5 Journey E – Learning Loop
1. An L2 agent resolves a novel issue and marks it **"Resolution verified"**.
2. A background job extracts problem → cause → fix and drafts a KB article. It also indexes the ticket in the "resolved cases" vector collection.
3. The Knowledge Manager reviews and publishes the article. Future similar tickets retrieve it.

---

## 4. Functional Requirements

Priority: **P0** = MVP must-have, **P1** = GA, **P2** = later.

### 4.1 Omnichannel Intake (FR-INT)

| ID | Requirement | Priority |
|---|---|---|
| FR-INT-01 | Ingest chat messages through a WebSocket/SSE chat widget. | P0 |
| FR-INT-02 | Ingest emails through an inbound webhook (SES/SendGrid/Graph); keep threading using Message-ID and In-Reply-To. | P0 |
| FR-INT-03 | Expose a REST API `POST /api/v1/tickets` for external ticketing systems and apps. | P0 |
| FR-INT-04 | Normalise every channel into a single `Ticket` + `Message` model. | P0 |
| FR-INT-05 | De-duplicate repeated submissions (same customer, similar content, within 10 minutes). | P1 |
| FR-INT-06 | Support attachments (images, PDFs, logs) up to 20 MB, scanned for malware. | P1 |

### 4.2 Understanding & Classification (FR-UND)

| ID | Requirement | Priority |
|---|---|---|
| FR-UND-01 | Detect intent (e.g., billing_dispute, password_reset, bug_report, how_to, cancellation). | P0 |
| FR-UND-02 | Extract entities (order_id, invoice_id, product, error_code, email, device). | P0 |
| FR-UND-03 | Classify severity P1–P4 and category, returning a confidence score. | P0 |
| FR-UND-04 | Detect sentiment (−1..1) and emotion flags (angry, frustrated, urgent). | P0 |
| FR-UND-05 | Detect language; respond in the customer's language. | P1 |
| FR-UND-06 | Detect risk signals (legal, security, self-harm, regulator, churn intent). | P0 |
| FR-UND-07 | Return all classification output as **structured JSON** that validates against a schema. | P0 |

### 4.3 Knowledge Retrieval – Knowledge/RAG Agent (FR-KNW)

| ID | Requirement | Priority |
|---|---|---|
| FR-KNW-01 | Ingest docs from Markdown, HTML, PDF, Confluence/Notion exports and URLs. | P0 |
| FR-KNW-02 | Chunk documents by structure (headings) with overlap; keep metadata (product, version, URL, updated_at). | P0 |
| FR-KNW-03 | **Hybrid retrieval**: dense vector + sparse/BM25 keyword search, fused with Reciprocal Rank Fusion. | P0 |
| FR-KNW-04 | **Reranking** of the fused top-K results with a cross-encoder reranker. | P0 |
| FR-KNW-05 | **Agentic RAG**: the agent may rewrite queries, break questions into sub-questions, choose sources (docs vs tickets) and retrieve again when evidence is insufficient (max 3 iterations). | P0 |
| FR-KNW-06 | Search historical resolved tickets separately, with similarity and outcome metadata. | P0 |
| FR-KNW-07 | Return citations (doc title, section, URL, chunk ID) with every answer. | P0 |
| FR-KNW-08 | Filter by metadata (product, version, customer plan, language, visibility: public/internal). | P0 |
| FR-KNW-09 | Never show internal-only content to customers (visibility enforcement). | P0 |
| FR-KNW-10 | Re-index incrementally on document change; report stale documents. | P1 |
| FR-KNW-11 | KB gap report: a list of frequent queries with low retrieval scores. | P1 |

### 4.4 Customer Context – Customer Agent (FR-CUS)

| ID | Requirement | Priority |
|---|---|---|
| FR-CUS-01 | Identify the customer from email, authenticated session or account ID; verify identity for sensitive operations (OTP/email link). | P0 |
| FR-CUS-02 | Retrieve the profile, plan/subscription, orders, invoices and payment status through tools/MCP. | P0 |
| FR-CUS-03 | Retrieve interaction history and open tickets. | P0 |
| FR-CUS-04 | Load long-term customer memory (preferences, recurring issues, past resolutions, VIP flag). | P0 |
| FR-CUS-05 | Return a structured `CustomerContext` object. PII is always masked before it reaches the LLM (RULE-07); the needed values are restored only after the model returns, in the reply or action parameters. | P0 |

### 4.5 Troubleshooting Agent (FR-TRB)

| ID | Requirement | Priority |
|---|---|---|
| FR-TRB-01 | Run diagnostic decision trees and runbooks for known issue types. | P0 |
| FR-TRB-02 | Call read-only diagnostic tools: service status, account health, recent errors and logs for the tenant, feature flags, device/config checks. | P1 |
| FR-TRB-03 | Form hypotheses, test them with tools and record evidence (hypothesis → test → result). | P1 |
| FR-TRB-04 | Ask the customer clarifying questions when information is missing (max 2 rounds before escalating). | P0 |
| FR-TRB-05 | Match the issue to known bugs/incidents and link it. | P1 |
| FR-TRB-06 | Output a structured `Diagnosis` {root_cause, confidence, evidence[], next_steps[]}. | P0 |

### 4.6 Resolution Agent & Action Execution (FR-RES)

| ID | Requirement | Priority |
|---|---|---|
| FR-RES-01 | Generate a structured `ResolutionPlan` {summary, steps[], actions[], risk_level, customer_message}. | P0 |
| FR-RES-02 | Only use actions from the **Action Catalogue** (see 4.6.1). | P0 |
| FR-RES-03 | Evaluate every action against the policy engine → `auto_approve`, `require_agent`, `require_supervisor` or `deny`. | P0 |
| FR-RES-04 | Run approved actions idempotently (idempotency key per action) with retries and compensation where possible. | P1 |
| FR-RES-05 | Draft the customer response in brand tone, grounded in evidence, with no unsupported promises. | P0 |
| FR-RES-06 | Support "co-pilot mode" (drafts only, agent sends) and "autopilot mode" (AI sends). Autopilot is enabled per intent, only for the intents approved in §12 Q3 once each passes its entry gate, and can optionally be restricted to some channels. | P0 |
| FR-RES-07 | Confirm the outcome with the customer and close the ticket after confirmation or a timeout (e.g., 48 h). | P1 |

#### 4.6.1 Action Catalogue (initial)

| Action | Type | Default Policy |
|---|---|---|
| `send_password_reset` | Account | Auto |
| `resend_verification_email` | Account | Auto |
| `issue_refund(amount)` | Billing | RULE-01, in USD: ≤ $50 Auto; > $50–$500 Agent; > $500–$1,000 Senior agent or Supervisor; > $1,000 Supervisor. 3+ refunds in 30 days: Supervisor |
| `apply_credit(amount)` | Billing | Same as refund |
| `change_subscription_plan` | Billing | Agent |
| `cancel_subscription` | Billing | Agent (retention offer first) |
| `create_replacement` (resend or replace items) | Orders | ≤$100 Auto; else Agent |
| `update_shipping_address` | Orders | Auto if order not shipped |
| `force_logout_all_sessions` | Security | Auto (protective) |
| `unlock_account` | Security | Agent |
| `delete_account` | Privacy | Supervisor + identity verification |
| `create_bug_report` (Jira) | Engineering | Auto |
| `schedule_callback` | CX | Auto |

### 4.7 Escalation Agent (FR-ESC)

| ID | Requirement | Priority |
|---|---|---|
| FR-ESC-01 | Escalate on rules: legal/regulatory/security/data breach/self-harm/threat keywords (RULE-04), P1 severity with confidence < 0.85, VIP + negative sentiment, 2 failed resolution attempts, customer asks for a human. | P0 |
| FR-ESC-02 | Escalate on model judgement: the Escalation Agent scores risk 0–1 with a rationale. | P0 |
| FR-ESC-03 | Route to queues (Billing, Technical L2, Security, Legal, VIP) using skills-based routing. | P0 |
| FR-ESC-04 | Attach a handover package: summary, timeline, customer context, diagnosis, actions tried, suggested next step. | P0 |
| FR-ESC-05 | Send the customer a holding message with expectation setting (ETA by SLA). For RULE-04 risk types, send only the fixed, Legal-approved template for that type; no generated text. | P0 |
| FR-ESC-06 | Notify through Slack/Teams/email; page the on-call (PagerDuty) for P1 and re-page if not acknowledged within 5 minutes (RULE-03). | P0 |
| FR-ESC-07 | Track escalation SLA; re-escalate when breached. | P1 |

### 4.8 Supervisor Agent / Orchestration (FR-ORC)

| ID | Requirement | Priority |
|---|---|---|
| FR-ORC-01 | Coordinate the specialist agents through a LangGraph state graph with conditional routing. | P0 |
| FR-ORC-02 | Keep the per-ticket graph state with checkpoints (resume after a crash or HITL pause). | P0 |
| FR-ORC-03 | Enforce budgets: max steps (25), max tool calls (15), max tokens and wall-clock limit per run. | P0 |
| FR-ORC-04 | Interrupt the graph for human approval and resume when a decision arrives. | P0 |
| FR-ORC-05 | Emit a trace span for every node and tool call. | P0 |

### 4.9 Memory (FR-MEM)

| ID | Requirement | Priority |
|---|---|---|
| FR-MEM-01 | **Short-term memory:** conversation window and working state in Redis (TTL 24 h after the last activity). | P0 |
| FR-MEM-02 | **Long-term memory:** customer facts, preferences and an episodic summary of past tickets in PostgreSQL + vector store. | P0 |
| FR-MEM-03 | **Semantic memory:** resolved-case knowledge, shared across customers (anonymised). | P1 |
| FR-MEM-04 | Memory writes are extracted by an LLM into typed facts, with source ticket and confidence; conflicting facts are versioned. | P1 |
| FR-MEM-05 | Agents/admins can view, edit and delete memory; erasure requests purge it. | P0 |

### 4.10 Summaries & Learning (FR-LRN)

| ID | Requirement | Priority |
|---|---|---|
| FR-LRN-01 | Generate a ticket summary on handover and at closure (problem, cause, resolution, actions, sentiment). | P0 |
| FR-LRN-02 | Capture feedback: agent edits to drafts, thumbs up/down, CSAT, approval/rejection reasons. | P0 |
| FR-LRN-03 | Nightly job: cluster resolved tickets, propose KB articles and update the resolved-cases index. | P1 |
| FR-LRN-04 | Turn agent corrections into evaluation cases (regression dataset). | P1 |

### 4.11 Support Dashboard (FR-UI)

| ID | Screen / Feature | Description | Priority |
|---|---|---|---|
| FR-UI-01 | Login / SSO | OIDC login, MFA | P0 |
| FR-UI-02 | Ticket Inbox | Filterable queue (status, severity, channel, assignee, AI state), SLA timers | P0 |
| FR-UI-03 | Ticket Workspace | Conversation thread, AI summary, classification, customer 360 panel, retrieved sources, diagnosis, resolution plan, draft reply editor | P0 |
| FR-UI-04 | Agent Trace Viewer | Step-by-step agent graph timeline: nodes, tool calls, inputs/outputs, latency, tokens | P0 |
| FR-UI-05 | Approvals Inbox | Pending actions with risk, rationale and evidence; Approve / Edit / Reject with reason | P0 |
| FR-UI-06 | Escalation Queue | Escalated tickets by queue with handover packages | P0 |
| FR-UI-07 | Customer 360 | Profile, plan, orders, history, long-term memory (editable) | P0 |
| FR-UI-08 | Knowledge Admin | Sources, ingestion jobs, chunk preview, re-index, KB gaps, article review | P1 |
| FR-UI-09 | Analytics | KPIs: volume, autonomous rate, FRT, MTTR, CSAT, escalation rate, cost/tokens | P0 |
| FR-UI-10 | AI Quality / Evals | Eval runs, scores by metric, regressions, sampled conversations for QA | P1 |
| FR-UI-11 | Admin Settings | Users, roles, policies/thresholds, action catalogue, channel modes, API keys, integrations | P0 |
| FR-UI-12 | Audit Log | Searchable, exportable, read-only | P0 |
| FR-UI-13 | Real-time Updates | WebSocket push for new messages, approvals and status changes | P0 |
| FR-UI-14 | Customer Chat Widget | Embeddable widget; AI disclosure; "Talk to a human" button; CSAT prompt | P0 |

### 4.12 Administration & Security (FR-ADM)

| ID | Requirement | Priority |
|---|---|---|
| FR-ADM-01 | Authentication: OIDC SSO for staff; JWT access tokens (15 min) + refresh tokens; API keys for system integrations. | P0 |
| FR-ADM-02 | RBAC roles: `customer`, `agent`, `senior_agent`, `supervisor`, `knowledge_manager`, `admin`, `auditor`, `service`. | P0 |
| FR-ADM-03 | Rate limiting per IP, user, API key and tenant (sliding window in Redis). | P0 |
| FR-ADM-04 | Configurable policies (approval thresholds, escalation rules, channel modes) without redeploying. | P0 |
| FR-ADM-05 | Immutable audit log of logins, config changes, AI actions and approvals. | P0 |
| FR-ADM-06 | Multi-tenant ready: `tenant_id` on all data; row-level isolation. | P1 |

---

## 5. Agent Specifications (Product View)

| Agent | Responsibility | Inputs | Outputs | Tools |
|---|---|---|---|---|
| **Support Supervisor** | Classifies, plans, routes between agents, enforces budgets, decides the final step | Ticket, messages, state | `Classification`, routing decisions, final state | Policy lookup, ticket update |
| **Customer Agent** | Identifies the customer and builds context | Customer identifiers | `CustomerContext` | CRM, billing, orders, memory (MCP) |
| **Knowledge/RAG Agent** | Retrieves and synthesises grounded knowledge | Query, filters | `KnowledgeResult` with citations | Hybrid search, ticket search, reranker |
| **Troubleshooting Agent** | Diagnoses technical issues | Classification, context, knowledge | `Diagnosis` | Status page, logs, account health, bug tracker |
| **Resolution Agent** | Plans and runs the fix and writes the response | Diagnosis, context, knowledge | `ResolutionPlan`, action results, reply | Action catalogue (MCP), policy engine |
| **Escalation Agent** | Assesses risk and hands over to humans | Full state | `EscalationDecision`, handover package | Routing, notifications |

---

## 6. Non-Functional Requirements

| Category | ID | Requirement |
|---|---|---|
| Performance | NFR-01 | Chat first-token latency p95 < 3 s; full AI response p95 < 12 s (without actions). |
| Performance | NFR-02 | Retrieval (hybrid + rerank) p95 < 800 ms. |
| Performance | NFR-03 | Dashboard API p95 < 300 ms for non-AI endpoints. |
| Scalability | NFR-04 | 500 concurrent conversations, 50k tickets a day at GA; horizontally scalable to 5×. |
| Availability | NFR-05 | 99.9% monthly for the API and widget; graceful degradation to "human queue" if the LLM is unavailable. |
| Durability | NFR-06 | RPO ≤ 15 min, RTO ≤ 1 h. |
| Security | NFR-07 | OWASP ASVS L2; OWASP Top 10 for LLM applications mitigations; TLS 1.2+; AES-256 at rest; secrets in a vault. |
| Privacy | NFR-08 | PII redaction in logs and traces; data residency per tenant; erasure within 30 days. |
| Observability | NFR-09 | 100% of requests traced (OpenTelemetry); structured JSON logs; metrics dashboards and alerts. |
| AI Quality | NFR-10 | On the gold eval sets: category accuracy ≥ 92%, intent macro-F1 ≥ 0.90, P1 recall ≥ 0.98; faithfulness ≥ 0.95 (claim-level, before output guardrails); hallucination rate < 2% of sent answers (after output guardrails); answer relevance ≥ 0.90; context precision ≥ 0.85. Release blocked on regression > 3%. |
| Cost | NFR-11 | Average LLM cost ≤ USD 0.15 per autonomously resolved ticket. |
| Accessibility | NFR-12 | Dashboard and widget meet WCAG 2.1 AA. |
| Portability | NFR-13 | Runs on any Kubernetes cluster; cloud specifics isolated in IaC and adapters. |
| Maintainability | NFR-14 | ≥ 80% unit-test coverage on backend core; typed Python (mypy) and TypeScript. |

---

## 7. Guardrails (Product Requirements)

| Layer | Guardrail |
|---|---|
| Input | Prompt-injection detection; PII detection and masking; toxicity filter; size limits; attachment scanning |
| Retrieval | Visibility filters (public vs internal); source allow-list; injected instructions in documents are treated as data |
| Reasoning | Budget limits; tool allow-list per agent; structured output validation with retry |
| Action | Policy engine; approval gates; idempotency; dry-run preview; amount caps |
| Output | Grounding check (claims ⇔ citations); no PII of other customers; brand/tone checks; no unsupported commitments; disclosure footer |

---

## 8. Analytics & Telemetry Events

| Event | Properties |
|---|---|
| `ticket.created` | channel, tenant, category, severity |
| `agent.node.completed` | node, latency_ms, tokens_in/out, model, success |
| `tool.called` | tool, agent, latency_ms, status |
| `action.proposed` / `action.executed` | action, amount, policy_decision, approver |
| `ticket.escalated` | reason_codes, queue, risk_score |
| `ticket.resolved` | resolution_type (auto/assisted/human), time_to_resolve |
| `draft.edited` | edit_distance, accepted |
| `feedback.submitted` | type, score |

---

## 9. Release Plan

| Release | Contents |
|---|---|
| **MVP (v0.1)** | Chat + email + API intake; classification; hybrid RAG + rerank over docs & tickets; Customer Agent (read-only); summaries; co-pilot drafts; rule-based escalation; dashboard (Inbox, Workspace, Trace, Admin basics); auth + RBAC; eval harness v1 + CI eval gate (classification, RAG); tracing (OpenTelemetry, Langfuse); Docker Compose |
| **Beta (v0.5)** | Troubleshooting Agent; Resolution Agent with action catalogue + HITL approvals; long-term memory; guardrails v2; learning loop (feedback, resolved-ticket indexing, KB mining with review); eval harness v2 (e2e scenarios, red-team, action correctness); Kubernetes deployment on the primary cloud; autopilot for the approved intents (§12 Q3), switched on per intent once it passes its entry gate |
| **GA (v1.0)** | Autopilot generally available for the approved intents (no new intents without a decision); analytics; dashboards and alerts; multi-cloud deployments (AWS, Azure, GCP); load and pen testing |
| **v1.x** | Multilingual (5 additional languages, BR-04); KB gap reports; voice; proactive support; advanced routing; per-tenant model tuning |

---

## 10. Acceptance Criteria (Key User Stories)

**US-01 – Auto-classify a ticket**
*As an agent, I want every new ticket classified so I can prioritise.*
- Given a new ticket, when it is ingested, then category, severity, sentiment and intent are attached within 5 s.
- Classification JSON validates against the schema; confidence is shown in the UI.

**US-02 – Grounded answer with citations**
*As a customer, I want accurate answers.*
- Every factual answer contains ≥ 1 citation from the allowed sources.
- If retrieval confidence < threshold, the AI asks a clarifying question or escalates. It does not guess.

**US-03 – Approve a high-value refund**
*As an agent, I want to approve risky actions before they run.*
- A refund of more than $50 and up to $500 creates a pending agent approval; it does not run until it is approved. A refund of exactly $50 or less runs automatically (autopilot only).
- A refund of more than $500 and up to $1,000 needs a senior agent or supervisor; more than $1,000 needs a supervisor.
- Approval shows the amount, rationale, evidence links and policy rule.
- After approval, the action runs exactly once; the customer is notified; the audit entry includes the approver ID.

**US-04 – Immediate escalation of security risk**
- A message containing account-compromise signals is escalated to the Security queue within 10 s, with P1 severity.
- The AI sends only the approved holding template.

**US-05 – Customer memory**
- When a returning customer starts a chat, the AI knows their open tickets and stored preferences (e.g., "prefers email follow-up") without asking again.

**US-06 – Ticket summary**
- On escalation and closure, a summary of ≤ 150 words with problem/cause/resolution/next steps is stored and shown.

**US-07 – Talk to a human**
- Clicking "Talk to a human" or asking for a human once in a message transfers the conversation to the human queue with the full context (RULE-09).

---

## 11. Dependencies & Integrations

| System | Purpose | Interface |
|---|---|---|
| LLM provider | Reasoning, generation, classification | HTTPS API through an LLM gateway |
| Embedding model | Vector embeddings | Self-hosted BGE-M3; API as fallback (Q6) |
| Reranker | Cross-encoder reranking | Self-hosted BGE reranker; API as fallback (Q6) |
| CRM (e.g., Salesforce/HubSpot) | Customer profile | MCP server / REST |
| Billing (e.g., Stripe) | Invoices, refunds | MCP server |
| Order Management | Orders, shipping | MCP server |
| Identity (Okta/Azure AD/Google) | Staff SSO | OIDC |
| Email (SES/SendGrid/Graph) | Inbound/outbound email | Webhook / API |
| Bug tracker (Jira/Linear) | Bug linking/creation | MCP server |
| Notifications (Slack/Teams/PagerDuty) | Escalation alerts | Webhook/API |

---

## 12. Open Questions (answered)

Decisions approved on 2026-12-25; details and rationale in `docs/06-PHASE0-DECISIONS.md` (ACSRP-DEC-001).

| # | Question | Owner | Decision |
|---|---|---|---|
| Q1 | Which CRM/billing systems are in scope for the first integration? | Support Ops | MVP uses mock adapters modelled on Stripe (billing) and HubSpot (CRM); real APIs in Phase 2. Order system: in-house, mocked until named |
| Q2 | Are approval thresholds per region/currency? | Finance | Thresholds in USD; amounts converted at a daily rate (rate stored for audit); per-region overrides in policy config |
| Q3 | Which categories are allowed in autopilot at GA? | Head of Support | Only `feature_question`, `setup_help`, `order_status`, `invoice_request`, `password_reset` and `duplicate_charge` ≤ USD 50. Each needs ≥ 95% eval accuracy and 2 weeks in co-pilot with ≥ 90% of drafts sent unchanged or with minor edits. Never security, legal, P1, VIP/Enterprise or risk-flagged tickets. An intent may go live in Beta once it passes the gate (review finding AR-21) |
| Q4 | Which cloud is primary for production vs reference? | Engineering | AWS primary; Azure and GCP reference deployments (Phase 3) |
| Q5 | Data residency requirements per customer segment? | Legal | Single US region for MVP and Beta (synthetic or non-EU data only); EU region for data and LLM inference before onboarding EU/UK customers; residency set per tenant in config |
| Q6 | Self-hosted embeddings/reranker vs API? | AI Team | Self-host BGE-M3 and the BGE reranker (CPU for MVP, GPU from Beta if needed); API provider as fallback |
