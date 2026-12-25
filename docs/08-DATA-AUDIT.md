# Data Audit – Docs and Historical Tickets (P0-03)

| Field | Value |
|---|---|
| Document ID | ACSRP-DATA-001 |
| Version | 1.0 |
| Date | 2026-12-25 |
| Refs | BRD §10 assumption 2, BR-05/06, BR-24, RULE-07, RULE-10; LLD §6, §12, §13.3, §21.1; tracker P0-03, P0-10 |
| Status | Method and tooling done. **No real data is available yet**, so the audit has only been run on the synthetic eval data (§6). Running it on real data is a follow-up (§7). |

## 1. Purpose

Before Phase 1 builds ingestion and RAG, find out whether the documentation and the historical tickets are fit to use:

- for the **knowledge base** (LLD §12: docs, runbooks, resolved tickets);
- for **gold eval sets v1** (LLD §21.1), which replace the synthetic v0 sets;
- for **sizing** (ticket volume, seasonal peak for BR-29, language mix for BR-04).

It also checks that the data can be handled lawfully: PII, retention and residency (RULE-07, RULE-10, Q5).

## 2. Data handling rules

1. Raw exports stay in the secure environment of the system that owns them (help desk, CRM). They are **never** committed to this repo or pasted into an LLM chat.
2. The audit script prints **counts, rates and label names only**: no ticket text, subjects, customer IDs or document content. Its report can be shared and committed.
3. Only exports from the approved region are used (US for MVP/Beta, decision Q5). No EU/UK customer data until the EU cell exists.
4. Anything that goes into eval sets or the dev KB must first be anonymised (§5) and reviewed by a second person.
5. Exports are deleted when the audit is done, or kept no longer than the tenant's retention period (RULE-10).

## 3. Sources to inventory

Fill in one row per source before running the script.

| Source | Owner | System / format | Size | Period | Visibility | Region | Access granted |
|---|---|---|---|---|---|---|---|
| Product documentation | Product / Docs | e.g. Markdown in Git, Confluence, website | | | public | | ☐ |
| FAQs / help centre | Support Ops | e.g. Zendesk Guide export | | | public | | ☐ |
| Internal runbooks and macros | Support Ops | e.g. Confluence, help-desk macros | | | internal | | ☐ |
| Policies (refunds, SLAs, security) | Finance, Legal | PDF / wiki | | | internal | | ☐ |
| Historical tickets (12 months) | Support Ops | help-desk export (JSONL/CSV) | | | internal | | ☐ |
| Known bugs / incidents | Engineering | Jira / status page | | | internal | | ☐ |

## 4. What is measured

The script is [scripts/data_audit/audit.py](../scripts/data_audit/audit.py) (standard library only).

### 4.1 Tickets

```bash
python3 scripts/data_audit/audit.py tickets export.jsonl \
  --map created_at=opened_at --map text=description --map intent=reason \
  --org-domain example.com --out audit/tickets-report.md --json audit/tickets-report.json
```

Columns are mapped to canonical fields with `--map canonical=source`. The canonical fields are `id`, `created_at`, `channel`, `subject`, `text`, `category`, `intent`, `severity`, `language`, `status`, `resolution`, `resolution_type`, `customer_id` and `csat`.

| Area | Metrics | Why it matters |
|---|---|---|
| Volume and coverage | rows, date range, months with tickets in the last 12, monthly volume, peak/median month | BRD §10 assumes 12 months; BR-29 sizing (5× peak) |
| Completeness | % filled per canonical field | what we can train, evaluate and index on |
| Labels | channel, category, intent, severity, language, status, resolution type; intent labels outside the taxonomy | gold-set labelling effort; mapping to the intent taxonomy in `evals/validate_datasets.py` |
| Quality | text length, empty text, resolution present, CSAT, duplicates (same customer and text within 10 min, FR-INT-05) | RAG over resolved tickets needs resolutions |
| PII | rows with email, phone, card (Luhn), IBAN, IP | anonymisation effort (RULE-07) |

### 4.2 Documentation

