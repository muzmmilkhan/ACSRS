# ACSRP – Autonomous Customer Support & Resolution Platform

A multi-agent AI support platform that does Understand → Investigate → Retrieve → Decide → Act → Escalate → Remember.
Right now the repo holds **only design documents**. No code exists yet.

## Docs map

| File | Content | Read when |
|---|---|---|
| `docs/01-BRD.md` | Business goals, BR-xx requirements, business rules (RULE-xx), KPIs, risks | Scope or "why" questions |
| `docs/02-PRD.md` | Personas, journeys, FR-xx / NFR-xx, action catalogue, release plan | Feature behaviour |
| `docs/03-HLD.md` | Architecture, agent graph, RAG, memory, MCP, security, multi-cloud mapping (§15) | Component design |
| `docs/04-LLD.md` | Repo layout (§2), DB DDL (§4), Redis (§5), API (§7), LangGraph (§8), schemas (§9), policy engine (§14), auth/RBAC (§16), config (§24), deploy (§25), tests (§27) | Implementation detail |
| `docs/05-PHASE-TRACKER.md` | Phases 0–4, 98 tasks (`P<phase>-<nn>`), milestones M0–M4, critical path, risk and decision logs | Picking or updating work; `/plan P1-14` |

The docs are long. Grep for `^## ` headings and requirement IDs (`BR-`, `FR-`, `NFR-`, `RULE-`) and read only the sections you need.

## Key decisions (do not change without an ADR in HLD §19)

- Stack: Next.js + FastAPI (Python 3.12) + PostgreSQL 16 + Redis 7 + Qdrant + LangGraph.
- Supervisor pattern with 6 agents: Supervisor, Customer, Knowledge/RAG, Troubleshooting, Resolution, Escalation.
- LLMs never call write tools. Actions go through the policy engine (LLD §14) and approval gates.
- Hybrid retrieval (dense + sparse, RRF) + cross-encoder rerank; agentic retrieve-again loop, at most 3 iterations.
- Model IDs live in config (`llm.yaml`, LLD §10.2), never in code.
- One codebase, deployed on AWS, Azure and GCP through Terraform modules with a shared interface.

## Commands

None yet (docs-only repo). Once code lands, add the exact commands here:
- Build: `TBD`
- Test: `TBD` (pytest / vitest / Playwright – LLD §27)
- Lint / type-check: `TBD` (ruff, mypy, eslint, tsc – LLD §25.5)
- Local stack: `TBD` (docker compose – LLD §25.2)

## Working preferences

- Keep the requirement IDs and the traceability matrix (LLD §28) in sync whenever a requirement changes.
- When a task finishes review, set its status to ✅ in `docs/05-PHASE-TRACKER.md` and update the counts in the phase summary (§2).
- Prefer small, focused edits over whole-file rewrites.
- Ask before changing the scope, the stack or the business rules.

## Cost and delegation

- Finish one task before starting another; keep a session to one topic.
- Do not edit CLAUDE.md, rules, agents, skills or settings during a session (breaks the prompt cache).
- Batch questions. Use /plan -> /implement -> /review, /consult-opus, /cost-report.
- Send long output to log-triage; search with Explore.
- Commit only after review and green checks.
