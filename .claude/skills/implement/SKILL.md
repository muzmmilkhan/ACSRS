---
name: implement
description: Implement an approved ACSRP plan using the implementer agent.
argument-hint: <plan reference or step numbers>
disable-model-invocation: true
---

Implement: $ARGUMENTS

1. Make sure an approved plan exists in this conversation (from `/plan`). If none exists, ask the user to run `/plan` first.
2. Delegate to the **implementer** subagent. Pass the approved plan (or the selected steps) verbatim.
3. If it reports remaining work because it hit its budget, tell the user and suggest the next slice. Do not silently continue.
4. Report files changed, the commands run and their results (quote failures), and anything left undone.
5. Suggest `/review` as the next step. Do not commit.
