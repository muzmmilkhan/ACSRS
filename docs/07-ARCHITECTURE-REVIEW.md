# Architecture Review – Phase 0 Sign-off (P0-05)

| Field | Value |
|---|---|
| Document ID | ACSRP-REV-001 |
| Date | 2026-12-25 |
| Scope | BRD v1.1, PRD v1.1, HLD v1.1, LLD v1.1, decision sheet ACSRP-DEC-001, and the files already built (`infra/compose`, `.github/workflows/ci.yml`, `apps/api/pyproject.toml`) |
| Method | Two independent read-only reviews: (A) requirements traceability and decision consistency, (B) internal design consistency. Blockers spot-checked against the text. |
| Verdict | **Signed off 2026-12-25.** All 29 review findings fixed (see Fix log). Verification pass: all 24 findings (2 blockers, 14 major, 8 minor) fixed. |

**Severity:** **Blocker** = would break the implementation, security or an approved rule; fix before sign-off. **Major** = fix before Phase 1 starts. **Minor** = fix when the section is next touched.

**Status:** ⬜ Open · ✅ Fixed · ➖ Dismissed

## Blockers

| ID | Finding | Where | Suggested fix | Status |
|---|---|---|---|---|
| AR-01 | Row-level security is enabled only on `tickets`; 11 tenant tables (`agent_runs`, `agent_steps`, `proposed_actions`, `approval_requests`, `action_executions`, `escalations`, `ticket_summaries`, `kb_documents`, `kb_chunks`, `feedback`, `eval_runs`) have no `tenant_id` | LLD §4.2–4.3; HLD §12 promises RLS | Add `tenant_id NOT NULL` to every tenant table; enable RLS on all of them, including `messages`, `memory_*`, `audit_log` | ✅ |
| AR-02 | The approval node writes approval rows **before** `interrupt()`. LangGraph re-runs the node on resume, so the rows are written again and break `action_id UNIQUE` | LLD §8.4 | Make `create_requests` idempotent (upsert on `action_id`) or move it to a separate node before the interrupt | ✅ |
| AR-03 | One interrupt waits for several approvals, but each `POST /approvals/{id}/decision` resumes the graph. `ApprovalDecision`, `ActionResult`, `MemoryRecall`, `HandoverPackage` are used but not defined | LLD §8.4, §9 | Resume only when all of a run's approvals are decided (or one approval per interrupt); define the four models | ✅ |
| AR-04 | Per-ticket run lock expires after 120 s but a run may take 300 s, so a second run can start mid-run | LLD §5 vs §18.1 | Renew the lock with a heartbeat, or set the TTL above the task timeout | ✅ |
| AR-05 | PRD still has the old refund tiers (`≤$50 Auto; ≤$500 Agent; >$500 Supervisor`), and US-03 says "$50–$500 creates a pending approval" (USD 50 should be automatic) | PRD §4.6.1, §10 US-03 | Use the four RULE-01 tiers; US-03 "> $50 and ≤ $500"; add tests at exactly $50 and in the $500–$1,000 band | ✅ |
| AR-06 | The senior-agent shortcut lets a senior agent approve **any** `require_supervisor` action up to USD 1,000, including supervisor-only cases (3+ refunds in 30 days, `delete_account`). The check also crashes or passes when `amount_usd` is NULL | LLD §14.1 note, §16.4 | Allow the senior tier only when the supervisor requirement comes from the amount rule and 500 < amount ≤ 1,000; refuse when the amount is missing | ✅ |

## Major

