# Security & Privacy Kickoff (P0-11)

| Field | Value |
|---|---|
| Document ID | ACSRP-SEC-001 |
| Version | 1.0 |
| Date | 2026-12-25 |
| Refs | BRD §16, RULE-02/05/07/10, R-02/03/04; PRD NFR-07, NFR-08; HLD §10, §12, §14.4, §15; LLD §4.3, §10.3, §13.3, §14–17; decision sheet Q5; review ACSRP-REV-001 |
| Status | Kickoff complete: LLM access decided, DPA and sub-processor register opened, data classified, threat model v1 done. **Open:** the DPA review and acceptance (SP-01) must be done before any real customer data is processed. |

## 1. Scope

The kickoff covers the MVP and Beta: a single US cell on AWS (decisions Q4, Q5), co-pilot mode first and synthetic data until the data audit (P0-03) runs on real exports. It sets three things before Phase 1 code starts:

1. Which processors see customer data, and under which data processing agreement (DPA) (§2).
2. How each kind of data is classified and handled (§3).
3. The threats to the design, the controls already in the docs and the gaps that still need work (§4, §5).

The full security test programme (SAST, DAST, red team, pen test) is P3-12.

## 2. LLM Access, DPA and Sub-processors

### 2.1 Decision: Claude through Amazon Bedrock

The MVP and Beta reach Claude through **Amazon Bedrock in the AWS account of the US cell** (`us-east-1`), not the direct Anthropic API. Approved by the repo owner on 2026-12-25.

- Inference stays in the cell's AWS region, which is what HLD §14.4 requires.
- AWS is already the hosting processor, so there is one less vendor agreement.
- The gateway maps each model in `llm.yaml` (for example `claude-opus-5-6`) to the Bedrock model ID or inference profile for that region. Code never holds model IDs (LLD §10.2).
- Before a model is configured, check that it is offered in the cell's region. If it is not, use the next model in that region's list; inference never falls back to another jurisdiction.
- If an inference profile routes requests across regions, it may only use regions inside the same jurisdiction.
- The direct Anthropic API is not configured. Adding it later needs its own DPA (SP-01) and an update to this register.

### 2.2 Processor register

Only processors listed here may receive customer data. The config loader rejects an LLM provider that is not marked as covered by a DPA (LLD §10.3).

| Processor | Role | Customer data it receives | Region | Agreement | Status |
|---|---|---|---|---|---|
| AWS (EKS, RDS, ElastiCache, S3, KMS, Secrets Manager) | Hosting of the US cell | All stored data (encrypted) | us-east-1 (DR in the same jurisdiction) | AWS customer agreement + AWS data processing terms | ☐ Confirm acceptance (SP-01) |
| AWS Bedrock (Claude models) | LLM inference | Masked prompts and outputs only (§3.3) | us-east-1 | As above, plus the Bedrock service terms for third-party models | ☐ Confirm acceptance and the checklist in §2.3 (SP-01) |
| AWS SES | Outbound and inbound email | Email replies and inbound customer emails | us-east-1 | As above | ☐ With SP-01 |
| Help desk / CRM / billing / order systems | Systems of record (Q1) | Read and write through MCP | Tenant's choice | The tenant's own contracts; ACSRP acts on the tenant's behalf | Mocked in MVP; recorded per tenant at onboarding |
| PagerDuty, Slack / Teams | Internal alerts (FR-ESC-06) | Ticket link, queue, priority and reason codes only; no customer names or message text (SP-09) | Vendor-hosted | Vendor DPA | ☐ Before P1-29 goes live (SP-02) |
| GitHub | Source code and CI | None; no customer data in the repo (data audit rule, `docs/08-DATA-AUDIT.md` §2) | – | – | n/a |

Not processors, because they are self-hosted in the cell: Langfuse, the OpenTelemetry collector, Qdrant, BGE-M3 embeddings and the BGE reranker (Q6).

### 2.3 DPA checklist

Each item must be confirmed against the signed terms, by Legal or the repo owner, before real data reaches a processor in §2.2. Record where in the contract each item is covered.

| # | Item | Confirmed |
|---|---|---|
| 1 | Processing only on documented instructions, for the stated purpose (customer support) | ☐ |
| 2 | Categories of data and data subjects listed (customer contact data, message content, account and order data) | ☐ |
| 3 | Prompts and outputs are not used to train or improve models | ☐ |
| 4 | Where prompts and outputs are stored, for how long (including abuse monitoring), and who can read them; the model vendor's access | ☐ |
| 5 | Processing region; no transfer outside the jurisdiction without a transfer mechanism (needed before the EU cell, Q5) | ☐ |
| 6 | Sub-processors listed, with notice of changes | ☐ |
| 7 | Security measures (encryption in transit and at rest, access control) | ☐ |
| 8 | Breach notification within a fixed time | ☐ |
| 9 | Deletion or return of data at the end of the service | ☐ |
| 10 | Audit rights or third-party reports (SOC 2, ISO 27001) | ☐ |
| 11 | Help with data subject requests (erasure, access; LLD §13.3) | ☐ |

