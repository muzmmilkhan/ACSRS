---
paths:
  - "docs/**"
---

# Rules when editing the docs

- Keep requirement IDs stable (`BR-`, `FR-`, `NFR-`, `RULE-`, `ADR-`). Never renumber them. Add new IDs at the end of their group.
- When a requirement changes, update every layer that references it (BRD → PRD → HLD → LLD) and the traceability matrix in `docs/04-LLD.md` §28.
- Keep the four documents consistent: stack, model IDs, thresholds (RULE-01), limits (LLD §8.3) and the multi-cloud table (HLD §15) must match across files.
- Use Mermaid for diagrams and Markdown tables for structured data. Do not use images.
- Bump the version and add a revision-history row when a document's content changes materially.
- Make targeted edits; do not rewrite whole documents.
- Mark figures that are estimates (costs, ROI) as placeholders.
