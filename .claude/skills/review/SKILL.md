---
name: review
description: Review the current changes against the ACSRP design docs using the code-reviewer agent.
argument-hint: "[files or scope]"
disable-model-invocation: true
---

Review scope: $ARGUMENTS (if empty: all uncommitted changes, or the files changed in this session if the folder is not a git repository).

1. Collect the list of changed files.
2. Delegate to the **code-reviewer** subagent with that list and the scope.
3. Present its findings ranked by severity. Do not apply fixes unless the user asks.
4. If there are no blocking findings and checks are green, say the change is ready to commit. Do not commit unless the user asks.