| ID | Finding | Where | Suggested fix | Status |
|---|---|---|---|---|
| AR-07 | `route_after_resolution`, `route_after_approval`, `route_after_output_guard` are not defined; `regenerate → resolution` can loop forever; `s["step_count"]` raises KeyError on the first pass | LLD §8.2–8.3 | Define the three functions; add a `regenerate_count` cap; initialise state or use `.get()` | ✅ |
| AR-08 | Policy rules read `params.amount_usd`, but `amount_usd` is a column on `proposed_actions`, not a param; `ProposedAction` has no amount/currency | LLD §4.2, §9, §14.1 | Expose `action.amount_usd` in the policy context; add `amount`/`currency` to the schema | ✅ |
| AR-09 | `execute()` doesn't require status `approved`, never reclaims an action stuck in `executing`, ignores `edited_params`, and uses undefined `spec`/`e` | LLD §14.3 | Require `approved`; add a reclaim timeout; execute with edited params; fix the code | ✅ |
| AR-10 | `policies.id TEXT PRIMARY KEY` can't hold several versions or tenants | LLD §4.2 | `PRIMARY KEY (tenant_id, id, version)` | ✅ |
| AR-11 | Action names differ between the PRD catalogue and the MCP tools (`force_logout_all_sessions`/`force_logout_all`, `change_subscription_plan`/`change_plan`, `create_bug_report`/`create_bug`); 6 catalogue actions have no tool | PRD §4.6.1 vs LLD §11.1 | Align names; add the tools or mark the actions out of scope | ✅ |
| AR-12 | `identity` MCP server missing from the repo layout, HLD and compose; allow-list prefixes (`internal.`, `memory.`, `kb.`, …) match no server; HLD uses different tool names | LLD §2, §11.1–11.2; HLD §4, §5.2 | Add `mcp-servers/identity`; list in-process tools in a tool registry; use one set of names | ✅ |
| AR-13 | RBAC matrix lacks permissions used by endpoints: `approvals:read`, `agent_runs:create`, `memory:read`, `feedback:create`; `service` can't create runs | LLD §7.2 vs §16.3 | Add the rows | ✅ |
| AR-14 | Model tier conflict: HLD puts "Supervisor planning" on the frontier model; LLD routes `route` to the mid-tier model | HLD §5.4 vs LLD §10.2 | Pick one (decision needed) | ✅ |
| AR-15 | `EscalationDecision.holding_message: str` is generated text; RULE-04 allows only fixed templates | LLD §9 | Replace with `holding_template_id` (one per risk type), rendered in `respond` | ✅ |
| AR-16 | The automatic protective logout (RULE-02, Journey C) can't run: hard flags go straight to escalation, and co-pilot mode turns auto-approvals into agent approvals | LLD §8.2, §14.2 | Add an exempt protective-action step on the escalation path | ✅ |
| AR-17 | Approved autopilot scope (Q3) and VIP review (RULE-05) have no design: nothing stops autopilot outside the 6 intents or for P1/VIP/risk-flagged tickets | LLD §8, §14 | Autopilot allow-list + entry-gate config; send check in `respond_node` | ✅ |
| AR-18 | First-request human transfer (RULE-09, BR-17) has no route or widget endpoint; §28 maps BR-17 wrongly | LLD §7.2, §8.3, §28 | `HUMAN_REQUESTED` hard flag; widget handoff endpoint; fix the matrix row | ✅ |
| AR-19 | Data residency (Q5) isn't designed: no per-tenant routing of stores or LLM inference; DR "warm standby in a secondary region" ignores the no-cross-region rule; BRD §16 says EU/US storage while the MVP is US-only | HLD §14, §17; LLD §4.2, §24; BRD §16 | Add a residency section; per-tenant store and inference routing; region-aware DR | ✅ |
| AR-20 | "Always mask" (RULE-07) is weaker in two places: PRD says "masked for the LLM unless needed"; LLD masks only emails, phones and cards | PRD FR-CUS-05; LLD §10.3 | "Always masked; needed fields restored after the call"; add names, addresses, account IDs | ✅ |
| AR-21 | Roadmap conflicts: Beta exit needs ≥ 30% autonomous resolution but autopilot starts at GA; BR-04 wants 5 languages in Phase 2, roadmaps say Phase 4 / v1.x | BRD §15, BR-04; PRD §9 | Align (decision needed) | ✅ |
| AR-22 | Quality targets differ: classification "≥ 92%" (BRD) vs "macro-F1 ≥ 0.90" (LLD); hallucination < 2% (BRD) vs faithfulness ≥ 0.95 (NFR-10) | BRD §4, §9; PRD NFR-10; LLD §21.2 | One metric and number for each, defined the same everywhere (decision needed) | ✅ |
| AR-23 | Retention (RULE-10) has no job; erasure (BR-24, NFR-08) covers only memory, not tickets, messages, attachments or vectors; no consent or subject-access design | LLD §13.2, §18 | Retention/anonymisation job; full data-subject erasure and access workflow | ✅ |
| AR-24 | CHECKs on `tickets.status` (§3.3 states), `tickets.queue`, `escalations.queue`/`priority`; `required_role` CHECK added with AR-06 | LLD §4.2 |
| AR-25 | One name each: `resume_agent`, `approval.pending`; `system` queue in §5 and the compose sketch; §25.2 and §25.5 marked as targets and point to the real files | LLD §5, §19, §25.2, §25.5 |
| AR-26 | Matrix rows for BR-01, BR-04, BR-14, BR-24, BR-26, BR-29, BR-30 | LLD §28 |
| AR-27 | FR-ESC-06 is P0 with re-paging; `sla_monitor` handles the 5-minute P1 acknowledgement | PRD FR-ESC-06; LLD §18.1 |
| AR-28 | Embeddings and reranker self-hosted, API fallback | PRD §11 |
| AR-29 | BR-22 includes Senior Agent; new `kb:publish` (Knowledge Manager only) for AI-generated articles | BRD BR-22; LLD §7.2, §16.3 |

