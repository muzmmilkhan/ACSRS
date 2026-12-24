---
name: plan
description: Create an implementation plan for an ACSRP task using the planner agent.
argument-hint: <task or requirement IDs>
disable-model-invocation: true
---

Plan this task: $ARGUMENTS

1. Delegate to the **planner** subagent with the task text and any requirement IDs mentioned.
2. Show the user the plan it returns, unchanged in substance. Put open questions first, batched into one list.
3. Do not start implementing. Wait for the user to approve, then they run `/implement`.
