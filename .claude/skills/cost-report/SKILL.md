---
name: cost-report
description: Report Claude Code token usage and cost for this project.
disable-model-invocation: true
---

1. If `scripts/claude_usage/report.py` exists, run it and show its table.
2. Otherwise tell the user the usage script is not written yet (see `scripts/claude_usage/README.md`) and that the built-in `/cost` command shows the current session's spend.
3. Add tips that apply: long sessions → `/clear` or `/compact`; heavy searching → Explore; long logs → log-triage.
