---
name: consult-opus
description: Ask the opus-consultant agent one hard ACSRP design question.
argument-hint: <one question>
disable-model-invocation: true
---

Question: $ARGUMENTS

1. If it contains more than one question, ask the user which one to send first. The consultant answers one question per run.
2. Delegate to the **opus-consultant** subagent with the question and any relevant doc sections or requirement IDs already known.
3. Relay its recommendation, reasons, trade-offs and needed doc changes. Do not edit docs unless the user asks.
