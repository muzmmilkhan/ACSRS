# Business Requirements Document (BRD)

## Autonomous Customer Support & Resolution Platform (ACSRP)

| Field | Value |
|---|---|
| Document ID | ACSRP-BRD-001 |
| Version | 1.2 |
| Status | Draft for Review |
| Date | 2026-12-25 |
| Owner | Product Management |
| Related Documents | ACSRP-PRD-001, ACSRP-HLD-001, ACSRP-LLD-001 |

---

## 1. Document Control

### 1.1 Revision History

| Version | Date | Author | Description |
|---|---|---|---|
| 0.1 | 2026-12-20 | Product Team | Initial draft |
| 1.0 | 2026-12-25 | Product Team | Baseline for stakeholder review |
| 1.1 | 2026-12-25 | Product Team | Applied Phase 0 decisions (ACSRP-DEC-001): RULE-01, -02, -03, -04, -05, -07, -09 updated |
| 1.2 | 2026-12-25 | Product Team | BR-22 adds Senior Agent (RULE-01). Architecture review decisions (ACSRP-REV-001): BR-04 languages moved to Phase 4; autopilot for approved intents in Phase 2; quality metrics defined (BO-8, §9); data residency wording aligned with Q5 (§16) |

### 1.2 Approvals

| Role | Name | Signature | Date |
|---|---|---|---|
| Executive Sponsor | | | |
| Head of Customer Support | | | |
| Head of Engineering | | | |
| CISO / Security Lead | | | |
| Compliance Officer | | | |

---

## 2. Executive Summary

Businesses get support requests through email, live chat, ticketing systems and in-app widgets. Most current "AI support" tools only **write answers**. They do not look into the problem, check the customer's account, take action, or learn from past resolutions. So human agents still do most of the work: triage, lookups, troubleshooting, refunds, account changes and escalations.

The **Autonomous Customer Support & Resolution Platform (ACSRP)** is an AI system built from several cooperating agents. Through the full support lifecycle it can:

> **Understand → Investigate → Retrieve → Decide → Act → Escalate → Remember**

ACSRP classifies and prioritises requests, retrieves relevant knowledge and past tickets, looks up customer context, troubleshoots, proposes and runs **approved** resolution actions, escalates high-risk cases to humans, and keeps a long-term memory of each customer. Every resolved case also improves future answers.

The platform is cloud-portable. One reference architecture is deployed on **AWS, Azure and GCP**, so the organisation avoids vendor lock-in and engineering teams learn how cloud-native services map across providers.

---

## 3. Business Problem Statement

### 3.1 Current State

| # | Problem | Business Impact |
|---|---|---|
| P1 | High ticket volume, much of it repetitive (password resets, billing questions, order status) | High cost per ticket; agents burn out |
| P2 | Manual triage and routing | Slow first response; misrouted tickets |
| P3 | Knowledge is scattered across docs, wikis and old tickets | Inconsistent answers; long handle time |
| P4 | AI chatbots only answer and cannot act | Low containment; customers get frustrated and repeat themselves |
| P5 | No memory of the customer across channels | Customers repeat context; poor CSAT |
| P6 | Escalations depend on agent judgement | High-risk cases (legal, security, VIP churn) are missed or delayed |
| P7 | Lessons from resolved tickets are not reused | The same problems are solved again from scratch |
| P8 | Little auditability of AI decisions | Compliance and trust risk |

### 3.2 Desired Future State

An AI-first support operation that:

- Resolves most routine requests from start to finish without a human.
- Gives human agents a full case summary, a diagnosis and a recommended plan.
- Runs real actions (refunds, resets, plan changes) within policy limits, with human approval when risk is high.
- Escalates sensitive, high-value or unclear cases automatically and quickly.
- Keeps learning from resolved cases and from feedback.
- Is secure, auditable, observable and deployable on any major cloud.

---

## 4. Business Objectives

