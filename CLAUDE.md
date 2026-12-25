# ACSRP – Autonomous Customer Support & Resolution Platform

A multi-agent AI support platform that does Understand → Investigate → Retrieve → Decide → Act → Escalate → Remember.
Status: Phase 0. The repo holds the design documents, the monorepo scaffold (LLD §2), CI and the local Docker stack. Application code starts in Phase 1 (see the tracker).

## Docs map

| File | Content | Read when |
|---|---|---|
| `docs/01-BRD.md` | Business goals, BR-xx requirements, business rules (RULE-xx), KPIs, risks | Scope or "why" questions |
| `docs/02-PRD.md` | Personas, journeys, FR-xx / NFR-xx, action catalogue, release plan | Feature behaviour |
| `docs/03-HLD.md` | Architecture, agent graph, RAG, memory, MCP, security, multi-cloud mapping (§15) | Component design |
| `docs/04-LLD.md` | Repo layout (§2), DB DDL (§4), Redis (§5), API (§7), LangGraph (§8), schemas (§9), policy engine (§14), auth/RBAC (§16), config (§24), deploy (§25), tests (§27) | Implementation detail |
| `docs/05-PHASE-TRACKER.md` | Phases 0–4, 98 tasks (`P<phase>-<nn>`), milestones M0–M4, critical path, risk and decision logs | Picking or updating work; `/plan P1-14` |
| `docs/06-PHASE0-DECISIONS.md` | Decision sheet for open questions Q1–Q6 and business rules RULE-01–10, with recommendations | Settling P0-01/P0-02/P0-04 |

The docs are long. Grep for `^## ` headings and requirement IDs (`BR-`, `FR-`, `NFR-`, `RULE-`) and read only the sections you need.

## Key decisions (do not change without an ADR in HLD §19)

- Stack: Next.js + FastAPI (Python 3.13) + PostgreSQL 16 + Redis 7 + Qdrant + LangGraph.
- Supervisor pattern with 6 agents: Supervisor, Customer, Knowledge/RAG, Troubleshooting, Resolution, Escalation.
- LLMs never call write tools. Actions go through the policy engine (LLD §14) and approval gates.
- Hybrid retrieval (dense + sparse, RRF) + cross-encoder rerank; agentic retrieve-again loop, at most 3 iterations.
- Model IDs live in config (`llm.yaml`, LLD §10.2), never in code.
- One codebase, deployed on AWS, Azure and GCP through Terraform modules with a shared interface. AWS is the primary production cloud (Q4).
- Phase 0 decisions (open questions, business rules): `docs/06-PHASE0-DECISIONS.md`.

## Commands

Run each block from the folder shown. CI (`.github/workflows/ci.yml`) runs the same API and web checks.

**API** (`apps/api`, uv, Python 3.13)
- Install: `uv sync`
- Lint: `uv run ruff check .` (auto-fix: `--fix`) · Format: `uv run ruff format .` (CI: `--check`)
- Type-check: `uv run mypy`
- Unit tests: `uv run pytest -m "not integration"` · Single test: `uv run pytest tests/test_smoke.py::test_package_has_version`
- Integration tests (need the local stack): `uv run pytest -m integration`
- Eval datasets (from repo root): `python3 evals/validate_datasets.py`

**Web** (`apps/web`, npm)
- Install: `npm ci`
- Lint: `npm run lint` · Type-check: `npm run typecheck` · Tests: `npm test`

**Local stack** (`infra/compose`; see its README for ports and connection strings)
- First time: `cp .env.example .env`, then set real Langfuse secrets
- Start core (Postgres, Redis, Qdrant, OTel): `docker compose up -d`
- Add Langfuse (UI on http://localhost:3001): `docker compose --profile observability up -d`
- Status: `docker compose ps -a` · Stop: `docker compose down` · Wipe data: `docker compose down -v`

**Build:** none yet. Docker images and the Next.js build come with P1-01 and P1-32.

**Lock files:** `apps/api/uv.lock` and `apps/web/package-lock.json` must resolve from public PyPI / registry.npmjs.org, because CI runs on GitHub. After any dependency change, regenerate them against the public registries, not internal mirrors.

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