## Minor

| ID | Finding | Where | Suggested fix | Status |
|---|---|---|---|---|
| AR-24 | `tickets.status`, `queue`, `priority`, `required_role` have no CHECK constraints although the code uses fixed values | LLD §4.2 | Add CHECKs matching §3.3 and §9 | ✅ |
| AR-25 | Naming drift (`resume_agent_run`/`resume_agent`, `approval.pending`/`action.pending`, `system` queue missing from §5 and compose); §25.2 and §25.5 sketches differ from the real compose file and CI | LLD §5, §8.4, §18, §19, §25 | Use one name each; point §25.2/§25.5 at the real files | ✅ |
| AR-26 | BR-01, BR-04, BR-14, BR-24, BR-26, BR-29, BR-30 are missing from the traceability matrix | LLD §28 | Add the rows | ✅ |
| AR-27 | RULE-03 paging is needed from the MVP, but FR-ESC-06 (PagerDuty for P1) is a GA item; no P1 5-minute acknowledgement timer | PRD FR-ESC-06; LLD §18 | Make FR-ESC-06 P0; add the P1 timer to `sla_monitor` | ✅ |
| AR-28 | PRD dependencies still list embeddings/reranker as "API or self-hosted" | PRD §11 | Self-hosted, API fallback (Q6) | ✅ |
| AR-29 | BR-22 roles omit Senior agent (needed by RULE-01); Admin has `kb:manage` and could publish AI articles, against RULE-08 | BRD BR-22; LLD §16.3 | Add Senior agent; restrict publishing to Knowledge Manager | ✅ |

## Dismissed

| Finding | Reason |
|---|---|
| Decision sheet refers to "LLD §16.4" instead of §16.3 | The reference is correct: the senior-agent cap check is in §16.4 (FastAPI Enforcement). |

## Decisions (approved by the repo owner, 2026-12-25)

| ID | Question | Decision |
|---|---|---|
| AR-14 | Which model tier runs the Supervisor? | Classification stays on the lightweight model and Supervisor routing runs on the mid-tier model (frequent, simple, latency-sensitive); planning-heavy nodes (troubleshooting, resolution) on the frontier model. Update the HLD §5.4 row to match the LLD. |
| AR-21 | When can autopilot start, and when do the extra languages arrive? | Autopilot for the approved intents may start in **Beta** once each intent passes its gate, so the Beta exit target stays ≥ 30% autonomous resolution of Tier-1. Move BR-04's 5 extra languages to **Phase 4**, matching both roadmaps. |
| AR-22 | Which quality metrics are the targets? | Keep both numbers, defined differently: category accuracy ≥ 92% and intent macro-F1 ≥ 0.90; P1 recall ≥ 0.98. Faithfulness ≥ 0.95 is claim-level before guardrails; hallucination rate < 2% is the share of **sent** answers containing an unsupported claim, after guardrails. |

## Fix log

