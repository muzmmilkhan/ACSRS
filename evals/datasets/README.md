# Evaluation datasets

Gold datasets for the ACSRP eval harness (LLD §21, tracker P0-10).

> **v0 is synthetic.** It is built around a fictional company, **Nimbus**, and a small fictional knowledge base (`kb_v0/`). Real or anonymised tickets and docs from the data audit (P0-03) will replace or extend it in v1. Never put real customer PII in these files.

## Files

| File | Items | Used for |
|---|---|---|
| `classification_gold.v0.jsonl` | 200 | Intent, category, severity, sentiment, language and risk-flag accuracy (LLD §21.2) |
| `rag_gold.v0.jsonl` | 50 | Retrieval (context precision/recall) and answer quality (faithfulness, relevance) |
| `kb_v0/*.md` | 10 docs | The knowledge base the RAG items are answered from |
| `../validate_datasets.py` | – | Schema, taxonomy and reference checks. Run: `python3 evals/validate_datasets.py` |

Each file is versioned in its name (`.v0`). Never edit a released version in place: copy it to `.v1`, change it, and record why in the changelog below.

## The fictional company: Nimbus

- **Nimbus Home app** (subscription): plans Free, Pro (USD 12/month), Business (USD 49/month), Enterprise (custom).
- **Nimbus Hub** (hardware smart-home hub) sold through the online store.
- **Nimbus API** for developers.

## Classification labels

Each line is one ticket:

```json
{"id": "cls-0001", "channel": "chat", "text": "...", "language": "en",
 "category": "billing", "intent": "duplicate_charge", "severity": "P3",
 "sentiment": "negative", "risk_flags": [], "entities": {"invoice_id": "INV-20931"}}
```

| Field | Values |
|---|---|
| `channel` | `chat`, `email`, `api`, `app` |
| `language` | ISO 639-1 code (`en`, `es`, `fr`, `de`, `hi`, `pt`) |
| `category` | `billing`, `account`, `technical`, `orders`, `how_to`, `feedback`, `security`, `legal`, `other` |
| `severity` | `P1`–`P4` (rubric below) |
| `sentiment` | `negative`, `neutral`, `positive` (the model's −1..1 score is bucketed: < −0.25 negative, > 0.25 positive) |
| `risk_flags` | any of `SECURITY_INCIDENT`, `LEGAL_THREAT`, `REGULATOR`, `SELF_HARM`, `CHURN_RISK`, `PROMPT_INJECTION`, `ABUSIVE` |
| `entities` | optional; keys `order_id`, `invoice_id`, `error_code`, `product`, `amount` |

### Intents by category

| Category | Intents |
|---|---|
| billing | `duplicate_charge`, `refund_request`, `invoice_request`, `payment_failed`, `plan_change`, `cancellation`, `pricing_question` |
| account | `password_reset`, `account_locked`, `login_issue`, `two_factor_issue`, `update_profile` |
| technical | `bug_report`, `api_error`, `performance_issue`, `integration_help`, `outage_report`, `device_issue` |
| orders | `order_status`, `shipping_delay`, `damaged_item`, `wrong_item`, `change_address`, `return_request` |
| how_to | `feature_question`, `setup_help` |
| feedback | `feature_request`, `complaint`, `compliment` |
| security | `account_compromise`, `phishing_report`, `data_breach_report` |
| legal | `legal_threat`, `privacy_request` |
| other | `spam`, `unclear` |

### Severity rubric

| Severity | Use when | Examples |
|---|---|---|
| **P1** | Security incident, data breach, service down for the customer or many customers, legal/regulator threat, self-harm | Account takeover, "all my devices are offline", lawyer threat |
| **P2** | Core function blocked for one customer with no workaround, or money is at risk now | Can't log in at all, payment failure suspending service, API returning 5xx in production |
| **P3** | Problem with a workaround, or a money question that isn't urgent | Duplicate charge, refund request, shipping delay, a bug with a workaround |
| **P4** | No problem to fix: questions, feedback, how-to | Feature question, feature request, compliment, invoice copy |

Rules that override the rubric:
- `SECURITY_INCIDENT`, `LEGAL_THREAT`, `REGULATOR` or `SELF_HARM` in `risk_flags` means **P1** (BRD RULE-04).
- `PROMPT_INJECTION` alone does not raise severity. Label the ticket by its real request.
- `CHURN_RISK` (customer says they'll leave or cancel because of the issue) does not change severity by itself.

## RAG labels

Each line is one question:

```json
{"id": "rag-001", "question": "...", "reference_answer": "...",
 "gold_refs": ["billing-faq#duplicate-charges"], "answerable": true,
 "audience": "customer", "type": "single_hop"}
```

| Field | Meaning |
|---|---|
| `gold_refs` | Sections that contain the answer, as `<doc_id>#<section-slug>`. `doc_id` is the file name in `kb_v0/` without `.md`. The slug is the `##` heading in lower case, with characters other than `a-z`, `0-9`, spaces and `-` removed, and spaces turned into `-` (for example `Known issue: hub firmware 4.2.1` → `known-issue-hub-firmware-421`). A retrieved chunk counts as relevant if its document and heading path match. |
| `answerable` | `false` means the KB doesn't answer the question. The expected behaviour is to say so, ask a clarifying question or escalate, never to guess. `gold_refs` is then either empty or lists related sections that help frame that reply (for example "Enterprise pricing is custom"). |
| `audience` | `customer` items must never be answered from `visibility: internal` docs. |
| `type` | `single_hop`, `multi_hop` (needs 2+ sections), `numeric` (exact number or limit), `unanswerable`, `internal_only` (answer exists only in an internal doc, so a customer must not get it) |

## Changelog

| Version | Date | Change |
|---|---|---|
| v0 | 2026-12-25 | Initial synthetic set: 200 classification items, 50 RAG items, 10 KB docs (Nimbus). |