Until SP-01 is closed, only synthetic data is processed, as decision Q5 and the data audit already require.

## 3. Data Classification

### 3.1 Levels

| Level | Meaning | Examples |
|---|---|---|
| **C4 Restricted** | Harmful if exposed even once; never needed by the model | Passwords, API keys, tokens, secrets; full card numbers (PAN) and CVV; bank account numbers; government IDs; special-category data (health, religion, etc.) |
| **C3 Personal** | Personal data of customers or staff | Names, emails, phones, postal addresses, customer/account/order/invoice IDs, IP addresses, message bodies and attachments, memory facts, `CustomerContext`, handover packages, CSAT comments |
| **C2 Internal** | Not personal, but not for customers | Internal runbooks, policies and thresholds, prompts, masked traces, agent step metadata, eval results, analytics aggregates, audit metadata |
| **C1 Public** | Meant for customers | Public KB articles, status page text, AI disclosure text |

Data derived from a higher level keeps that level until it is masked or aggregated. For example, a masked prompt is C2, but its token-to-value map is C3 and lives only in memory for the request.

### 3.2 Handling rules

| Rule | C4 | C3 | C2 | C1 |
|---|---|---|---|---|
| Sent to the LLM | Never (masked; PAN/bank never restored) | Masked only (LLD §10.3); restored after the call where needed | Yes | Yes |
| Stored in Postgres | Not stored, except secrets in the secret manager. PAN and bank numbers are redacted at intake, keeping the last 4 digits (SP-03) | Encrypted at rest; names and phones field-encrypted (`*_enc`); RLS | Encrypted at rest; RLS | Encrypted at rest |
| Logs and traces | Never | Masked (LLD §20.1); no message bodies | Allowed | Allowed |
| Eval sets and dev data | Never | Only anonymised and reviewed (data audit §2) | Allowed | Allowed |
| Access | Service identities only | Roles in LLD §16.3, tenant-scoped | Staff roles | Anyone |
| Retention | Not kept | RULE-10 (24 months, then anonymised; LLD §13.3) | Per policy (e.g. 90 days for step I/O) | While published |
| Leaves the cell | Never | Only to processors in §2.2 | Aggregates only | Yes |

### 3.3 Inventory

| Store | Data | Level | Notes |
|---|---|---|---|
| `messages.body`, attachments (object storage) | Customer messages, files | C3 (C4 if a card or bank number is pasted) | SP-03 redacts PAN/bank numbers at intake; ClamAV scan; attachments not sent to the LLM in the MVP (SP-08) |
| `messages.body_redacted` | Masked messages | C2 | What the LLM, logs and traces see |
| `customers`, `memory_facts`, `memory_episodes`, Qdrant `customer_memory` | Profile, preferences, past issues | C3 | Erasure and retention in LLD §13.3; `memory_opt_out` |
| `tickets`, `ticket_summaries`, `escalations.handover` | Ticket metadata, summaries, handover | C3 | Summaries are generated from masked text |
| `proposed_actions`, `action_executions` | Action params and tool responses | C3 | Kept for audit; PII parameters masked on erasure |
| `agent_runs`, `agent_steps` | Run metadata, masked I/O | C2 | Step I/O deleted after 90 days |
| LangGraph checkpoints | Graph state (masked messages, context) | C3 | Worker role only; deleted 30 days after closure (LLD §4.4) |
| Redis (`conv:*`, `ctx:customer:*`, sessions) | Short-term conversation, cached context | C3 | TTL 10 min–24 h; purged on erasure |
| Qdrant `kb_docs` | Public and internal KB chunks | C1 / C2 | `visibility` filter on customer-facing queries |
| Qdrant `resolved_tickets` | Anonymised problem and resolution | C2 | Anonymised and injection-checked at indexing (SP-05) |
| `audit_log` | Who did what, IDs | C2 (holds IDs) | Append-only, hash chain, WORM export |
| `users`, `api_keys` | Staff accounts, hashed keys | C3 / C4 | Keys argon2id-hashed; shown once |
| Langfuse, OTel, logs | Masked traces, metrics | C2 | Self-hosted in the cell; 30-day traces |
| Backups / PITR | Copies of the above | Highest level they hold | Same region and jurisdiction; expire with PITR |
| `evals/datasets` (repo) | Synthetic data | C1 / C2 | No real PII, ever |

## 4. Threat Model

### 4.1 System and trust boundaries