| ID | Objective | Measure | Target (12 months after GA) |
|---|---|---|---|
| BO-1 | Reduce support operating cost | Cost per resolved ticket | ↓ 40% |
| BO-2 | Increase autonomous resolution | % of tickets resolved with no human touch | ≥ 50% of Tier-1 tickets |
| BO-3 | Improve speed of service | First Response Time (FRT) | < 30 seconds for AI-handled channels |
| BO-4 | Improve speed of resolution | Mean Time To Resolution (MTTR) | ↓ 50% |
| BO-5 | Improve customer satisfaction | CSAT | ↑ 15 points |
| BO-6 | Improve agent productivity | Tickets handled per agent per day | ↑ 60% |
| BO-7 | Reduce escalation misses | High-risk cases escalated within SLA | ≥ 98% |
| BO-8 | Keep AI quality and safety high | Hallucination rate: share of sent answers (after output guardrails) containing an unsupported claim (eval set) | < 2% |
| BO-9 | Ensure compliance and auditability | AI actions with a full audit trail | 100% |
| BO-10 | Cloud portability | Clouds with a validated deployment | 3 (AWS, Azure, GCP) |

---

## 5. Scope

### 5.1 In Scope

| Area | Capabilities |
|---|---|
| Intake | Email, web chat, ticket API and in-app widget ingestion; normalised ticket model |
| Understanding | Intent detection, entity extraction, sentiment, language detection, severity/priority classification |
| Knowledge | Search of product documentation, FAQs and runbooks; search of historical tickets (hybrid retrieval + reranking) |
| Customer context | Retrieval of customer profile, subscription, orders, billing and interaction history |
| Troubleshooting | Guided diagnostic reasoning, tool-based checks (service status, logs, account state) |
| Resolution | Resolution plans, customer-facing responses, approved actions |
| Human-in-the-loop | Approval workflows for risky actions; agent takeover; feedback capture |
| Escalation | Rule-based and AI-based risk detection; routing to the right human queue with full context |
| Memory | Short-term (conversation) and long-term (customer profile, preferences, history) memory |
| Summarisation | Automatic ticket summaries, handover notes, closure summaries |
| Learning | Turning resolved cases into reusable knowledge; feedback loops; evaluation datasets |
| Dashboard | Web dashboard for agents, supervisors and admins |
| Platform | Authentication, RBAC, API security, rate limiting, background jobs, logging, observability, evaluation |
| Deployment | Docker-based packaging; reference deployments on AWS, Azure and GCP |

### 5.2 Out of Scope (Phase 1)

- Voice/telephony channels (IVR, call transcription). Planned for a later phase.
- Social media channels (X, Facebook, Instagram).
- Native mobile apps for agents (the dashboard will be responsive).
- Training or fine-tuning a foundation model from scratch.
- Replacing the existing CRM/billing systems. ACSRP integrates with them.
- Multi-tenant SaaS billing for selling ACSRP to outside customers.

---

## 6. Stakeholders

| Stakeholder | Role / Interest | Involvement |
|---|---|---|
| Executive Sponsor | Funding; business outcomes | Approves scope and budget |
| Head of Customer Support | Operational owner; KPIs | Defines policies, SLAs and escalation rules |
| Support Agents (L1/L2/L3) | Primary users of the dashboard | Review AI output, approve actions, handle escalations |
| Support Supervisors / QA | Quality, coaching, workforce | Monitor dashboards, audit AI decisions |
| Customers (end users) | Receive support | Indirect: experience and CSAT |
| Knowledge Managers | Own documentation | Curate the KB, approve auto-generated articles |
| Engineering / Platform | Build and run the system | Development, DevOps, SRE |
| Data / AI Team | Models, RAG, evaluation | Prompt design, retrieval tuning, evals |
| Security (CISO) | Data protection, access control | Security review, pen testing |
| Legal & Compliance | GDPR/CCPA, AI regulation, audit | Policy sign-off, data retention rules |
| Finance | Refund/credit limits, cost | Sets action thresholds; tracks ROI |
| Training / Academy | Upskilling engineers | Uses the multi-cloud reference implementation as curriculum |

---

## 7. Business Requirements

Priority: **M** = Must, **S** = Should, **C** = Could (MoSCoW).

### 7.1 Customer Request Handling

| ID | Requirement | Priority |
|---|---|---|
| BR-01 | The system shall accept support requests from email, web chat, ticketing API and in-app widget. | M |
| BR-02 | The system shall understand the customer's intent, the entities involved (order ID, product, error code) and their sentiment. | M |
| BR-03 | The system shall classify each request by category, severity (P1–P4) and urgency. | M |
| BR-04 | The system shall detect the customer's language and respond in the same language (at least English at launch, plus 5 additional languages in Phase 4). | S |

