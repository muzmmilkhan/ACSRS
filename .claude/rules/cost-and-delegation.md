# Cost and delegation

## Session hygiene
- Finish one task before starting another; keep a session to one topic. Use `/clear` between unrelated tasks.
- Do not edit CLAUDE.md, `.claude/rules/`, agents, skills or settings during a working session; changing them invalidates the prompt cache. Make config changes in a dedicated session.
- Batch clarifying questions into one ask.

## Workflow
- `/plan` → `/implement` → `/review`. Use `/consult-opus` for one hard design question. Use `/cost-report` to check spend.
- Commit only after `/review` and green checks.

## Delegation
- Search and lookups across the large docs or the codebase: the built-in **Explore** agent. Grep `^## ` headings first.
- Long logs, test output or stack traces: **log-triage**. It returns only the relevant lines and a diagnosis.
- A design question that needs deeper reasoning: **opus-consultant**. Ask one question at a time.
- Do small lookups (a handful of tool calls) inline instead of delegating.

## Per-run tool-call budgets (guidelines)

| Agent | Max tool calls |
|---|---|
| Explore | 10 |
| log-triage | 10 |
| opus-consultant | 10 |
| code-reviewer | 30 |
| planner | 40 |
| architect | 40 |
| implementer | 120 |

Exceeding a budget means the task should be split. It is not a failure.
