# Phase 0 Decision Sheet – Open Questions (P0-01) and Business Rules (P0-02)

| Field | Value |
|---|---|
| Document ID | ACSRP-DEC-001 |
| Version | 1.0 (approved) |
| Date | 2026-12-25 |
| Tracker tasks | P0-01, P0-02 (and P0-04, which is Q4) |
| Sources | PRD §12 (Q1–Q6), BRD §8 (RULE-01–10), LLD §8.3, §14, §16.3 |

> **Status: all recommendations approved by the repo owner on 2026-12-25.** The decisions are applied in BRD §8 (v1.1), PRD §12 (v1.1), HLD §5.4 and §15 (v1.1) and LLD §4.2, §8.2, §14.1 and §16.4 (v1.1).

## How to use this sheet

Each item gives the question or rule, a **recommendation** and the reason for it. For each one, tick **Approve** or write the change in **Decision**, and add the name of the person deciding and the date. Once every item has a decision, the docs are updated to match and P0-01 / P0-02 are marked done.

Items marked ⚠️ are **conflicts between documents**. They need a decision even if the rule itself is fine.

## Summary

| ID | Topic | Recommendation (short) | Decision owner |
|---|---|---|---|
| Q1 | First CRM / billing integrations | Mock adapters for the MVP; first real integration = the systems behind most Tier-1 volume (Stripe + HubSpot if starting fresh) | Support Ops |
| Q2 | Thresholds per region / currency | One USD base, converted at a daily rate; per-region overrides allowed in policy config | Finance |
| Q3 | Autopilot categories at GA | 6 low-risk intents, each gated by eval and co-pilot metrics; never security, legal, P1 or VIP | Head of Support |
| Q4 | Primary cloud | AWS primary for production; Azure and GCP as reference deployments in Phase 3 | Engineering |
| Q5 | Data residency | Single US region for the MVP; EU region before onboarding EU customers | Legal |
| Q6 | Embeddings / reranker hosting | Self-host BGE-M3 and the BGE reranker; API as fallback | AI Team |
| RULE-01 ⚠️ | Refund / credit approval tiers | Keep the tiers, define the boundaries exactly, add a senior-agent tier up to USD 1,000 | Finance |
| RULE-02 | Human approval for account/security changes | Keep | Head of Support |
| RULE-03 | P1 acknowledgement and on-call | Keep; also page on-call for every P1 that is escalated | Head of Support |
| RULE-04 ⚠️ | No autonomous reply on high-risk messages | Keep, but allow fixed, pre-approved holding templates | Legal |
| RULE-05 | VIP / Enterprise review | Keep, configurable per tenant | Head of Support |
| RULE-06 | No invented policies or commitments | Keep | Legal |
| RULE-07 ⚠️ | PII masking | Mask always (logs and LLM calls), DPA still required | CISO / Legal |
| RULE-08 | KB articles need approval | Keep | Knowledge Manager |
| RULE-09 ⚠️ | Transfer to a human | Transfer on the first explicit request | Head of Support |
| RULE-10 | Conversation retention | Keep 24 months, configurable per region | Legal |

---

## Part A – Open questions (P0-01)

### Q1 – Which CRM and billing systems are in scope for the first integration?

**Context:** the Customer agent reads profile, plan, orders and invoices through MCP servers (LLD §11); the action executor writes refunds, credits and plan changes through them. The MVP (P1-26) builds MCP servers with **mock adapters**.

**Options**
1. Mock adapters only until Phase 2, then real systems.
2. Pick the real systems now and build the mock adapters with the same data shapes.
3. Integrate real systems directly in Phase 1.

**Recommendation: option 2.** Name the real systems now so the mock adapters copy their data model, and switch to the real APIs in Phase 2 (P2-04). If you are starting fresh, use **Stripe** for billing and **HubSpot** for CRM: both have mature APIs, test modes and idempotency support. Otherwise, choose the systems that hold most Tier-1 ticket volume.

**Why:** it avoids rework when the real systems arrive, without blocking the MVP on access and credentials.

**Needed from you:** the names of the CRM, billing and order-management systems, and who can provide sandbox access.

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve · ☐ Change: CRM = ______, Billing = ______, Orders = ______ | Repo owner | 2026-12-25 |

### Q2 – Are approval thresholds per region or currency?

**Context:** RULE-01 is written in USD. Policies are evaluated in the policy engine (LLD §14.1), which can read the amount, currency and customer region.

**Options**
1. USD only; reject or escalate non-USD actions.
2. One USD base, converted at a daily exchange rate when the policy is evaluated.
3. Separate threshold tables per currency or region.

**Recommendation: option 2, with per-region overrides.** Thresholds stay in USD and amounts are converted with a daily rate (the rate and its date are stored with the decision, for audit). A region can override the table in policy config if Finance needs it, for example tighter limits in a new market.

**Why:** one set of numbers to govern, and still correct for any currency. Overrides cover exceptions without code changes.

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve · ☐ Change: ______ | Repo owner | 2026-12-25 |

### Q3 – Which categories are allowed in autopilot at GA?

**Context:** in autopilot the AI sends replies (and runs auto-approved actions) without an agent reviewing them (FR-RES-06). Co-pilot is the default.

