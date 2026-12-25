# ACSRP – Autonomous Customer Support & Resolution Platform

A multi-agent AI support platform that does Understand → Investigate → Retrieve → Decide → Act → Escalate → Remember.

Status: **Phase 0 – Discovery & Foundations.** See [docs/05-PHASE-TRACKER.md](docs/05-PHASE-TRACKER.md).

## Documents

| Document | Purpose |
|---|---|
| [BRD](docs/01-BRD.md) | Business requirements |
| [PRD](docs/02-PRD.md) | Product requirements |
| [HLD](docs/03-HLD.md) | High-level design |
| [LLD](docs/04-LLD.md) | Low-level design |
| [Tracker](docs/05-PHASE-TRACKER.md) | Phases, tasks, milestones |

## Repository layout (LLD §2)

```
apps/web/        Next.js support dashboard + embeddable chat widget
apps/api/        FastAPI backend: API, LangGraph agents, RAG, policy engine, workers
mcp-servers/     MCP tool servers (crm, billing, orders, diagnostics, tickets)
infra/           Dockerfiles, docker compose, Helm chart, Terraform (aws, azure, gcp)
evals/datasets/  Gold evaluation datasets
docs/            BRD, PRD, HLD, LLD, tracker
```

## Getting started

Build, test and local-stack commands will be added in tasks P0-07 and P0-08.