### 7.2 Investigation & Knowledge

| ID | Requirement | Priority |
|---|---|---|
| BR-05 | The system shall search product documentation, FAQs and runbooks to find relevant answers. | M |
| BR-06 | The system shall search previously resolved tickets for similar issues and their resolutions. | M |
| BR-07 | The system shall retrieve customer information (profile, plan, orders, billing, past interactions) from systems of record. | M |
| BR-08 | The system shall cite the sources used for every knowledge-based answer. | M |
| BR-09 | The system shall carry out step-by-step troubleshooting using diagnostic tools and the available data. | M |

### 7.3 Decision & Action

| ID | Requirement | Priority |
|---|---|---|
| BR-10 | The system shall produce a structured resolution plan (diagnosis, steps, proposed actions, risk level). | M |
| BR-11 | The system shall run approved actions (e.g., password reset, refund within limit, subscription change, resending an order) through governed integrations. | M |
| BR-12 | Actions above defined risk or monetary thresholds shall require human approval before they run. | M |
| BR-13 | The system shall never run an action outside the catalogue of allowed actions. | M |
| BR-14 | The system shall communicate the resolution to the customer clearly, in a tone that matches the brand. | M |

### 7.4 Escalation

| ID | Requirement | Priority |
|---|---|---|
| BR-15 | The system shall automatically escalate high-risk cases (legal threats, security incidents, data breach reports, VIP churn risk, low AI confidence, repeated failure, strongly negative sentiment). | M |
| BR-16 | Escalated cases shall be routed to the correct human queue with a complete case summary and the evidence collected. | M |
| BR-17 | Customers shall be able to ask for a human at any time. | M |

### 7.5 Memory & Learning

| ID | Requirement | Priority |
|---|---|---|
| BR-18 | The system shall remember customer context across conversations and channels (preferences, past issues, open cases). | M |
| BR-19 | The system shall generate a summary for every ticket at handover and at closure. | M |
| BR-20 | The system shall learn from resolved cases by adding validated resolutions to the knowledge base. | S |
| BR-21 | The system shall capture agent and customer feedback (thumbs up/down, CSAT, corrections) to improve quality. | S |

### 7.6 Operations, Governance & Platform

| ID | Requirement | Priority |
|---|---|---|
| BR-22 | All users shall be authenticated, with access controlled by role (Agent, Senior Agent, Supervisor, Admin, Knowledge Manager, Auditor). | M |
| BR-23 | All AI decisions, tool calls and actions shall be logged in a tamper-evident audit trail. | M |
| BR-24 | The system shall protect PII and comply with GDPR/CCPA (consent, data minimisation, right to erasure). | M |
| BR-25 | The system shall apply guardrails: no harmful content, no prompt injection exploitation, no PII leakage, no unsupported promises. | M |
| BR-26 | The system shall give supervisors real-time dashboards for volume, resolution rate, SLA, CSAT and AI quality. | M |
| BR-27 | The system shall support continuous evaluation of AI quality using benchmark datasets. | M |
| BR-28 | The system shall be deployable on AWS, Azure and GCP from one codebase and architecture. | M |
| BR-29 | The system shall stay available during peak load (seasonal spikes up to 5× normal volume). | M |
| BR-30 | The system shall integrate with existing CRM, billing, order management and identity systems through standard interfaces (REST, MCP). | M |

---

## 8. Business Rules

