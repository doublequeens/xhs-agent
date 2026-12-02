# Runtime reliability repair implementation plan

> **For agentic workers:** Use superpowers:subagent-driven-development. Execute each task with tests first, then task review. User has authorized implementation of the audit findings; continue without another plan-approval pause.

**Goal:** Repair F01–F13 and T01–T02 in `docs/reviews/2026-10-28-runtime-audit.md`, preserving current user changes and production data.
**Architecture:** Keep the existing v4 producer/consumer contracts and hard gates. Fix missing adapter initialization, make run configuration stable across resume, make revisions change producing inputs under fresh artifact identities, and make terminal side effects safely repeatable.
**Tech Stack:** Python 3.12, LangGraph, Pydantic, SQLite, Chroma, Chromium.
**Spec:** The audit report above plus the decisions and acceptance requirements below.

## Global Constraints

- Work only in the isolated snapshot `/tmp/xhs-fix88.AYm0ut`; original workspace changes are preserved and will be integrated by the leader after verification.
- No network/model/provider calls, no production databases/checkpoints/outputs, no dependency upgrades, no push/merge. Temporary snapshot-only commits are allowed; do not commit the original workspace.
- All content locks, canonical hashes, asset safety, Q0–Q3, Human Review and Final Guard remain enforced. Never edit locked visible copy to repair visuals. Budgets remain durable and bounded.
- Workers use GPT-6.1 Terra High. The primary agent owns decisions and final quality verification. Workers do not spawn helpers.
- A regression must fail before its production fix. Tests must exercise real boundaries, stubbing only external calls. Existing audit probes demonstrate bad behavior and must be inverted into good-behavior regressions.
- Do not merely salt hashes, bypass caches, loosen schemas, increase budgets, overwrite immutable artifacts, or rewrite the architecture to make failures disappear.
- Read current AGENTS.md and the architecture docs before implementation. Preserve all baseline modifications.

## Review Focus

- Old v4 checkpoints lack provider fields: migrate only configuration in state using explicit CLI choice or documented old defaults; never discard content or reset budgets (Task 2).
- A second repair must consume the correct persisted history and advance artifact identity without mixing old manifest/QA bindings (Task 3).
- Same-content asset bytes on re-entry must not overwrite trusted files or collide under an unchanged revision (Task 3).
- Crash after one/both memory writes or after publish promotion must converge on one verified result, while tampered existing results still fail (Task 4).
- Exactly 18 pages, malformed optional API replies, and split text/image models must preserve strict contracts and useful diagnostics (Task 5).

### Task 1: Restore the broken DeepSeek adapter and explicit provider selection

**Files:** src/models/deepseek_model.py, src/models/__init__.py, tests/test_models.py (and focused model tests).
**Interfaces:** Keep DeepSeekModel constructor/get_chat_model/execute. Change get_model(provider: str | None = None, tools=None, **kwargs) so only omitted/None selects the process default; explicit glm remains glm. Expose supported provider validation without constructing clients if needed by Task 2.
- [x] Add red regressions for first client construction, tool binding, constructor args forwarding, cache reuse and explicit glm with gemini default.
- [x] Restore ChatDeepSeek construction using the current model_name, api_key, temperature and extra_kwargs; retain bounded timeout and a single SDK retry owner (`max_retries=0`). Do not blindly restore obsolete reasoning/model settings from old diffs.
- [x] Run tests/test_models.py and tests/models/test_guard.py; commit only owned files in the temporary repo and report red/green evidence.

### Task 2: Stabilize CLI model configuration and supported resume lifecycle

