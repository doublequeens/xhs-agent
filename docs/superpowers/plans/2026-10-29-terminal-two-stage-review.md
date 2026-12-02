# Two-stage terminal human review implementation

Spec: docs/superpowers/specs/2026-10-29-terminal-two-stage-review.md

## Global Constraints
- User-authorized product behavior is two human gates, copy then visuals, in one running terminal process. YES continues; NO requires nonblank feedback. No automatic approval.
- New manual feedback authorizes a fresh candidate with an independent bounded automatic revision budget; old records and files remain. Resume alone never resets budgets.
- Preserve all existing Q0–Q3, critic, content-lock, immutable review and Final Guard protections. Visual revisions cannot rewrite copy. Copy revisions must enter real R2 before approval.
- Maintain old v4 checkpoint/hash and advanced review CLI compatibility; no v3 retirement and no live model/provider calls.
- Work in an isolated checkout; preserve other contributors. Do not touch the delivery checkout or production state during development. Use the configured Python 3.12 environment with tracing disabled. No worker subagents. Workers and reviewers are Terra High.

### Task 1: Implement verified two-stage review graph boundaries

Ownership: new copy review contract/service/node/reviser modules and tests; src/schemas/v4/agent_state.py; src/graph_v4.py; src/nodes/v4/{content,authoring,final_guard,human_review}.py; src/review/v4_decisions.py; src/schemas/v4/publishing.py; src/nodes/node_i_r2_compliance.py and hashtag/assembler only if required; associated focused graph/integration tests.

Read the spec first. Add regression tests before implementation. Implement copy gate after assembler in production graph. Expose terminal-facing helpers in src/review/terminal.py (or similarly cohesive module): prepare_review(state, kind) returns verified absolute preview URI + subject binding + aesthetic information; build_resume_response(state, kind, answer, feedback, expected_binding) verifies current source/preview binding and returns an in-memory mapping for Command(resume=...). Helpers MUST perform no input/print, no graph/registry operations, and no live models. Two interrupt kinds: v4_copy_review and existing v4_human_review. Publish exact helper signatures/fields in report for Task 2. Main initial new-run marker will be copy_review_required_v4=True; gate also opts in when production full-content assembler enters (tests/shadow content_atomizer entry remain supported). Existing visual-stage checkpoints without marker need not acquire retroactive copy approval.

Store exact-copy canonical approval and append-only preview/decision evidence, declare checkpoint channels, verify before atomization and Final Guard/export. Optional final attestation field must be omitted when absent (Pydantic Field exclude_if supported) and canonical hashes of legacy records must remain unchanged. New copy NO must route to structured content reviser using existing model factory/timeout guard then genuinely apply updated title/cover/body to R2 snapshot (existing r2_input_v4 is presently ignored by R2), preserve selected narrative and metadata. Ensure hashtag/assembler do not silently discard requested edits. Any post-R2 changes are reviewed again. Human-visible copy invalidation uses public seam.

For visual NO use existing verified decision routing and a manual candidate transition (new candidate derived deterministically from verified decision canonical hash, revision1). Preserve all old candidate revision events/references in history and ledger/files; clear active automatic history only for new candidate; retain approved copy/atoms/lock/Q0, invalidate authoring and downstream, do not reuse assets across candidate. Feedback must reach authoring prompt. Human REQUEST_REVISION must not fail because old automatic budget exhausted or seal an unusable decision. Reverify signed route context before transition. Resume without a fresh human decision cannot reset budget. Advanced asset rejection/copy edit paths must remain safe.

Explicitly address same-intent terminal retry after persisted/sealed decision: reuse only a verified identical decision with explicit current confirmation; different intent cannot overwrite. Recovery must not automatically approve from existing files.

Run focused offline tests, record red/green evidence and limitations in task report. Do not run full suite. Commit only private snapshot changes. No subagents. Return exact APIs, commits, tests, concerns.

### Task 2: Integrate terminal lifecycle, resume and documentation

Ownership: main.py, README.md, docs/README.md, current architecture docs and AGENTS.md wording if necessary to reflect user-authorized two gates; tests/test_main.py, integration harness and terminal end-to-end tests. Consume Task 1 helper APIs and validated graph.

Add YES/NO input loop with mandatory feedback, print verified preview URI and copy/aesthetic context, preserve same process across Command resumes and repeated gates. Invalid input never approves. EOF/Ctrl-C/non-TTY cleanly keep WAITING_HUMAN. Default --resume RUN can re-prompt either gate without external reference; retain explicit --review-reference path. Credential preflight must precede sealing any NO that needs models; visual YES can complete without model keys, copy YES needs visual keys. Registry state changes follow actual checkpoint and cancellation. Do not trust interrupt payload arbitrary filesystem paths. Main creates new runs with copy_review_required_v4=True. Adapt harness candidate identity as needed. Advanced graph-free CLI remains optional, documented after common terminal flow.

Tests must demonstrate both gates on one stream, copy NO → R2 → re-review, visual NO after exhausted automatic attempts → fresh round with old records preserved, resume without reference, empty/invalid feedback, stale preview, EOF/Ctrl-C and no-model visual YES. Use real core graph/review seams with deterministic fakes where possible, not only stub assertions. Run focused offline tests, commit private changes, report evidence.

### Task 3: Integrated verification and byte-safe delivery

Primary owns review integration, whole-branch Terra review, and final Sol judgment. Run focused tests appropriate to findings, full offline pytest once after final changes, compileall and diff --check. Full suite requires sandbox escalation for local Chromium only. Compare delivery files to the starting snapshot before copying only this feature's changed files; preserve existing newline differences and all user changes. Never commit/push original. Final answer describes actual implemented commands and limits honestly, with source links.

## Completion

Implemented and reviewed. Final offline coverage: 2734 passed, 6 live tests skipped, 0 failed, every collected test executed exactly once. Delivery details: `docs/reviews/2026-10-30-two-stage-human-review.md`.