| ID | Rule |
|---|---|
| RULE-01 | Refunds or credits, in USD equivalent at the daily exchange rate (per-region overrides allowed): ≤ USD 50 run automatically; > 50 and ≤ 500 need Agent approval; > 500 and ≤ 1,000 need Senior agent or Supervisor approval; > 1,000 need Supervisor approval. |
| RULE-02 | Any account deletion, ownership transfer or security-related change always needs human approval. Exception: the protective action of signing out all sessions may run automatically when an account compromise is suspected. |
| RULE-03 | P1 (critical) issues must be acknowledged within 5 minutes, and every escalated P1 pages on-call. Below 0.85 AI confidence the AI stops working the case; at or above it, the AI may keep working alongside the human. |
| RULE-04 | Messages that mention legal action, regulators, a data breach, self-harm or threats are escalated immediately and the AI does not respond autonomously; it may only send the fixed, Legal-approved holding template for that risk type. |
| RULE-05 | VIP/Enterprise customers' tickets are flagged; the AI may draft responses, but sending them needs agent review (configurable per tenant). |
| RULE-06 | The AI must not invent policies, prices or commitments that are not in approved sources. |
| RULE-07 | Customer PII must always be masked in logs and in any data sent to model providers, and every model provider must be covered by a DPA. |
| RULE-08 | Auto-generated knowledge articles must be approved by a Knowledge Manager before they are published to the customer-facing KB. |
| RULE-09 | A customer is transferred to a human on the first explicit request (button or message). The AI may ask once whether it can help only when the request is ambiguous. |
| RULE-10 | Conversation data is retained for 24 months (configurable per region), then anonymised. |

---

## 9. Success Metrics & KPIs

| Category | KPI | Definition | Baseline | Target |
|---|---|---|---|---|
| Efficiency | Autonomous Resolution Rate | Tickets closed by AI with no human touch ÷ total | ~5% | ≥ 50% (Tier-1) |
| Efficiency | Average Handle Time (AHT) | Agent time per human-handled ticket | 12 min | 6 min |
| Speed | First Response Time | Time to first meaningful response | 4 h (email) | < 30 s |
| Speed | MTTR | Time from creation to resolution | 26 h | 13 h |
| Quality | CSAT | Post-resolution survey score | 72% | 87% |
| Quality | Reopen Rate | Resolved tickets reopened within 7 days | 11% | < 6% |
| AI Quality | Groundedness / Faithfulness | Share of claims supported by retrieved sources, judged per claim before output guardrails (eval) | n/a | ≥ 95% |
| AI Quality | Classification Accuracy | Category accuracy vs gold labels; intent macro-F1 ≥ 0.90 and P1 recall ≥ 98% are tracked with it (LLD §21.2) | n/a | ≥ 92% |
| Safety | Escalation Recall | High-risk cases correctly escalated | n/a | ≥ 98% |
| Safety | Unauthorized Action Rate | Actions run outside policy | n/a | 0 |
| Cost | Cost per Ticket | Total support cost ÷ tickets | USD 6.20 | USD 3.70 |
| Platform | Availability | Monthly uptime of the customer-facing API | n/a | 99.9% |

---

## 10. Assumptions

1. Existing systems of record (CRM, billing, orders, identity) expose APIs or can be wrapped as MCP servers.
2. Product documentation and at least 12 months of historical tickets are available for ingestion.
3. A commercial LLM provider is available under an enterprise agreement with a Data Processing Addendum (DPA).
4. The support team will provide policy definitions, escalation rules and approval thresholds.
5. Each cloud provider account (AWS, Azure, GCP) will be provisioned with the required quotas.
6. Agents will be trained on the new dashboard before go-live.

## 11. Constraints

| Type | Constraint |
|---|---|
| Technology | Frontend React/Next.js; Backend FastAPI (Python); DB PostgreSQL; Cache Redis; Vector DB; Agents on LangGraph |
| Regulatory | GDPR, CCPA; EU AI Act transparency (customers must be told they are talking to AI) |
| Security | SSO/OIDC; encryption in transit (TLS 1.2+) and at rest (AES-256); least-privilege access |
| Budget | LLM token spend capped per month; cost dashboards required |
| Timeline | MVP within 12 weeks; GA within 24 weeks |
| Portability | No hard dependency on one cloud's proprietary AI service in the core path; cloud services must sit behind abstractions |

## 12. Dependencies

- Identity Provider (Okta / Azure AD / Google Workspace / Cognito) for staff SSO.
- Email provider (SES / SendGrid / Microsoft Graph) and chat widget.
- LLM provider API and embeddings model.
- CRM / billing / order management APIs.
- Cloud accounts and networking (VPC/VNet), DNS and certificates.

---

## 13. Risks & Mitigations