```bash
python3 scripts/data_audit/audit.py docs path/to/docs --org-domain example.com --out audit/docs-report.md
```

| Area | Metrics | Why it matters |
|---|---|---|
| Inventory | files, types, front matter, tokens, very long docs | ingestion and chunking (LLD §12.1) |
| Metadata | `visibility`, `updated_at`, `title`, `product` | the retriever filters customer-facing answers on `visibility = public` (LLD §6.2) |
| Freshness | updated < 6, 6–12, > 12 months | stale docs produce wrong answers |
| Quality | duplicate content and titles, docs without headings, broken relative links | conflicting or unchunkable sources |
| PII | docs with personal data, public docs with PII | public docs must have none |

`--org-domain` stops the company's own role addresses (`support@`, `privacy@`) from counting as PII.

## 5. Readiness criteria

The script exits with 1 if any check fails. A source is ready when all its checks pass, or when the gap has an owner and a plan.

| Check | Threshold | If it fails |
|---|---|---|
| Rows readable | 0 unparseable rows | fix the export |
| 12 months of history | 12 of the last 12 months have tickets | use what exists; record the gap; plan sizing on a shorter window |
| Required fields | `created_at`, `channel`, `text` ≥ 95% filled | re-export with the missing columns |
| Intent labels | ≥ 80% map to the taxonomy | build a label mapping, or relabel a stratified sample for eval v1 |
| Resolutions | ≥ 70% of tickets have a resolution | index only resolved tickets with resolutions; ask agents to fill closure notes |
| No PII | 0 rows with detectable PII | anonymise (replace names, emails, phones, card/bank numbers, addresses and IDs with typed tokens, the same scheme as LLD §10.3) and re-run |
| Docs: visibility | every doc has `public` or `internal` | default to `internal` until an owner marks it |
| Docs: freshness | `updated_at` on ≥ 90% | ask owners to date and review docs |
| Docs: duplicates | 0 exact duplicates | keep one canonical copy |
| Docs: PII | 0 public docs with PII | remove or move to internal |
| Docs: links | 0 broken relative links | fix before ingestion |

The detectors are regular expressions. They miss names and street addresses and can flag numbers that look like phones, so a person still spot-checks a sample of at least 50 records before anything leaves the secure environment.

## 6. Results on the synthetic data (baseline)

Run on 2026-12-25 against the P0-10 data. These results test the tool; they say nothing about real data.

**Tickets** (`evals/datasets/classification_gold.v0.jsonl`, 200 rows):

| Check | Result | Note |
|---|---|---|
| Rows readable | ✅ 200 rows | |
| 12 months of history | ❌ 0/12 | gold items have no dates |
| Required fields | ❌ `created_at` 0% | as above |
| Intent labels | ✅ 100% in taxonomy | |
| Resolutions | ❌ 0% | gold items are first messages only |
| No PII | ❌ 2 rows (email) | synthetic addresses on `example.com`; acceptable in a synthetic set, not in real data |

Language mix: en 87.5%, es 3%, fr 3% (plus de, hi, pt). Median text length 71 characters.

**Docs** (`evals/datasets/kb_v0`, 10 files, `--org-domain nimbus.example`): all checks pass. 9 public and 1 internal; every doc has front matter and was updated within 6 months; about 3,350 tokens in total.

## 7. Follow-ups

| # | Action | Owner | When |
|---|---|---|---|
| 1 | Name the help desk and doc systems, get read-only exports for one tenant (US) | Support Ops | before P1-21 (ticket indexing) |
| 2 | Fill in §3 and run both audits in the secure environment; commit only the reports | AI | with #1 |
| 3 | Anonymise and sample tickets into eval sets v1 (`*.v1.jsonl`), keeping v0 | AI / QA | before P1-41 (eval gate) |
| 4 | Agree a label mapping from help-desk categories to the intent taxonomy | Support Ops + AI | with #3 |
| 5 | Re-check the volume assumptions in NFR-04 and BR-29 against the monthly figures | PLAT | with #2 |

Until #1 is done, development and evals use the synthetic Nimbus data, which matches the decisions log entry for P0-10 and decision Q5.