**Recommendation:** at GA, allow autopilot only for these intents, and only once each one meets the entry gate below.

| Intent | Why it's low risk |
|---|---|
| `how_to / feature_question`, `how_to / setup_help` | Answer comes from public docs with citations |
| `orders / order_status` | Read-only lookup |
| `billing / invoice_request` | Sends an existing document |
| `account / password_reset` | Sends the standard self-service reset link; no account change |
| `billing / duplicate_charge` ≤ USD 50 | Auto-approved by RULE-01 and easy to verify |

**Entry gate per intent:** classification accuracy ≥ 95% for that intent on the eval set, **and** at least 2 weeks in co-pilot with ≥ 90% of drafts sent unchanged or with minor edits.

**Never in autopilot:** `security`, `legal`, any P1, VIP / Enterprise customers (RULE-05), and any ticket with a risk flag.

**Why:** these intents make up a large share of Tier-1 volume, and a mistake in them is cheap and easy to correct. The gate makes the expansion evidence-based rather than a date-based switch.

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve · ☐ Change: ______ | Repo owner | 2026-12-25 |

### Q4 – Which cloud is primary for production, and which are reference deployments? (also P0-04)

**Context:** the same architecture is deployed on AWS, Azure and GCP (HLD §15). One must be the production primary; the other two are reference deployments that prove the mapping.

**Recommendation: AWS as primary**, Azure and GCP as reference deployments in Phase 3 (P3-02, P3-03).

**Why:** AWS has a managed service for every component in the mapping table (EKS, RDS PostgreSQL, ElastiCache, S3, Secrets Manager, KMS), Claude is available through Amazon Bedrock, and it's the most common target for this kind of training material. **Choose differently if your organisation already has credits, landing zones or security approval on another cloud**; that matters more than any technical difference here.

**Needed from you:** which cloud accounts you actually have, and any company constraint.

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve AWS · ☐ Change: primary = ______ | Repo owner | 2026-12-25 |

### Q5 – What are the data residency requirements per customer segment?

**Context:** tenants have a `region` field (LLD §4.2) and RULE-10 allows per-region retention. Data residency affects where the database, vector store, object storage **and LLM inference** run.

**Recommendation**
- **MVP and Beta:** a single US region, with synthetic or non-EU data only.
- **Before onboarding EU/UK customers:** an EU region for that tenant's data store and an EU inference region for its LLM calls, with no cross-region replication of personal data.
- Record the residency per tenant and enforce it in config, not code.

**Why:** a second region costs real effort, so add it when the first EU customer requires it, but design for it now (the `region` field already exists).

**Needed from Legal:** which customer segments need EU residency, and whether any need country-level residency.

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve · ☐ Change: ______ | Repo owner | 2026-12-25 |

### Q6 – Self-hosted embeddings and reranker, or an API?

**Context:** retrieval needs dense and sparse embeddings plus a cross-encoder reranker (LLD §12). The HLD assumes BGE-M3 and a BGE reranker.

| Option | Pros | Cons |
|---|---|---|
| Self-host BGE-M3 + BGE reranker | Dense and sparse vectors from one model; data stays in your cluster; no per-call cost; same on every cloud | You run the model servers; GPU needed at higher volume |
| Embedding / rerank API | Nothing to operate; fast start | Sends ticket text to another provider; per-call cost; sparse vectors need a separate method |

**Recommendation: self-host**, running on CPU for the MVP (volume is low) and on GPU from Beta if latency requires it. Keep an API provider configured as a fallback behind the same interface (LLD §10.1 `embed` / `rerank`).

**Why:** it fits the cloud-agnostic principle (HLD AP-5), keeps customer text inside your environment (RULE-07, Q5), and gives hybrid retrieval from one model.

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve · ☐ Change: ______ | Repo owner | 2026-12-25 |

---

## Part B – Business rules (P0-02)

### RULE-01 ⚠️ – Refund and credit approval tiers

**Current rule:** refunds or credits ≤ USD 50 may run automatically; USD 50–500 needs Agent approval; above USD 500 needs Supervisor approval.

**Conflicts found**
- The boundaries overlap: "≤ 50" and "50–500" both include USD 50.
- The RBAC matrix (LLD §16.3) lets a **senior agent** approve high-risk decisions up to **USD 1,000**, but RULE-01 says everything above USD 500 needs a supervisor.

**Recommendation**

| Amount (USD equivalent, see Q2) | Approval |
|---|---|
| ≤ 50 | Automatic |
| > 50 and ≤ 500 | Agent |
| > 500 and ≤ 1,000 | Senior agent or supervisor |
| > 1,000 | Supervisor |

Keep the existing safeguards from LLD §14.1: at least a supervisor when a customer has had 3 or more refunds in 30 days, at least an agent for VIP / Enterprise customers (RULE-05), and co-pilot mode never runs actions automatically.

**Why:** exact boundaries remove ambiguity in the policy engine, and the senior-agent tier matches the RBAC matrix while keeping supervisors free for the larger amounts.

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve · ☐ Change tiers: ______ · ☐ Remove senior-agent tier (update LLD §16.3 instead) | Repo owner | 2026-12-25 |

