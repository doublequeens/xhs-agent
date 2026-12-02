# Two-stage terminal human review

Approved direction: user requests a running terminal workflow that displays a local preview URI and waits for YES or NO with mandatory feedback. The user explicitly adds a copy gate after final text and before any visual generation, keeps the final visual gate, and authorizes a fresh manual revision round after automatic exhaustion while retaining old records.

## Behavior
- Production v4 full-content entry: assembler → copy_review → content_atomizer. YES approves the exact title/cover/body/hashtags shown. NO with nonblank feedback invokes a bounded structured copy reviser, then real R2 compliance → decision/hashtag/assembler → copy_review. Final content changes require approval again. Preserve selected topic/narrative metadata.
- Visual hard QA and critic run as before. Final human_review shows verified contact/page preview. YES approves; if Q4 exhausted/failed, the prompt states the aesthetic issues and that YES explicitly accepts those issues; derive an explicit aesthetic override. NO with feedback opens a new manual visual candidate preserving approved text, previous review records, files and revision events. New candidate has its own normal bounded automatic revision budget. Simply resuming never resets a budget.
- Both gates block the same terminal process; no reference JSON or separate CLI command is required. Ctrl-C/EOF/non-TTY leave recoverable WAITING_HUMAN with no implicit approval; plain --resume RUN can prompt again. Retain advanced graph-free review CLI compatibility.
- Approval is bound to the preview subject and bytes, revalidated after resume. Copy approval and immutable decisions are persisted, and required for new runs before atomization and export. Bind copy approval evidence in final attestation without breaking existing v4 canonical hashes when absent. Already-past-copy older v4 checkpoints remain recoverable.

## Boundaries
Q0–Q3, critic, human visual review and Final Guard remain enforced. Copy changes invalidate through the shared seam and genuinely enter R2; visual feedback must reach actual authoring prompts. No old checkpoints, DBs or outputs are deleted or modified during development. SQLite/Chroma schemas remain compatible. No provider/model live calls during tests; no production approval is submitted by the coding agent.

## Acceptance
Offline tests cover both gates, YES and NO/feedback, copy feedback actually consumed by R2, renewed manual visual round after automatic exhaustion, preserved old history, hard QA reruns, tampered/stale previews, EOF/Ctrl-C, resume without reference, and retained advanced CLI. New artifact writes use containment/no-follow and no-replace semantics. Final guarded package remains byte-bound.