```mermaid
flowchart LR
    subgraph Internet[Untrusted: Internet]
        CUST[Customer: widget / email]
        STAFF[Staff browser]
        ATT[Attacker]
    end
    subgraph Edge[Edge]
        WAF[WAF + rate limits]
    end
    subgraph Cell[US cell: AWS account]
        API[API]
        WK[Agent workers + LangGraph]
        PE[Policy engine + executor]
        MCP[MCP servers]
        DATA[(Postgres / Redis / Qdrant / S3)]
        OBS[Langfuse / OTel]
    end
    subgraph Ext[External processors]
        BR[Bedrock: Claude]
        SOR[Systems of record]
        NOTIF[PagerDuty / Slack]
    end
    CUST & STAFF & ATT --> WAF --> API
    API --> DATA
    API --> WK --> BR
    WK --> MCP
    PE --> MCP --> SOR
    WK --> DATA
    WK --> NOTIF
    WK --> OBS
```

Trust boundaries:
- **B1:** the Internet to the edge and API.
- **B2:** the API and workers to the LLM. All model output is treated as untrusted.
- **B3:** the cell to the systems of record, through MCP. Tool results are untrusted data.
- **B4:** between tenants inside a cell.
- **B5:** between customers inside a tenant.

### 4.2 Method

The model uses STRIDE per boundary (spoofing, tampering, repudiation, information disclosure, denial of service, elevation of privilege) plus the OWASP Top 10 for LLM Applications (LLM01–LLM10). Likelihood and impact are rated Low, Medium or High after the existing controls. Controls cite the design docs; gaps become actions in §5.

### 4.3 Threats

| ID | Threat | Category | Existing controls | Residual | Gap → action |
|---|---|---|---|---|---|
| T-01 | A customer message tells the AI to refund, reset or delete something | LLM01, LLM06 / EoP | LLMs have no write tools; policy engine; approval tiers (RULE-01); subject binding (LLD §14.2); injection classifier (LLD §15) | Low / High | Approvers could still be talked into approving: show injection flags and the evidence on the approval card (SP-06) |
| T-02 | Injected text in KB docs or resolved tickets steers answers for other customers | LLM04, LLM08 | Approved sources only; AI articles need Knowledge Manager approval (RULE-08); spotlighting of retrieved text | Medium / Medium | `resolved_tickets` is built from customer-written text: index only agent-written resolutions and summarised problems, and run the injection classifier at indexing (SP-05) |
| T-03 | One tenant reads another tenant's data | Info disclosure (B4) | Postgres RLS with fail-closed setting (LLD §4.3); residency cells; tenant-scoped cache keys | Low / High | Qdrant isolation depends on every query adding the tenant filter: wrap the client so it always injects the filter, and add a test (SP-04) |
| T-04 | One customer sees another customer's data in the same tenant | Info disclosure (B5), LLM02 | Memory keyed by customer; cross-customer output check (LLD §15); subject binding for actions | Low / High | Covered; keep the cross-customer test in the eval set |
| T-05 | An attacker poses as a customer (widget or spoofed email) to change the email, address or plan, or to reset a password | Spoofing (B1) | `identity_verified` via OTP or host-app JWT (LLD §16.2); inbound webhook HMAC | Medium / High | Only `delete_account` is marked as needing verification. Mark every account, security and money action that changes where something goes; treat email senders as unverified (SP-07) |
| T-06 | An agent approves a refund for a friend, or edits an action above their limit | EoP / Repudiation (insider) | RBAC tiers; re-evaluation of edits (LLD §16.4); hash-chained audit log | Low / Medium | No separation of duties: block approving actions on tickets the approver raised or is linked to; weekly approval-anomaly report per approver (SP-10) |
| T-07 | Customer PII reaches the LLM vendor or logs | LLM02 / Info disclosure (B2) | Always-on masking, fail-closed (RULE-07, LLD §10.3); Bedrock in-region; masked logs and traces | Medium / High | Regex and NER miss some names and addresses: measure masker recall on a labelled set, gate at ≥ 0.98 for emails/phones/cards and ≥ 0.90 for names (SP-11) |
| T-08 | Card or bank numbers pasted in chat put the platform in PCI scope | Info disclosure | Masked for the LLM | High / High | `messages.body` stores the raw text: redact PAN and bank numbers irreversibly at intake, keeping the last 4 digits; never store CVV (SP-03) |
| T-09 | AI output with HTML or links is rendered unsafely, or links to phishing sites | LLM05 / Tampering | Structured outputs; output guardrails | Medium / Medium | Render replies as text or sanitised Markdown; allow links only to tenant-approved domains (SP-12) |
| T-10 | Prompt or tool content exposes the system prompt or policy thresholds | LLM07 | Prompts hold no secrets; thresholds are business rules, not secrets | Low / Low | Accept |
| T-11 | Wrong or invented answers (prices, policies, promises) | LLM09 | Grounded RAG with citations, groundedness and commitment checks, quality gates (LLD §21.2) | Medium / Medium | Covered by the eval gate (P1-41) |
| T-12 | Flooding or long loops burn tokens or block service | LLM10 / DoS | Rate limits (LLD §17.2); token budgets; loop guards (LLD §8.3); size limits | Low / Medium | Covered |
| T-13 | A compromised dependency, image or model file | LLM03 / Tampering | Locks from public registries; SBOM, scans, cosign (LLD §25.5); images pinned by digest | Medium / High | Pin and checksum the self-hosted embedding and reranker weights; turn on Dependabot and secret scanning in GitHub (SP-13) |
| T-14 | Secrets leak through env files, images or logs | Info disclosure | Secret manager through External Secrets; `.env` only for the local stack and git-ignored | Low / High | Covered; secret scanning with SP-13 |
| T-15 | Audit log altered or deleted to hide an action | Repudiation / Tampering | No UPDATE/DELETE; per-tenant hash chain; WORM export (LLD §4.2) | Low / Medium | Covered |
| T-16 | A compromised MCP server or tool result injects instructions or reaches internal hosts | Tampering / EoP (B3) | mTLS and scoped JWTs; tool results wrapped as untrusted; write tools only through the executor | Low / High | MCP servers get egress allow-lists to their system of record only (SP-14) |
| T-17 | Malicious attachments, or images carrying PII or instructions to the model | Tampering, LLM01 | ClamAV scan; size limits | Medium / Medium | Do not send attachments to the LLM in the MVP; later, OCR and mask before any multimodal call (SP-08) |
| T-18 | Staff sessions hijacked | Spoofing / EoP | OIDC + MFA; short-lived JWTs; revocation; CSRF and CSP (LLD §16–17) | Low / High | Covered |
| T-19 | Erasure or retention misses a copy of personal data | Compliance | LLD §13.3: sweep, erasure, checkpoints, vectors, traces | Low / High | Add an erasure test that seeds one customer everywhere and checks nothing is left (SP-15) |
| T-20 | Alert channels leak customer data to third-party tools | Info disclosure | `notify.send` sends fixed internal alerts only (LLD §11.2) | Low / Medium | Alert body: ticket link, queue, priority and reason codes only, no names or message text (SP-09) |