**Files:** main.py, src/schemas/agent_state.py (and v4 state if necessary), src/nodes/node_h_r1_reflector.py, src/nodes/node_i_r2_compliance.py, src/run_registry.py, src/editorial_carousel/workflow_selection.py, tests/test_main.py, tests/test_run_registry.py, tests/integration/test_workflow_version_selection.py, README.md, .env.example.
**Interfaces / decisions:** New optional `--review-provider` selects R1/R2; preserve existing default deepseek. Content provider remains default glm. Persist `content_provider` and `review_provider` in graph state; on resume restore them before any model invocation. Explicit conflicting flags for already-pinned configuration must fail with an actionable error; legacy missing fields are pinned using supplied flags or old defaults without resetting other state. Keep keys out of state.
- [x] Add red CLI tests for provider persistence across new Python/default contexts, explicit provider mismatch, legacy checkpoint backfill, and R1/R2 choosing review_provider from state.
- [x] Make new normal production runs v4-only. Reject v5 experiment selection flags before creating a production registry row; retain controlled v5 source/tools without pretending unfinished v5 production is supported. Resume uses registry identity, ignoring new-run experiment flags. Old v5 production rows fail with a clear explanation, not a fake WAITING_HUMAN route.
- [x] Treat missing checkpoint identically for --resume and --thread-id; list_resumable must offer only identities supported by normal production resume (v4 production), not v3/v5 or shadow runs.
- [x] Validate required content/review credentials and mandatory v4 visual GEMINI_API_KEY before content generation (read-only review/list operations must not require them). Licensed search keys remain directive-dependent. Provide an injectable validation seam for CLI tests; test real validation separately with environment stubs.
- [x] Preserve existing run error information and record the actual failing node when reliable error metadata is available; at least mark decision_engine completion accurately rather than falsely diagnosing TITLE_RANKER.
- [x] Run focused main/registry/version/content-node tests, update concise CLI docs, and commit/report in the temporary repo.

### Task 3: Make visual revisions effective and identity-consistent

**Files:** src/nodes/v4/{revision,layout,composition,authoring,assets,render,critic}.py as needed; src/visual_design/v4/revisions.py; src/schemas/v4/{revision,agent_state}.py; src/graph_v4.py; src/asset_resolver and src/visual_runtime/artifact_identity.py only as needed; corresponding tests/integration and nodes/visual_design tests.
**Interfaces / acceptance:** Existing revision history remains authoritative, with two repair rounds then exhaustion on the third same fingerprint. Keep ContentLock/atoms immutable. The revision event identity, state's numeric revision/revision_id, parent links and artifact paths must agree. Revalidate all retained/rebuilt bindings when identity changes.
- [x] Invert the audit probes in /tmp/xhs-visual-audit/test_audit.py for layout/Q4/asset behavior. Add multi-revision and post-checkpoint restore tests, including a real graph transition, not only helper hashes.
- [x] Consume REFLOW / CHANGE_GRAMMAR operations so actual layout inputs/geometry or sanctioned producing choices change. A repair that cannot change its inputs must escalate to an existing appropriate producing boundary or exhaust honestly, never pretend a no-op was a repair. Do not satisfy the test with revision metadata/hash changes alone.
- [x] Primary decision: REFLOW uses the existing visual_authoring boundary to regroup/repaginate structural references with exact failure feedback, because the present compiler has no validated reflow knob. Keep LAYOUT/REFLOW in durable history and expand invalidation for this producing route. CHANGE_GRAMMAR applies the router's hash-bound approved alternative in composition; retain the validated old plan/brief witness before clearing downstream state. Invalidation may depend on operation, so a grammar change must not discard the source Q1 that authorizes it.
- [x] Q4 aesthetic failures and human-requested aesthetic revision must reach a producer that can change visuals with structured failure feedback, then rerun Q1–Q4. Keep the typed layer/operations/invalidation consistent with that route. Preserve Q4 exhaustion-to-human behavior.
- [x] Advance working artifact revision on effective visual repair; rebuild or safely rebind necessary immutable assets/manifests/plan/QA for that revision. No mixed old/new identity, no writes to the approved previous revision. Same-transaction crash retries may reuse only byte/hash/identity-verified existing results.
- [x] Identity decision: next numeric working revision is max(current revision, numeric last event revision)+1; working parent is the previous working revision_id, while append-only event prior points to the previous event (None for first event). Retain old history unchanged. For an unchanged complete directive, reuse approved bytes only through verified no-follow copy and rebuilt transaction evidence under the new identity; changed directive semantics require fresh resolution. Do not hardlink or rewrite only IDs in an old result. Human-requested repair at exhausted budget must retain sufficient verified Q0–Q4 evidence to return to review or fail explicitly without a missing-critique crash.
- [x] Keep budget/history compatibility with current v4 checkpoints; no zeroing counters, no restoring v3. If a needed interface decision is ambiguous, send the primary a precise proposal before broad changes.
- [x] Run focused revision/layout/authoring/render/critic tests plus integration workflows, fix owned regressions, commit/report in the temporary repo.

