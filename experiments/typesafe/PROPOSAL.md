# TypeSafe (System One / jev) integration proposal for xhs-agent

> **状态更新（2026-09-20）**：P1/P2 已实施并通过离线+live 验证，见 `docs/architecture/semantic-judgments.md`
> 与 `tests/tools/`、`tests/domain/test_router.py`、`tests/nodes/test_evidence_brief.py`、`tests/topic_signals/test_diversity.py`。
> P3（policy 语义扫描）仍按原计划待真实草稿数据后再定阈值。

Date: 2026-09-20 · Model: `jev-latest` → `jev-1.13.0` · Harness: `run_experiments.py`
Evidence: `report.md` / `results.jsonl` next to this file (44 API calls, 36.9k in / 4.5k out tokens, ~1s latency per request)

## 1. Experiment results

| # | Seam (current code) | Baseline | Jev | Verdict |
|---|---|---|---|---|
| exp1 | Domain routing — keyword-count in `src/domain/router.py::resolve_domain` | 6/12 correct (all misses fall to `healthy_lifestyle/daily_habits` @ conf 0.5) | **12/12** (p ≥ 0.81, 10/12 with conf ≥ 0.9) | ✅ adopt |
| exp2 | Topic diversity — SequenceMatcher ≥ 0.72 in `src/topic_signals/diversity.py` | 8/14 | **12–13/14** across two runs (dups ≥ 0.8, non-dups ≤ 0.31; one genuinely borderline pair at ≈0.47–0.50) | ✅ adopt |
| exp3 | Evidence claim — first-sentence grab in `src/nodes/node_c_01_evidence_brief.py::_extract_claim` | 0/6 (claim is rarely the first sentence; boilerplate wins) | **5/6** | ✅ adopt |
| exp4 | Evidence rerank — provider order + cap-at-5 in `_build_evidence_items` | best result avg rank 1.67 | avg rank **worse** (2.67–3.67; six Scores clustered within ±0.03 → ranking is noise) | ❌ reject this design |
| exp4b | Same seam, redesigned per rerank cookbook: one Noul per candidate, backticked state paths, single batched request | avg rank 1.67 | **3/3 top-1, avg rank 0.00** (0.83–0.98 on best vs ≤ 0.21 rest) | ✅ adopt pattern |
| exp5 | Policy paraphrase — regex `find_policy_violations` | 3/6 exact; rule-level recall **2/5** (misses 「再也不复发」「比吃药还管用」「体检箭头」) | 4/6 exact; rule-level recall **5/5** at p ≥ 0.5 with 3 over-fires (0.83–0.97); at p ≥ 0.85 recall 4/5 with 1 over-fire | ⚠️ promising recall, needs threshold work on real drafts |

Key findings:

- **Biggest wins are exactly where no LLM exists today** — pure heuristics (keyword count, char similarity, first sentence, regex). The seams that already use Gemini are not touched by this proposal.
- **Pattern matters more than primitive.** exp4 vs exp4b used the same model on the same data: shared 4-level Score rubric compresses to noise; per-candidate Noul with explicit `results[i]` paths separates cleanly. Follow the rerank cookbook shape.
- **Calibration is usable.** Probabilities are stable run-to-run (exp1 12/12 twice; exp5 identical twice; exp2 one pair drifting 0.50→0.47 across runs — it is genuinely borderline: 褪黑素 vs 助眠软糖 share the question but not the substance).
- `in_scope` Noul (exp1) flags borderline inputs (0.48–0.62 for 「练完腿酸痛还能练吗」「久坐腰疼」「体检前饮食」) — a natural hook for the existing `interactive` confirmation path.

## 2. Proposed changes (ranked)

All changes are upstream of `content_atomizer` / assembler. **No v4 contract, QA gate, ContentLock, or renderer is modified. Nothing here can force-pass Q0–Q4, Human Review, or Final Guard.**

### P1 — Domain routing: semantic fallback (exp1)

`resolve_domain` keeps its deterministic paths (explicit domain/subdomain, keyword hit) untouched. Add: when keyword-count produces **no hit** (today: silent default @ 0.5) or a **tie**, ask TypeSafe one batched request — `route` Choice over the existing `PROFILES`-derived options (+ `out_of_scope`) and `in_scope` Noul. Use the Choice answer when `confidence ≥ 0.7`, else keep current default behavior. `classification_source="semantic"`, `classification_confidence` from jev confidence. `in_scope ≤ 0.6` → surface in the interactive confirmation flow instead of silently routing.