| ID | Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| R-01 | AI gives incorrect or hallucinated answers | Medium | High | Grounded RAG with citations, confidence thresholds, guardrails, continuous evals, HITL |
| R-02 | AI runs a harmful or unauthorized action | Low | Critical | Allow-listed action catalogue, policy engine, approval gates, idempotency, full audit |
| R-03 | Prompt injection through customer messages or documents | Medium | High | Input sanitisation, instruction hierarchy, tool permission scoping, output validation |
| R-04 | PII leakage | Low | Critical | PII detection and masking, encryption, RBAC, DPA with providers, data residency |
| R-05 | LLM provider outage or latency spikes | Medium | Medium | Retries, fallback models, queueing, graceful degradation to human routing |
| R-06 | Runaway LLM cost | Medium | Medium | Token budgets, caching, model tiering, per-tenant quotas, cost alerts |
| R-07 | Agents resist adoption | Medium | Medium | Change management, co-pilot mode first, transparency, training |
| R-08 | Knowledge base is out of date | High | Medium | Scheduled re-ingestion, freshness metadata, KB gap reports |
| R-09 | Multi-cloud complexity raises operational burden | Medium | Medium | IaC (Terraform), containerisation, consistent observability stack |
| R-10 | Regulatory changes (AI Act) | Medium | Medium | Compliance reviews, explainability, AI disclosure, human oversight by design |

---

## 14. Cost–Benefit Overview (Indicative)

| Item | Year 1 (USD) |
|---|---|
| Engineering build (team of 8 for 6 months) | 900,000 |
| Cloud infrastructure (3 environments × primary cloud + 2 reference clouds) | 180,000 |
| LLM and embedding usage | 120,000 |
| Tooling (observability, security, eval) | 40,000 |
| **Total Investment** | **1,240,000** |
| Support cost savings (40% of USD 4.5M support budget, ramped) | 1,300,000 |
| Churn reduction value (CSAT improvement) | 400,000 |
| **Estimated Year-1 Benefit** | **1,700,000** |
| **Payback period** | ~9 months |

*Figures are placeholders for business-case modelling. Finance should validate them.*

---

## 15. Phased Roadmap

| Phase | Duration | Scope | Exit Criteria |
|---|---|---|---|
| Phase 0 – Discovery | Weeks 1–2 | Data audit, policy definitions, architecture sign-off | BRD/PRD/HLD approved |
| Phase 1 – MVP (Co-pilot) | Weeks 3–12 | Chat + email intake, classification, RAG over docs and tickets, customer lookup, summaries, agent dashboard, draft responses, escalation rules | AI drafts accepted ≥ 60%; eval pass |
| Phase 2 – Autonomous Tier-1 | Weeks 13–20 | Action execution with HITL, troubleshooting agent, long-term memory, learning loop, guardrails v2, autopilot for the approved intents (Q3), each once it passes its entry gate | ≥ 30% autonomous resolution; 0 unauthorized actions |
| Phase 3 – GA & Multi-Cloud | Weeks 21–24 | Hardening, observability, deployments on AWS/Azure/GCP, load and security testing | 99.9% SLO; pen test passed |
| Phase 4 – Optimise | Ongoing | Multilingual, voice, advanced analytics, cost optimisation | KPI targets met |

---

## 16. Compliance & Ethical AI Requirements

- **Transparency:** Customers are told they are talking to an AI assistant and can ask for a human.
- **Human oversight:** High-impact decisions always have a human-in-the-loop option.
- **Explainability:** Every AI decision stores its rationale, sources and tool-call trace.
- **Fairness:** Escalation and prioritisation must not use protected attributes.
- **Data rights:** Supports data subject access, rectification and erasure requests.
- **Data residency:** Each tenant's data, and the LLM inference on it, stays in the tenant's home region. The MVP and Beta run in a single US region (synthetic or non-EU data only); an EU region goes live before any EU/UK customer is onboarded (decision Q5).

---

## 17. Glossary

| Term | Definition |
|---|---|
| Agentic RAG | Retrieval where an AI agent decides what to retrieve, from where, and whether to retrieve again |
| HITL | Human-in-the-loop: a human approves or corrects AI decisions |
| MCP | Model Context Protocol: an open standard for exposing tools and data to AI agents |
| RBAC | Role-Based Access Control |
| Containment / Autonomous resolution | Ticket resolved without human involvement |
| Guardrails | Controls that keep AI input and output safe, compliant and on-policy |
| Reranking | A second-stage model that reorders retrieved results by relevance |