### Task 4: Make memory and publish completion idempotent under crashes

**Files:** src/nodes/v4/content_writer.py, src/publishing/v4_artifacts.py, memory manager APIs only if necessary, focused writer/publish/integration tests; main.py only with leader coordination if required.
**Interfaces:** Keep existing contents/Chroma schemas and export contract. Same validated run+approved-content identity must map to a stable content_id and publish identity. Existing bytes/records are trusted only after full validation; conflicts must fail, not overwrite.
- [x] Add red crash/re-entry tests after SQLite write, after vector write before graph checkpoint, and after publish promotion before registry completion, including cross-day recovery and tampered existing records/packages.
- [x] Replace random retry identities with deterministic idempotency keys derived from validated bindings. Reuse prior timestamps on an identical existing record; do not delete a previously successful record when retrying a later side effect. Preserve original exceptions and compensation evidence.
- [x] On export retry, validate the complete existing package against the expected canonical contracts/attestation/pages/contact/assets before recognizing success. No symlink/containment regression; no rewriting canonical bytes. Avoid creating a second package just because the date changed.
- [x] Reuse the approved_terminal_state fixtures with real SQLite/vector boundary tests where practical, run focused tests, commit/report.

### Task 5: Repair page-cap handling, optional API fallback, and model provenance

**Files:** src/nodes/v4/authoring.py, src/tools/typesafe_client.py, src/nodes/v4/critic.py; focused authoring/tools/critic tests.
- [x] Add red regressions from the audit: valid 18-page input cannot become page_count=19; a full page budget produces accurate oversized feedback rather than a local SCHEMA_INVALID; groups/visible copy remain intact.
- [x] Account for untouched pages in split budget and return the existing typed oversized issue if it cannot fit; do not discard fragments or exceed 18.
- [x] Normalize malformed JSON root and answers schemas from TypeSafe into TypeSafeError, preserving deterministic consumer fallback; test null/list/string plus transport and valid replies.
- [x] Critic model identity must use the effective text evaluator (`text_model or model`), not the image model; test split configurations without claiming independence when author identity is absent.
- [x] Run focused tests and commit/report.

### Task 6: Restore integration coverage, finish verification and integrate

**Files:** tests/integration/v4_harness.py, tests/conftest.py, affected obsolete assertions only where accepted behavior is established, docs/architecture and audit report/status.
- [x] Fix stale asset provider stub signatures without removing actual provider injection coverage. Disable LangSmith tracing by default in offline tests while preserving explicit live smoke opt-in.
- [x] Align old draft-exception and revision-budget assertions with the documented accepted behavior; v5 rejection assertions should now match Task 2's normal production boundary.
- [x] Run all affected end-to-end offline lifecycle tests, including new-run → multiple repairs → review → resume → memory → export and crash re-entry. No bypass of hard gates or real model calls.
- [x] Run full pytest, Python compileall, main.py --help and diff checks in the isolated snapshot. Browser tests use local Chromium only; report environment restrictions separately and retry permitted local execution when needed.
- [x] Primary inspected the integrated diff and fresh evidence, completed the final scoped documentation re-review, and applied reviewed changes to the original workspace with prior-byte checks; existing user changes were preserved. No original-workspace commit, push, or runtime-data mutation was performed.
- [x] Update the audit report with per-finding fix status and precise validation limits. Do not commit/push the original workspace or resume task 88 against real providers without further need.