### RULE-02 – Human approval for account deletion, ownership transfer and security changes

**Current rule:** any account deletion, ownership transfer or security-related change always needs human approval.

**Recommendation: keep.** One clarification: the protective action `force_logout_all_sessions` (PRD §4.6.1) may still run automatically when an account compromise is suspected, because it only reduces access. Everything that grants or moves access needs a human.

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve · ☐ Change: ______ | Repo owner | 2026-12-25 |

### RULE-03 – P1 acknowledgement and escalation

**Current rule:** P1 issues are acknowledged within 5 minutes and escalated to on-call if AI confidence is < 0.85.

**Recommendation: keep, and page on-call for every P1 that is escalated, whatever the confidence.** The 0.85 threshold then decides only whether the AI may keep working the case alongside the human. The per-severity confidence thresholds in LLD §8.3 stay as they are (P1 0.85, P2 0.75, P3 0.65, P4 0.60).

**Why:** a P1 is by definition urgent; a confident AI shouldn't delay a human seeing it.

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve · ☐ Keep as written · ☐ Change: ______ | Repo owner | 2026-12-25 |

### RULE-04 ⚠️ – High-risk messages are escalated and not answered autonomously

**Current rule:** messages mentioning legal action, regulators, a data breach, self-harm or threats are escalated immediately and the AI does not respond autonomously.

**Conflict found:** the design sends a **holding message** to the customer on escalation (PRD Journey C, FR-ESC-05, LLD §8.2), which could be read as an autonomous response.

**Recommendation: keep the rule, and allow only fixed, pre-approved holding templates**, one per risk type, reviewed by Legal (and, for self-harm, written with appropriate crisis-support wording). The AI picks the template but never writes free text in these cases.

**Why:** the customer gets an immediate, safe acknowledgement, and no generated text goes out on the highest-risk messages.

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve templates · ☐ No message at all until a human replies · ☐ Change: ______ | Repo owner | 2026-12-25 |

### RULE-05 – VIP / Enterprise tickets need agent review

**Current rule:** the AI may draft responses for VIP / Enterprise customers, but sending needs agent review (configurable).

**Recommendation: keep, configurable per tenant.** Also excluded from autopilot (Q3).

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve · ☐ Change: ______ | Repo owner | 2026-12-25 |

### RULE-06 – No invented policies, prices or commitments

**Current rule:** the AI must not invent policies, prices or commitments that are not in approved sources.

**Recommendation: keep.** Enforced by the commitment-check guardrail (LLD §15) and tested by the unanswerable RAG eval items.

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve · ☐ Change: ______ | Repo owner | 2026-12-25 |

### RULE-07 ⚠️ – PII masking

**Current rule:** customer PII is masked in logs and in data sent to external model providers **unless the processing is covered by a DPA**.

**Conflict found:** the LLD gateway (LLD §10.3) masks PII on **every** LLM call, with no DPA exception.

**Recommendation: always mask, in logs and in LLM calls, and still require a DPA with every model provider.** Fields the model genuinely needs (for example a first name for the greeting) are restored in the reply after the call, as LLD §10.3 already describes.

**Why:** masking costs little, and "always" is easier to audit than "only where there's no DPA".

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve "always mask" · ☐ Keep DPA exception (update LLD §10.3) | Repo owner | 2026-12-25 |

### RULE-08 – AI-generated KB articles need approval

**Current rule:** auto-generated knowledge articles must be approved by a Knowledge Manager before they are published to the customer-facing KB.

**Recommendation: keep.**

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve · ☐ Change: ______ | Repo owner | 2026-12-25 |

### RULE-09 ⚠️ – Transfer to a human

**Current rule:** if a customer asks for a human twice, the conversation is transferred.

**Conflict found:** the PRD says the **"Talk to a human" button transfers immediately** (FR-UI-14, US-07) and the BRD's transparency requirement says customers "can ask for a human" (BRD §16).

**Recommendation: transfer on the first explicit request**, by button or by message ("I want to talk to a person"). The AI may ask once whether it can help only when the request is ambiguous, for example "this is useless".

**Why:** it matches the button behaviour and the transparency promise, and avoids frustrating customers who already asked.

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve "first request" · ☐ Keep "twice" (button still immediate) · ☐ Change: ______ | Repo owner | 2026-12-25 |

### RULE-10 – Conversation retention

**Current rule:** conversation data is retained for 24 months (configurable per region), then anonymised.

**Recommendation: keep**, with the per-region value set when Q5 is decided.

| Decision | Decided by | Date |
|---|---|---|
| ☑ Approve · ☐ Change: ______ months | Repo owner | 2026-12-25 |

---

## Follow-up (completed 2026-12-25)

1. Update BRD §8 (rules), PRD §12 (mark questions answered) and any LLD sections affected (§14.1 policy example, §16.3 RBAC, §10.3 masking, §8.3 thresholds).
2. Record each decision in the tracker's Decisions Log (`docs/05-PHASE-TRACKER.md` §10).
3. Mark P0-01, P0-02 and, if Q4 is decided, P0-04 as done.