Fixes 6/12 misroutes in the fixture set, including every "default fallback" case.

### P1 — Evidence: rerank-then-cap with pairwise Noul (exp4b)

`_build_evidence_items` currently iterates provider order and **breaks at 5**, so the best evidence can be dropped when it arrives 6th. Change: after allowlist filtering, score each candidate with one batched per-candidate Noul request (state carries `results[i]`, instructions reference backticked paths), sort by probability descending, then take the top 5. Best-result rank 1.67 → 0.00 on fixtures.

### P2 — Evidence: claim sentence selection (exp3)

`_extract_claim` heuristic stays as offline fallback. When the client is available: sentence-split the content, one Choice request over `s0..sn` + `none` (state = topic, search title, sentences). Pick the returned sentence; `none` or low confidence → current heuristic. 0/6 → 5/6 on fixtures.

### P2 — Topic diversity: semantic dedup (exp2)

`filter_topic_candidates`: keep `char_sim ≥ 0.72` as the free fast path (catches literal dups). For each candidate that survives, check it against already-selected topics with **one batched request** (one Noul per pair, state = `{candidate, selected[]}`, backticked paths). Mark duplicate at `p ≥ 0.5`; recorded margin in the diversity metrics. 8/14 → 12–13/14.

### P3 — Policy: semantic sweep as an *additional* layer (exp5) — needs more data first

Regex stays primary (deterministic, offline, gives matched spans). Add an optional TypeSafe sweep (5 rule-level Nouls, one batched request) at **R2 compliance** (`node_i_r2_compliance`), not Final Guard:

- `p ≥ 0.9` → report as a policy issue → existing typed revision loop (strengthens the gate; never weakens it)
- `0.5 ≤ p < 0.9` → annotation only, visible in the compliance report / review workspace
- Run for N weeks as annotation-only on real drafts to measure false-positive rate against accepted labels before any threshold becomes blocking.

Rationale: recall 5/5 vs regex 2/5 catches real paraphrases (「再也不复发」「比吃药还管用」), but the 3 over-fires (medical_treatment @ 0.83–0.93 on cosmetic-outcome phrasing) mean blocking thresholds need tuning on real draft data, not 6 fixtures.

## 3. Cross-cutting implementation contract

1. **One thin client**: `src/tools/typesafe_client.py`, stdlib/`requests` only (no new SDK dependency), reads `TYPE_SAFE_API_KEY` **or** `TYPESAFE_API_KEY`. The `.env` in this repo uses `TYPE_SAFE_API_KEY`; `.env.example` gains the documented key name.
2. **Offline by default, always degradable**: every seam takes an injectable client (default `None` → current behavior is bit-identical). Network error / timeout / missing key → log a diagnostic and fall back to the current heuristic. TypeSafe is an enhancement layer, never a run-blocker and never a new single point of failure.
3. **Tests stay offline**: unit tests inject a stub client. Live smoke tests gated behind `RUN_LIVE_TYPESAFE_TESTS=1`, mirroring the existing `RUN_LIVE_ASSET_PROVIDER_TESTS` / `RUN_LIVE_VISUAL_AI_TESTS` pattern.
4. **Budget**: batch all pair/option questions into one request per fan-out. Measured: ~1.2 s and < 1k tokens per request; a full run adds well under a minute end-to-end.
5. **No secrets in Git**: key stays in `.env` (already gitignored).

## 4. Rejected / deferred

- **exp4 shared-Score rerank**: scores collapse into a ±0.03 band; ranking is noise. Rejected on evidence; superseded by exp4b.
- **Semantic sweep in Final Guard**: deferred until the P3 threshold study exists. Final Guard stays exactly as-is.
- **Replacing Gemini nodes** (novelty guard, R1/R2): out of scope — no experiment here supports a swap.

## 5. Next steps

1. Land P1 items behind the injectable client + offline tests + one live smoke test.
2. Re-run this harness after landing to keep the fixture set green as a regression canary.
3. Collect P3 annotation-only data from real production drafts; decide thresholds from that distribution.