## 5. Actions

| ID | Action | Owner | Due | Status |
|---|---|---|---|---|
| SP-01 | Review and accept the AWS agreement, data processing terms and Bedrock terms against §2.3; record clause references | Legal / Repo owner | Before any real customer data | ⬜ |
| SP-02 | DPAs for PagerDuty and Slack/Teams | Legal | Before P1-29 goes live | ⬜ |
| SP-03 | Redact PAN and bank numbers in `messages.body` at intake (keep the last 4), never store CVV; add to LLD §15 and §4.2 | BE | With P1-09 (message service) | ⬜ |
| SP-04 | Qdrant client wrapper that always adds `tenant_id` (and `visibility` for customer-facing queries); contract test | AI | With P1-19 | ⬜ |
| SP-05 | Build `resolved_tickets` from agent-written resolutions and summarised problems only; injection classifier at indexing | AI | With P1-21 | ⬜ |
| SP-06 | Approval card shows injection and risk flags next to the evidence | FE | With P2-07 | ⬜ |
| SP-07 | Mark every account, security and money action that needs `identity_verified`; email senders are unverified unless they pass OTP | BE / Security | Before P2 actions | ⬜ |
| SP-08 | No attachments sent to the LLM in the MVP; design OCR + masking before any multimodal use | AI | Phase 1 | ⬜ |
| SP-09 | Internal alert template: link, queue, priority, reason codes only | BE | With P1-29 | ⬜ |
| SP-10 | Block self-linked approvals; weekly approval-anomaly report | BE | Before P2 actions | ⬜ |
| SP-11 | Masker recall eval (labelled PII set) with gates in CI | AI | With P1-41 | ⬜ |
| SP-12 | Safe rendering of AI replies; link allow-list per tenant | FE | With P1-38 | ⬜ |
| SP-13 | Checksum-pin model weights; enable Dependabot and secret scanning on the repo | PLAT / Repo owner | Phase 1 | ⬜ |
| SP-14 | Egress allow-lists for MCP servers | PLAT | Before P2 MCP write tools | ⬜ |
| SP-15 | End-to-end erasure test | QA | With the erasure endpoint | ⬜ |

Review this model whenever a trust boundary, processor or data store changes, and before Beta and GA.

## 6. Sign-off

| Role | Name | Decision | Date |
|---|---|---|---|
| Repo owner / Security | Repo owner | Approved (actions SP-01–SP-15 open) | 2026-12-25 |