| ID | Fix | Files |
|---|---|---|
| AR-01 | `tenant_id NOT NULL` on all 11 tables; RLS with `FORCE` and `WITH CHECK` on all 20 tenant tables, failing closed when `app.tenant_id` is unset; non-owner `app_role`; parent/child tenant trigger; cross-tenant integration test. `eval_runs.tenant_id` is nullable for platform evals | LLD §4.2, §4.3, §27 |
| AR-02 | `ensure_requests` inserts with `ON CONFLICT (action_id) DO NOTHING` and only publishes events for new rows; deterministic `interrupt_id` | LLD §4.2, §8.4 |
| AR-03 | One interrupt per plan; `decide()` locks the interrupt's rows and resumes only when none is pending, guarded by an `interrupted → queued` update so it resumes once; expiry follows the same path; worker drops stale jobs. Defined `ActionDecision`, `ApprovalDecision`, `ActionResult`, `MemoryFact`, `MemoryEpisode`, `MemoryRecall`, `HandoverPackage`; `route_after_approval` defined | LLD §8.4, §9, §18.1, §27 |
| AR-04 | Lock TTL 60 s renewed every 20 s by heartbeat with owner token; compare-and-delete release; run stops if renewal fails | LLD §5, §18.2, §27 |
| AR-05 | Catalogue row and US-03 use the four RULE-01 tiers plus the 3+ refunds rule; boundary tests listed | PRD §4.6.1, §10; LLD §27 |
| AR-06 | Policy sets `required_role` (`agent`, `senior_agent`, `supervisor`); only the USD 500–1,000 amount rule allows `senior_agent`; preconditions and overrides can only tighten and force `supervisor`; missing amount is denied; preconditions no longer return early; the API checks the role and re-runs the policy on edited params | LLD §4.2, §9, §14.1, §14.2, §16.3, §16.4 |
| AR-14 | HLD §5.4 split into three tiers matching LLD §10.2; model-tiering bullet updated | HLD §5.3, §5.4 |
| AR-21 | Autopilot for the Q3 intents in Phase 2 / Beta, per intent once gated; GA keeps the same intents; BR-04 languages in Phase 4 / v1.x | BRD BR-04, §15; PRD §9, §12 Q3 |
| AR-22 | Category accuracy ≥ 92%, intent macro-F1 ≥ 0.90, P1 recall ≥ 0.98; faithfulness ≥ 0.95 claim-level before guardrails; hallucination < 2% of sent answers after guardrails | BRD BO-8, §9; PRD NFR-10; LLD §21.2 |
| AR-07 | Defined `route_after_resolution` and `route_after_output_guard`; `MAX_REGENERATE = 2`, and a regenerate pass only redrafts (no new actions); routes use `.get()` and `run_agent` initialises counters | LLD §8.1–8.3 |
| AR-08 | `ProposedAction` has `amount`, `currency` and engine-set `amount_usd`/`fx_rate`/`fx_rate_date`; policy expressions use `action.amount_usd`; engine converts before evaluating | LLD §9, §14.1, §14.2, §16.4 |
| AR-09 | `execute(action_id)` requires `approved`, runs `final_params` (approver's edit), reclaims `executing` after 5 min, returns an `ActionResult` on failure; `final_params`/`executing_since` columns | LLD §4.2, §14.3 |
| AR-10 | `policies` keyed `(tenant_id, id, version)` with one active version per policy | LLD §4.2 |
| AR-11 | Tool names = catalogue `action_type`; tools added for all 13 catalogue actions; `config/actions.yaml`; contract test | LLD §11.1, §27; PRD §4.6.1 |
| AR-12 | `identity` server in repo layout and HLD; in-process tool registry for `internal`, `memory`, `kb`, `catalog`, `templates`, `routing`, `notify`; HLD tool names aligned; registry fails on unknown tools | LLD §2, §11.2; HLD §4, §5.2 |
| AR-13 | Added `approvals:read`, `agent_runs:create`, `memory:read`, `feedback:create`, `privacy:*`; `service` can create runs and feedback; `admin:*` sub-permissions listed; test that every endpoint permission exists | LLD §7.2, §16.3, §17.1 |
| AR-15 | `holding_template_id` replaces `holding_message`; `message_templates` table (Legal-approved, versioned, RLS) | LLD §4.2, §4.3, §8.2, §9 |
| AR-16 | `ACCOUNT_COMPROMISE` routes to a `protect` node that runs `force_logout_all_sessions` (catalogue `protective: true`, exempt from the copilot rule), then escalates | LLD §8.2, §8.3, §8.7, §14.2, §15 |
| AR-17 | `effective_mode` restricts autopilot to Q3 intents with a passed gate, never security/legal/P1/VIP/risk-flagged; config in tenant settings via `/admin/autopilot`; `respond_node` send check | LLD §8.1, §8.5, §8.6, §7.2 |
| AR-18 | `HUMAN_REQUESTED` hard flag and one-question rule for ambiguous requests; `POST /widget/sessions/{sid}/handoff`; BR-17 row fixed | LLD §7.2, §8.3, §15, §28 |
| AR-19 | Residency cells per region, tenant directory, regional LLM endpoints, same-jurisdiction DR; `tenants.region` CHECK; `CELL_REGION`; BRD §16 aligned with Q5 | HLD §14.2, §14.4, §17; LLD §4.2, §10.2, §24; BRD §16 |
| AR-20 | Always-on masking with full PII list, fail-closed, DPA check; logs and traces masked; PRD FR-CUS-05 reworded | LLD §10.3, §20.1; PRD FR-CUS-05 |
| AR-23 | Retention sweep, full erasure workflow, access export, consent (`memory_opt_out`), legal hold; new tasks and endpoints | LLD §4.2, §7.2, §13.2, §13.3, §16.3, §18.1 |

## Verification pass (2026-12-25)

Two independent reviewers ran on the fixed docs: (A) cross-document consistency, which found no blockers, and (B) LLD design. Their findings were checked against the text. All findings are fixed.

| ID | Sev | Finding | Where | Suggested fix | Status |
|---|---|---|---|---|---|
| VR-01 | Blocker | VIP check read `state["customer"]`, which is empty unless the graph visits the `customer` node, so a VIP ticket could be sent in autopilot (RULE-05) | LLD §8.6 | `run_agent` loads `customer_tier` from the ticket; unknown tier → copilot | ✅ |
| VR-02 | Blocker | `clarify_rounds` reset every run and the "asked once" state was lost, so clarification could repeat without limit and RULE-09 "ask once" wasn't enforced | LLD §8.3 | `tickets.clarify_rounds` and `human_confirm_asked_at`, loaded not reset; input guard escalates on the second request | ✅ |
| VR-03 | Major | RULE-04 "threats" has no flag, detector or template; FR-ESC-01 omits threats | LLD §8.3, §9, §15; PRD FR-ESC-01 | `THREAT` hard flag, detector category, `holding.threat` | ✅ |
| VR-04 | Major | Auto-approved actions have no `final_params`, so `{**None}` crashes `execute()` | LLD §14.3 | Policy engine sets `final_params = params` when it approves | ✅ |
| VR-05 | Major | Idempotency key from `ticket|type|params` blocks legitimate repeats (second protective logout, re-sent reset) | LLD §4.2, §14.3 | Derive from the proposal id | ✅ |
| VR-06 | Major | Auto-approved actions in a mixed plan are dropped on deny or all-rejected | LLD §8.3, §8.4 | Execute whatever is `approved`; replan only when nothing is | ✅ |
| VR-07 | Major | Resume job enqueued inside the transaction; the worker can run before commit | LLD §8.4 | Transactional outbox or after-commit enqueue | ✅ |
| VR-08 | Major | Decisions not checked against `pending`/`expires_at` or run status | LLD §8.4 | 409 unless pending, unexpired, run `interrupted` | ✅ |
| VR-09 | Major | New customer messages race the running graph and the interrupt | LLD §18.2, §8.4 | Per-ticket inbox drained by the supervisor; hold while interrupted | ✅ |
| VR-10 | Major | Per-run fields (`classification`, `plan`, `action_results`, …) carry into the next run on the same thread | LLD §8.1, §8.3 | List and reset per-run fields; resettable reducers | ✅ |
| VR-11 | Major | After a legal/security escalation, a later message can go back to autopilot | LLD §8.6, §3.3 | Escalation sets `mode = human` or sticky ticket risk flags | ✅ |
| VR-12 | Major | Action targets (`customer_id`, `invoice_id`, `order_id`) not bound to the ticket's customer | LLD §14.2, §16.4 | Deny `SUBJECT_MISMATCH`; same check on edits | ✅ |
| VR-13 | Major | `BYPASSRLS` cannot be limited to one table | LLD §4.3 | Policy `TO eval_writer` for `tenant_id IS NULL` rows | ✅ |
| VR-14 | Major | `idem:http:{key}` is not tenant-scoped | LLD §5 | `idem:http:{tenant}:{principal}:{sha256(key)}` + request hash | ✅ |
| VR-15 | Major | LangGraph checkpoint tables are outside RLS, retention and erasure | LLD §4.4, §13.3 | Prune/delete threads on retention, erasure, closure; tenant-checked access | ✅ |
| VR-16 | Major | `notify.send` lets the escalation LLM pick external recipients | LLD §11.2 | Internal channels only; recipient from queue config | ✅ |
| VR-17 | Minor | Roadmap drift: learning loop (PRD GA vs Phase 2), KB gap report (PRD GA vs P4-02), eval harness/tracing (PRD Beta vs P1-40/41) | PRD §9; tracker | Align PRD §9 with the tracker | ✅ |
| VR-18 | Minor | Autopilot "per channel/category" in FR-RES-06 and P2-11 vs per intent in Q3 and LLD | PRD FR-RES-06; tracker P2-11 | "Per intent (Q3), optionally by channel" | ✅ |
| VR-19 | Minor | `MemoryRecall.open_tickets` in §13.1 but not in §9 | LLD §9, §13.1 | Drop it (already in `CustomerContext`) | ✅ |
| VR-20 | Minor | §16.4 re-evaluation misses `ctx`, `required_role=None` KeyError, re-evaluated fields not saved | LLD §16.4 | Pass `ctx`; treat None as `agent`; save fields | ✅ |
| VR-21 | Minor | `policies.active_for` may return None | LLD §14.2 | Deny `NO_ACTIVE_POLICY` | ✅ |
| VR-22 | Minor | Erasure can't find ticket-mined KB content (`kb_docs` has no ticket ids) | LLD §6.1, §13.3 | Add `source_ticket_ids` payload | ✅ |
| VR-23 | Minor | Audit hash chain forks under concurrent writers | LLD §4.2 | Serialise per tenant | ✅ |
| VR-24 | Minor | `Decimal` and `date` not imported in `outputs.py` | LLD §9 | Add imports | ✅ |

How the majors were fixed (LLD unless noted): VR-03 `THREAT` flag, detector category, `holding.threat`, PRD FR-ESC-01 (§8.3, §9, §15). VR-04 policy node sets `final_params` with `approved` (§14.3). VR-05 deterministic action ids; key = `sha256(tenant | action id)` (§14.3). VR-06 deny cancels the plan; auto-approved actions run with approved ones after the interrupt; `cancelled` status (§4.2, §8.3, §8.4). VR-07 `outbox` table and relay (§4.2, §8.4, §18.2). VR-08 409 unless pending, unexpired, run interrupted (§8.4). VR-09 messages consumed by the supervisor, follow-up run via outbox, held while interrupted (§4.2, §18.2). VR-10 `PER_RUN_RESET` and `add_or_reset` reducer (§8.1, §8.3). VR-11 escalation sets `mode = human` and sticky `tickets.risk_flags` (§4.2, §8.6). VR-12 catalogue `subjects`, `SUBJECT_MISMATCH`, `billing.get_invoice` (§11.1, §14.2). VR-13 `eval_writer` policy, no `BYPASSRLS` (§4.3). VR-14 tenant- and caller-scoped idempotency key with request hash (§5). VR-15 checkpoint access by worker role only, deletion on retention/erasure/closure (§4.4, §13.3). VR-16 `notify.send` takes a queue, not recipients or text (§11.2).

Minors: VR-17 PRD §9 matches the tracker (eval harness v1 and tracing in MVP; learning loop and eval v2 in Beta; dashboards in GA; KB gap reports in v1.x). VR-18 FR-RES-06, P2-11 and LLD §8.6 scope autopilot per intent with an optional `channels` list. VR-19 `MemoryRecall` has no `open_tickets`. VR-20 §16.4 passes `ctx`, treats `None` as `agent`, saves re-evaluated fields; `evaluate` is `async` and returns the converted action. VR-21 `NO_ACTIVE_POLICY` deny. VR-22 `source_ticket_ids` in `kb_docs` and erasure. VR-23 per-tenant `chain_seq` under an advisory lock. VR-24 imports.

Also fixed with VR-02: the protective action (§8.7) uses `customer_id` from the ticket, since it runs before the `customer` node.

## Sign-off

P0-05 can be signed off when every blocker and major finding is ✅ and a short verification pass finds no new blockers.

| Role | Name | Decision | Date |
|---|---|---|---|
| Repo owner / Architecture | Repo owner | Approved | 2026-12-25 |
