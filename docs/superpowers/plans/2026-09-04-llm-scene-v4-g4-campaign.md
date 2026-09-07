# llm_scene_v4 G4 Campaign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the placeholder G4 path with a v4-native, hash-bound shadow campaign whose human blind-review result is derived from immutable evidence.

**Architecture:** Freeze v3 output only as byte-hashed baseline bundles, seed v4 at `content_atomizer` from validated source contracts, and keep all new execution in `run_mode=shadow`. Build full-carousel anonymous review packages and calculate the release gate from campaign evidence rather than caller-supplied aggregate numbers.

**Tech Stack:** Python 3.12, Pydantic v2, LangGraph, SQLite Attempt Ledger, Pillow, pytest.

**Spec:** `docs/superpowers/specs/2026-09-04-llm-scene-v4-g4-g5-v4-only-design.md`

## Global Constraints

- G4 covers at least 10 distinct `beauty/skincare` topics and at least 75 v4 pages.
- `better_or_equal_ratio >= 0.80`; any critical v4 regression fails the gate.
- Per candidate: at most 14 visual-model attempts and at most 2 aesthetic revisions.
- Every request must terminate within 60000 ms and have terminal cleanup evidence.
- Thresholds come only from `tests/fixtures/llm_scene_v4/quality_manifest.json`; callers cannot weaken them.
- Campaign execution never loads a v3 checkpoint and never writes `outputs/publish/`, `data/xhs_memory.db`, or `data/chroma`.
- Public blind artifacts contain no workflow version, real path, provider/model, topic text, run ID, or identity mapping.
- Existing user changes in `src/nodes/node_c_virality_scorer.py` and `tests/nodes/test_domain_nodes.py` must remain untouched.
- Do not run the credential-backed campaign until the project owner explicitly approves its Gemini/provider cost.

## File Map

- Create `src/evaluation/v4_campaign.py`: strict campaign manifest, decision and evidence contracts; canonical hashing and manifest loading.
- Modify `src/evaluation/v4_calibration.py`: case-qualified critic page keys and calibration over unambiguous identities.
- Modify `src/evaluation/v4_comparison.py`: complete-carousel anonymization and public/private artifact separation.
- Create `src/evaluation/v4_campaign_gate.py`: evidence verification and release-gate derivation.
- Create `src/evaluation/v4_campaign_runner.py`: start/resume-safe v4 shadow cases from frozen source contracts.
- Create `src/evaluation/v4_baseline.py`: one-time extraction of immutable source contracts and v3 baseline bytes.
- Modify `src/editorial_carousel/graph_common.py`: allow a caller to choose the graph entry point without duplicating nodes.
- Modify `src/graph_v4.py`: expose a visual-only `content_atomizer` entry for campaign runs.
- Modify `src/nodes/v4/shadow_writer.py`: bind the source case identity carried by state.
- Modify `main.py`: permit graph-free review operations for v4 shadow runs.
- Modify `tests/integration/render_v4_shadow_review.py`: make `--campaign` execute the real runner; keep default mode offline.
- Modify `src/evaluation/__init__.py`: export the stable G4 interfaces.
- Add focused tests under `tests/evaluation/` and `tests/integration/`.
- Update `docs/evaluations/llm_scene_v4/G4-campaign-runbook.md` after the command surface is executable.

## Test Support Defined by This Plan

- `tests/evaluation/test_v4_campaign.py::write_valid_campaign` writes `case_count` unique
  `beauty/skincare` source JSON files, baseline manifests and PNG files, calculates their SHA-256 values,
  writes the quality threshold file, and returns both manifest paths.
- `tests/evaluation/test_v4_comparison.py::image_bundle` creates a contact sheet plus the requested number
  of 1080x1440 PNG pages; `bundle_pair` returns two such bundles with different private workflow labels.
- `tests/evaluation/test_v4_campaign_gate.py::valid_campaign` returns a fully rehashed manifest/evidence
  pair plus a real temporary `AttemptLedger`; helpers rebuild affected parent hashes after changing the
  selected leaf so tests distinguish internally consistent bad evidence from raw hash tampering.
- `tests/integration/test_v4_campaign_entry.py::install_content_nodes` replaces every reachable node with
  deterministic recording functions and terminates after the first visual node; `config` returns the
  standard `{"configurable": {"thread_id": thread_id}}` mapping.
- `tests/test_main.py::waiting_v4_review` creates a v4 registry row in `WAITING_HUMAN`, a real local review
  index, and a workspace object rooted at that directory.
- `tests/evaluation/test_v4_campaign_runner.py::FakeCampaignGraphDriver` records starts by case ID and
  returns an exact `WAITING_HUMAN` or terminal result; `runner_with_one_completed_case` writes a valid
  append-only terminal case record before constructing the runner.

---

### Task 1: Add strict campaign manifest and evidence contracts

**Files:**
- Create: `src/evaluation/v4_campaign.py`
- Create: `tests/evaluation/test_v4_campaign.py`
- Modify: `src/evaluation/__init__.py`

**Interfaces:**
- Produces: `campaign_page_key(case_id: str, page_id: str) -> str`
- Produces: `CampaignManifestV4`, `CampaignCaseV4`, `BaselinePageV4`, `BlindDecisionV4`, `AttemptEvidenceV4`, `CampaignCaseEvidenceV4`, `CampaignEvidenceV4`
- Produces: `load_campaign_manifest(path: Path, *, quality_manifest_path: Path) -> CampaignManifestV4`
- Consumes: `canonical_json` conventions from `src.schemas.v4.runtime`

- [ ] **Step 1: Write failing model and manifest-integrity tests**

```python
def test_campaign_manifest_rejects_duplicate_cases_and_unqualified_pages(tmp_path):
    payload = campaign_payload(tmp_path, case_count=10)
    payload["cases"][1]["case_id"] = payload["cases"][0]["case_id"]
    with pytest.raises(ValueError, match="case_id"):
        CampaignManifestV4.create(payload)


def test_campaign_page_key_is_case_qualified():
    assert campaign_page_key("case-01", "page-1") == "case-01:page-1"
    assert campaign_page_key("case-02", "page-1") != "case-01:page-1"


def test_load_campaign_manifest_rechecks_every_source_and_baseline_byte(tmp_path):
    manifest_path, quality_path = write_valid_campaign(tmp_path, case_count=10)
    loaded = load_campaign_manifest(manifest_path, quality_manifest_path=quality_path)
    baseline = Path(loaded.cases[0].baseline_pages[0].path)
    baseline.write_bytes(b"changed")
    with pytest.raises(ValueError, match="sha256"):
        load_campaign_manifest(manifest_path, quality_manifest_path=quality_path)
```

- [ ] **Step 2: Run the new tests and confirm the contracts are absent**

Run: `pytest -q tests/evaluation/test_v4_campaign.py`

Expected: collection fails because `src.evaluation.v4_campaign` does not exist.

- [ ] **Step 3: Implement strict frozen Pydantic contracts and canonical constructors**

```python
class CampaignManifestV4(_FrozenCampaignModel):
    campaign_id: StrictStr
    thresholds_sha256: StrictStr
    cases: tuple[CampaignCaseV4, ...] = Field(min_length=10)
    canonical_sha256: StrictStr

    @model_validator(mode="after")
    def validate_manifest(self) -> "CampaignManifestV4":
        case_ids = tuple(case.case_id for case in self.cases)
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("campaign case_id values must be unique")
        if any((case.domain, case.subdomain) != ("beauty", "skincare") for case in self.cases):
            raise ValueError("G4 campaign cases must be beauty/skincare")
        if self.canonical_sha256 != campaign_sha256(self, exclude={"canonical_sha256"}):
            raise ValueError("campaign manifest canonical_sha256 mismatch")
        return self


def campaign_page_key(case_id: str, page_id: str) -> str:
    if not case_id or not page_id or ":" in case_id or ":" in page_id:
        raise ValueError("campaign case/page IDs must be non-empty and cannot contain ':'")
    return f"{case_id}:{page_id}"
```

`load_campaign_manifest` must verify the quality-manifest byte hash, source-contract bytes, baseline manifest bytes, every baseline PNG hash, containment below each declared bundle root, unique topic fingerprints, and the campaign model's canonical hash before returning.

- [ ] **Step 4: Run contract tests**

Run: `pytest -q tests/evaluation/test_v4_campaign.py`

Expected: all tests pass.

- [ ] **Step 5: Commit the campaign contracts**

```bash
git add src/evaluation/v4_campaign.py src/evaluation/__init__.py tests/evaluation/test_v4_campaign.py
git commit -m "feat: add hash-bound v4 campaign contracts"
```

---

### Task 2: Make Critic calibration identities unambiguous

**Files:**
- Modify: `src/evaluation/v4_calibration.py`
- Modify: `tests/evaluation/test_v4_calibration.py`

**Interfaces:**
- Consumes: `campaign_page_key(case_id, page_id)` from Task 1
- Produces: `evaluate_calibration(manifest, critic_runs, *, human_regressions=()) -> CalibrationResult` keyed by `case_id:page_id`

- [ ] **Step 1: Replace dedup-tolerant tests with collision-detection tests**

```python
def critic_keyed_by_case(manifest):
    return {
        campaign_page_key(case["case_id"], page["page_id"]): page["label"] == "positive"
        for case in manifest["cases"]
        for page in case["pages"]
    }


def test_calibration_counts_same_page_id_in_different_cases_separately():
    manifest = quality_manifest()
    run = critic_keyed_by_case(manifest)
    result = evaluate_calibration(manifest, [run, dict(run)])
    assert result.gate_passed is True
    assert len(run) == sum(len(case["pages"]) for case in manifest["cases"])


def test_unqualified_critic_run_is_rejected():
    manifest = quality_manifest()
    run = {page["page_id"]: True for case in manifest["cases"] for page in case["pages"]}
    with pytest.raises(ValueError, match="case-qualified"):
        evaluate_calibration(manifest, [run, dict(run)])
```

- [ ] **Step 2: Run collision tests and verify failure**

Run: `pytest -q tests/evaluation/test_v4_calibration.py`

Expected: the new tests fail because calibration currently collapses duplicate page IDs.

- [ ] **Step 3: Use qualified keys throughout calibration**

```python
page_labels = {
    campaign_page_key(case["case_id"], page["page_id"]): page["label"]
    for case in manifest["cases"]
    for page in case["pages"]
}
positives = tuple(key for key, label in page_labels.items() if label == "positive")
negatives = tuple(key for key, label in page_labels.items() if label == "negative")
```

Reject missing keys, unqualified extra keys and duplicate identities. Keep the existing rules for missed positives, false-passed negatives, human regressions and repeated-decision stability.

- [ ] **Step 4: Run calibration tests**

Run: `pytest -q tests/evaluation/test_v4_calibration.py`

Expected: all tests pass with 19 distinct corpus page identities.

- [ ] **Step 5: Commit the calibration fix**

```bash
git add src/evaluation/v4_calibration.py tests/evaluation/test_v4_calibration.py
git commit -m "fix: qualify v4 calibration page identities"
```

---

### Task 3: Replace truncated page pairing with complete-carousel blind packages

**Files:**
- Modify: `src/evaluation/v4_comparison.py`
- Modify: `tests/evaluation/test_v4_comparison.py`

**Interfaces:**
- Consumes: two private `VariantBundle` values with page paths and contact-sheet paths
- Produces: `build_blind_report(baseline_bundle, candidate_bundle, *, seed) -> BlindComparisonReport`
- Produces: `compose_blind_package(report, out_dir) -> BlindPackagePaths`

- [ ] **Step 1: Write failing unequal-page and leakage tests**

```python
def test_blind_package_preserves_every_page_when_counts_differ(tmp_path):
    baseline = image_bundle(tmp_path, "baseline", pages=5)
    candidate = image_bundle(tmp_path, "candidate", pages=7)
    report = build_blind_report(baseline, candidate, seed="case-01")
    package = compose_blind_package(report, tmp_path / "blind")
    assert len(package.variant_page_paths["A"]) + len(package.variant_page_paths["B"]) == 12
    assert sorted(report.variants[label]["page_count"] for label in ("A", "B")) == [5, 7]


def test_public_tree_contains_no_private_identity_or_source_path(tmp_path):
    report = build_blind_report(*bundle_pair(tmp_path), seed="case-01")
    package = compose_blind_package(report, tmp_path / "blind")
    public_text = "\n".join(path.read_text("utf-8") for path in package.json_paths)
    assert "llm_scene" not in public_text
    assert str(tmp_path) not in public_text
    assert "run-" not in public_text
```

- [ ] **Step 2: Run comparison tests and verify the current `min(...)` behavior fails**

Run: `pytest -q tests/evaluation/test_v4_comparison.py`

Expected: unequal-page test fails because `compose_contact_sheets` truncates to the smaller page count.

- [ ] **Step 3: Implement full variant trees and carousel-level payloads**

```python
@dataclass(frozen=True)
class VariantBundle:
    workflow_version: str
    pages: tuple[VariantPage, ...]
    contact_sheet_path: Path


@dataclass(frozen=True)
class BlindPackagePaths:
    root: Path
    payload_path: Path
    contact_sheet_paths: Mapping[str, Path]
    variant_page_paths: Mapping[str, tuple[Path, ...]]
    json_paths: tuple[Path, ...]
```

Copy verified images into `A/pages/`, `B/pages/`, `A/contact-sheet.png`, and `B/contact-sheet.png`; do not compose page-index pairs. The public payload contains only anonymous ordinals and page counts. Keep `identity` in memory for a separate raw writer and never write it below the public root.

- [ ] **Step 4: Run comparison tests**

Run: `pytest -q tests/evaluation/test_v4_comparison.py`

Expected: all pages from both variants are preserved and public leakage scans pass.

- [ ] **Step 5: Commit the blind-package correction**

```bash
git add src/evaluation/v4_comparison.py tests/evaluation/test_v4_comparison.py
git commit -m "fix: compare complete v4 campaign carousels"
```

---

### Task 4: Derive G4 release decisions from campaign evidence

**Files:**
- Create: `src/evaluation/v4_campaign_gate.py`
- Create: `tests/evaluation/test_v4_campaign_gate.py`
- Modify: `src/evaluation/v4_calibration.py`
- Modify: `src/evaluation/__init__.py`
- Modify: `tests/evaluation/test_v4_calibration.py`

**Interfaces:**
- Consumes: `CampaignManifestV4`, `CampaignEvidenceV4`, quality manifest mapping
- Produces: `evaluate_release_gate(quality_manifest, campaign_manifest, evidence, *, attempt_ledger: AttemptLedger) -> ReleaseGateResult`
- Produces: `derive_campaign_metrics(manifest: CampaignManifestV4, evidence: CampaignEvidenceV4, *, attempt_ledger: AttemptLedger) -> CampaignMetricsV4`

- [ ] **Step 1: Write failing evidence-derived Gate tests**

```python
def test_release_gate_derives_counts_and_ratio_from_cases(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign(topics=10, v4_pages=80, v4_wins=8)
    result = evaluate_release_gate(quality, manifest, evidence, attempt_ledger=ledger)
    assert result.gate_passed is True
    assert result.metrics.topic_count == 10
    assert result.metrics.v4_page_count == 80
    assert result.metrics.better_or_equal_ratio == 0.8


def test_release_gate_rejects_tampered_decision_hash(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign(topics=10, v4_pages=80, v4_wins=10)
    changed = evidence.model_copy(update={"cases": replace_first_decision(evidence.cases)})
    with pytest.raises(ValueError, match="canonical_sha256"):
        evaluate_release_gate(quality, manifest, changed, attempt_ledger=ledger)


def test_release_gate_rejects_open_or_over_deadline_attempt(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign(topics=10, v4_pages=80, v4_wins=10)
    add_open_or_over_deadline_attempt(ledger, evidence.cases[0])
    result = evaluate_release_gate(quality, manifest, evidence, attempt_ledger=ledger)
    assert result.gate_passed is False
    assert any("terminal" in reason or "60000" in reason for reason in result.reasons)
```

- [ ] **Step 2: Run Gate tests and verify the evidence API is absent**

Run: `pytest -q tests/evaluation/test_v4_campaign_gate.py`

Expected: collection fails because `v4_campaign_gate` does not exist.

- [ ] **Step 3: Implement metric derivation and fail-closed verification**

```python
def evaluate_release_gate(quality_manifest, campaign_manifest, evidence, *, attempt_ledger):
    evidence.validate_integrity(campaign_manifest)
    thresholds = CampaignThresholdsV4.model_validate(quality_manifest["campaign"])
    metrics = derive_campaign_metrics(
        campaign_manifest,
        evidence,
        attempt_ledger=attempt_ledger,
    )
    reasons = list(metrics.integrity_failures)
    if metrics.topic_count < thresholds.min_topics:
        reasons.append(f"campaign covered {metrics.topic_count} topics; requires {thresholds.min_topics}")
    if metrics.v4_page_count < thresholds.min_pages:
        reasons.append(f"campaign covered {metrics.v4_page_count} v4 pages; requires {thresholds.min_pages}")
    if metrics.better_or_equal_ratio < thresholds.min_better_or_equal_ratio:
        reasons.append("better-or-equal ratio is below the predeclared threshold")
    return ReleaseGateResult(gate_passed=not reasons, metrics=metrics, reasons=tuple(reasons))
```

Enumerate every `AttemptStarted` in the supplied ledger for each evidence-bound run/candidate, project every
attempt, require the evidence attempt-ID set and projection hashes to match that complete ledger set exactly,
and derive attempt counts, latency and revision lineage only from those projections. Reject `RUNNING`,
`UNKNOWN_AFTER_CRASH`, missing terminal sequences, unexpected run/candidate identities, extra cases, missing
decisions, duplicate topic fingerprints, hash drift, over-budget revisions and any critical regression.

- [ ] **Step 4: Remove the caller-supplied aggregate Gate signature**

Update tests so no production call passes `topics`, `pages`, `better_or_equal_ratio`, `max_attempts_per_candidate`, `max_request_ms`, or `max_aesthetic_revisions` directly.

- [ ] **Step 5: Run all evaluation tests**

Run: `pytest -q tests/evaluation`

Expected: all evaluation tests pass and tampered evidence fails closed.

- [ ] **Step 6: Commit the evidence-driven Gate**

```bash
git add src/evaluation/v4_campaign_gate.py src/evaluation/v4_calibration.py src/evaluation/__init__.py tests/evaluation
git commit -m "feat: derive G4 gate from campaign evidence"
```

---

### Task 5: Add a v4 visual-only graph entry and frozen-source seed

**Files:**
- Modify: `src/editorial_carousel/graph_common.py`
- Modify: `src/graph_v4.py`
- Modify: `src/nodes/v4/shadow_writer.py`
- Create: `tests/integration/test_v4_campaign_entry.py`
- Modify: `tests/test_graph_v4.py`

**Interfaces:**
- Produces: `create_graph_v4(checkpointer=None, checkpoint_path=DEFAULT_CHECKPOINT_PATH, *, entry_point: Literal["domain_router", "content_atomizer"] = "domain_router")`
- Produces: `build_campaign_initial_state(case: CampaignCaseV4, *, thread_id: str) -> dict[str, Any]`
- Consumes: `CampaignCaseV4.source_contract_path` and verified source-contract bytes

- [ ] **Step 1: Write failing graph-entry and no-v3-load tests**

```python
def test_campaign_graph_starts_at_content_atomizer(monkeypatch, campaign_case):
    calls = []
    install_content_nodes(monkeypatch, calls)
    graph = create_graph_v4(checkpointer=InMemorySaver(), entry_point="content_atomizer")
    graph.invoke(build_campaign_initial_state(campaign_case, thread_id="case-01-run"), config("case-01-run"))
    assert calls[0] == "content_atomizer"
    assert "domain_router" not in calls
    assert "assembler" not in calls


def test_campaign_entry_never_imports_or_builds_v3_graph(monkeypatch, campaign_case):
    monkeypatch.setattr("src.graph.create_graph", lambda *args, **kwargs: pytest.fail("v3 graph loaded"))
    graph = create_graph_v4(checkpointer=InMemorySaver(), entry_point="content_atomizer")
    graph.invoke(build_campaign_initial_state(campaign_case, thread_id="case-01-run"), config("case-01-run"))
```

- [ ] **Step 2: Run the entry tests and verify they fail on the fixed domain entry point**

Run: `pytest -q tests/integration/test_v4_campaign_entry.py tests/test_graph_v4.py`

Expected: campaign starts at `domain_router` or the new keyword is rejected.

- [ ] **Step 3: Make the shared content-chain entry optional**

Keep the existing node and edge registration body exactly as it is and replace only the unconditional final
entry-point call with:

```python
def add_content_chain(builder, *, set_entry_point: bool = True) -> None:
    # Existing builder.add_node/add_edge statements remain above this branch.
    if set_entry_point:
        builder.set_entry_point("domain_router")
```

In `create_graph_v4`, validate `entry_point`, call
`add_content_chain(builder, set_entry_point=entry_point == "domain_router")`, add all v4 nodes, and then call
`builder.set_entry_point("content_atomizer")` only for the campaign variant.

- [ ] **Step 4: Build the exact shadow seed and propagate its source case ID**

```python
def build_campaign_initial_state(case, *, thread_id):
    package = read_verified_source_contract(case)
    return {
        "run_id": thread_id,
        "run_mode": "shadow",
        "source_run_id": case.case_id,
        "candidate_id": "candidate-1",
        "revision_id": "revision-1",
        "revision": 1,
        "publish_package": package,
        "current_node": None,
    }
```

Update `shadow_writer_node` to pass `source_run_id=source_run_id or state.get("source_run_id")` to the exporter, so the shadow manifest is bound to the frozen case without a v3 run ID.

- [ ] **Step 5: Run graph-entry and existing v4 workflow tests**

Run: `pytest -q tests/integration/test_v4_campaign_entry.py tests/test_graph_v4.py tests/integration/test_v4_workflow.py`

Expected: the normal graph still starts at `domain_router`; campaign starts at `content_atomizer`; both terminals remain isolated.

- [ ] **Step 6: Commit the v4-native campaign entry**

```bash
git add src/editorial_carousel/graph_common.py src/graph_v4.py src/nodes/v4/shadow_writer.py tests/test_graph_v4.py tests/integration/test_v4_campaign_entry.py
git commit -m "feat: seed v4 shadow from frozen content"
```

---

### Task 6: Permit hash-bound Human Review for shadow runs

**Files:**
- Modify: `main.py`
- Modify: `tests/test_main.py`
- Modify: `docs/evaluations/llm_scene_v4/G4-campaign-runbook.md`

**Interfaces:**
- Consumes: existing `run_v4_review_cli(...)` and graph-free checkpoint loader
- Produces: the same show/submit/verify operations for v4 `production` and `shadow` runs in `WAITING_HUMAN`

- [ ] **Step 1: Replace the shadow-rejection test with an authorization test**

```python
def test_v4_review_cli_accepts_waiting_shadow_run(tmp_path, monkeypatch):
    main = _load_main(monkeypatch)
    registry, workspace = waiting_v4_review(tmp_path, run_mode="shadow")
    loaded = []
    result = main.run_v4_review_cli(
        main.parse_cli_args(["--review-show", "shadow-thread"]),
        registry,
        workspace_loader=lambda run: loaded.append(run.run_mode) or workspace,
    )
    assert result is workspace
    assert loaded == ["shadow"]
```

- [ ] **Step 2: Run the focused test and verify current policy rejects shadow**

Run: `pytest -q tests/test_main.py -k 'review_cli and shadow'`

Expected: failure with `local review operations do not accept shadow runs`.

- [ ] **Step 3: Remove only the run-mode rejection**

Keep all existing checks for exact `llm_scene_v4`, `WAITING_HUMAN/awaiting_review`, checkpoint identity, workspace reference, append-only decision and byte verification. Do not add a campaign bypass or accept v3 runs.

- [ ] **Step 4: Run all review CLI and shadow-isolation tests**

Run: `pytest -q tests/test_main.py -k review tests/review tests/integration/test_v4_workflow.py tests/publishing/test_shadow_artifacts.py`

Expected: production and shadow review work; shadow still cannot reach memory or publish output.

- [ ] **Step 5: Commit the shadow-review seam**

```bash
git add main.py tests/test_main.py docs/evaluations/llm_scene_v4/G4-campaign-runbook.md
git commit -m "fix: enable verified review for v4 shadow runs"
```

---

### Task 7: Implement the credential-backed campaign runner and CLI

**Files:**
- Create: `src/evaluation/v4_campaign_runner.py`
- Create: `tests/evaluation/test_v4_campaign_runner.py`
- Modify: `tests/integration/render_v4_shadow_review.py`
- Create: `tests/integration/test_v4_campaign_cli.py`
- Modify: `src/evaluation/__init__.py`

**Interfaces:**
- Produces: `CampaignRunner.start_pending_cases() -> CampaignProgressV4`
- Produces: `CampaignRunner.collect_evidence() -> CampaignEvidenceV4`
- Produces: CLI `--campaign --manifest PATH --output PATH`
- Consumes: `RunRegistry`, `AttemptLedger`, `create_graph_v4(entry_point="content_atomizer")`, Tasks 1–6 contracts

- [ ] **Step 1: Write failing offline runner tests with injected graph/gateway**

```python
def test_runner_creates_only_v4_shadow_runs(valid_manifest, tmp_path):
    registry = RunRegistry(tmp_path / "runs.sqlite")
    driver = FakeCampaignGraphDriver(waiting=True)
    progress = CampaignRunner(valid_manifest, registry=registry, graph_driver=driver, output_root=tmp_path / "campaign").start_pending_cases()
    assert progress.waiting_human == 10
    assert {run.workflow_version for run in registry.list_recent(20)} == {"llm_scene_v4"}
    assert {run.run_mode for run in registry.list_recent(20)} == {"shadow"}


def test_runner_resume_does_not_duplicate_finished_case(valid_manifest, tmp_path):
    runner, driver = runner_with_one_completed_case(valid_manifest, tmp_path)
    runner.start_pending_cases()
    assert driver.starts_for("case-01") == 0


def test_campaign_cli_without_flag_never_constructs_live_runner(monkeypatch, tmp_path):
    monkeypatch.setattr(script, "CampaignRunner", lambda *args, **kwargs: pytest.fail("live runner constructed"))
    assert script.main(["--output", str(tmp_path)]) == 0
```

- [ ] **Step 2: Run runner/CLI tests and verify failure**

Run: `pytest -q tests/evaluation/test_v4_campaign_runner.py tests/integration/test_v4_campaign_cli.py`

Expected: collection fails because `CampaignRunner` is absent and campaign mode still returns 2.

- [ ] **Step 3: Implement idempotent per-case execution**

```python
class CampaignRunner:
    def start_pending_cases(self) -> CampaignProgressV4:
        self.manifest.validate_integrity()
        for case in self.manifest.cases:
            if self.case_store.is_terminal(case.case_id):
                continue
            run = self.registry.create_run(
                self.thread_id(case),
                workflow_version="llm_scene_v4",
                run_mode="shadow",
                execution_state="RUNNING",
            )
            self.graph_driver.start(run, build_campaign_initial_state(case, thread_id=run.thread_id))
            self.case_store.record_checkpoint_state(case.case_id, run)
        return self.case_store.progress()
```

The real graph driver uses the v4 visual-only graph and existing SQLite checkpointer. It records `WAITING_HUMAN`, terminal shadow bundle references and the original exception. An existing case record is append-only; retry requires a new campaign ID or explicit new candidate identity and cannot erase prior evidence.

- [ ] **Step 4: Extract attempt projections and terminal shadow evidence**

For each manifest case, read only Attempt Ledger events matching the recorded run/candidate IDs, project every
attempt with `AttemptLedger.projection`, and serialize each `AttemptEvidenceV4` as its attempt ID plus canonical
projection hash. Verify the shadow manifest/page hashes and count v4 pages. Unknown/open attempts remain in the
ledger set and fail the Gate; the Gate receives that same ledger explicitly and rejects any omitted reference.

- [ ] **Step 5: Replace the `return 2` branch with explicit real execution**

```python
if args.campaign:
    manifest = load_campaign_manifest(args.manifest, quality_manifest_path=MANIFEST_PATH)
    runner = CampaignRunner.production(manifest, output_root=args.output)
    progress = runner.start_pending_cases()
    print(progress.to_json())
    return 0 if progress.failed == 0 else 1
```

Require both `--campaign` and `--manifest`; reject `--cases` because manifest membership is authoritative. Validate `GEMINI_API_KEY` before creating any registry row or output directory.

- [ ] **Step 6: Run runner, CLI, shadow and gateway tests**

Run: `pytest -q tests/evaluation tests/integration/test_v4_campaign_cli.py tests/integration/test_v4_campaign_entry.py tests/publishing/test_shadow_artifacts.py tests/visual_ai/test_gateway.py`

Expected: offline fakes cover the complete lifecycle; no live provider is called.

- [ ] **Step 7: Commit the executable campaign runner**

```bash
git add src/evaluation/v4_campaign_runner.py src/evaluation/__init__.py tests/evaluation/test_v4_campaign_runner.py tests/integration/render_v4_shadow_review.py tests/integration/test_v4_campaign_cli.py
git commit -m "feat: execute v4 G4 shadow campaigns"
```

---

### Task 8: Freeze baseline bundles before v3 retirement

**Files:**
- Create: `src/evaluation/v4_baseline.py`
- Create: `tests/evaluation/test_v4_baseline.py`
- Create: `tests/integration/prepare_v4_g4_baselines.py`
- Modify: `src/evaluation/__init__.py`

**Interfaces:**
- Produces: `freeze_baseline_case(*, case_id: str, source_package: Mapping[str, Any], publish_bundle: Path, destination: Path) -> CampaignCaseV4`
- Produces: CLI `python tests/integration/prepare_v4_g4_baselines.py --input baseline-sources.json --output PATH`
- Consumes: one-time v3 run IDs or explicit source-package JSON plus their completed v3 publish bundles

- [ ] **Step 1: Write failing byte-freeze and no-checkpoint-runtime tests**

```python
def test_freeze_baseline_copies_source_and_every_page_with_hashes(v3_source, tmp_path):
    case = freeze_baseline_case(
        case_id="case-01",
        source_package=v3_source.publish_package,
        publish_bundle=v3_source.publish_bundle,
        destination=tmp_path / "baseline" / "case-01",
    )
    assert case.source_contract_sha256 == sha256_file(Path(case.source_contract_path))
    assert len(case.baseline_pages) == v3_source.page_count
    assert all(page.sha256 == sha256_file(Path(page.path)) for page in case.baseline_pages)


def test_campaign_loader_uses_frozen_case_after_checkpoint_is_unavailable(frozen_case, monkeypatch):
    monkeypatch.setattr("src.graph.create_graph", lambda *args, **kwargs: pytest.fail("v3 graph loaded"))
    assert read_verified_source_contract(frozen_case)["title"] == "冻结标题"
```

- [ ] **Step 2: Run baseline tests and verify the module is absent**

Run: `pytest -q tests/evaluation/test_v4_baseline.py`

Expected: collection fails because `src.evaluation.v4_baseline` does not exist.

- [ ] **Step 3: Implement atomic baseline freezing**

Parse `publish-attestation.json` as the existing `PublishAttestation` model, recompute its ten contract and page
hashes from the bundle, validate the source package with `resolve_publish_package_profile`, copy source JSON,
contact sheet and all pages into a staging directory, compute every byte hash, write the baseline manifest, and
atomically rename staging to the case destination. Reject an existing destination rather than overwriting it.

- [ ] **Step 4: Implement the one-time preparation CLI**

`baseline-sources.json` is an array whose entries have exactly `case_id`, `run_id`, and `publish_bundle`.
The CLI resolves the source package from the v3 checkpoint only during freezing, writes ten immutable case
directories and a draft `CampaignManifestV4`, then closes the v3 graph. The campaign runner never imports this
script or receives a run ID.

- [ ] **Step 5: Run baseline and campaign-loader tests**

Run: `pytest -q tests/evaluation/test_v4_baseline.py tests/evaluation/test_v4_campaign.py tests/integration/test_v4_campaign_entry.py`

Expected: frozen cases load after v3 graph access is disabled and all hashes still verify.

- [ ] **Step 6: Commit baseline freezing**

```bash
git add src/evaluation/v4_baseline.py src/evaluation/__init__.py tests/evaluation/test_v4_baseline.py tests/integration/prepare_v4_g4_baselines.py
git commit -m "feat: freeze v3 evidence for G4 comparison"
```

---

### Task 9: Build review decisions, aggregate evidence and sanitize the report

**Files:**
- Create: `src/evaluation/v4_campaign_report.py`
- Create: `tests/evaluation/test_v4_campaign_report.py`
- Modify: `tests/integration/render_v4_shadow_review.py`
- Modify: `docs/evaluations/llm_scene_v4/G4-campaign-runbook.md`

**Interfaces:**
- Produces: `write_blind_workspace(manifest: CampaignManifestV4, bundles: Mapping[str, tuple[VariantBundle, VariantBundle]], output_root: Path) -> BlindCampaignWorkspaceV4`
- Produces: `load_blind_decisions(workspace: BlindCampaignWorkspaceV4) -> tuple[BlindDecisionV4, ...]`
- Produces: `write_sanitized_report(result, path) -> Path`
- Consumes: private mapping only after every case decision is hash-locked

- [ ] **Step 1: Write failing decision-lock and report-sanitization tests**

```python
def test_identity_cannot_be_unsealed_before_all_decisions_are_locked(campaign_workspace):
    campaign_workspace.write_decision(decision_for("case-01"))
    with pytest.raises(ValueError, match="all campaign decisions"):
        campaign_workspace.unseal_identities()


def test_sanitized_report_contains_metrics_but_no_private_material(passed_gate, tmp_path):
    path = write_sanitized_report(passed_gate, tmp_path / "report.md")
    text = path.read_text("utf-8")
    assert "better-or-equal" in text
    assert "0.800" in text
    for forbidden in ("GEMINI_API_KEY", "identity.private", "llm_scene_v3", "/Users/"):
        assert forbidden not in text
```

- [ ] **Step 2: Run report tests and verify failure**

Run: `pytest -q tests/evaluation/test_v4_campaign_report.py`

Expected: collection fails because the report module does not exist.

- [ ] **Step 3: Implement append-only decisions and identity unsealing**

Write each decision with `open(path, "xb")`, include the blind payload hash, and reject a second terminal decision for the same case. Unseal private mappings only when the decision set exactly equals manifest case IDs and all decision hashes verify.

- [ ] **Step 4: Implement deterministic sanitized Markdown output**

The report includes campaign ID/date, reviewer role, threshold-versus-observed table, calibration result, Gate reasons, command/test evidence and approval status. It uses case IDs only; it excludes topic text, paths, provider payloads, run IDs and private A/B mappings.

- [ ] **Step 5: Run all G4 offline verification**

Run:

```bash
pytest -q tests/evaluation tests/integration/test_v4_campaign_cli.py tests/integration/test_v4_campaign_entry.py tests/integration/test_v4_workflow.py tests/review tests/publishing/test_shadow_artifacts.py
python -m compileall -q src tests/integration/render_v4_shadow_review.py
git diff --check
```

Expected: all tests pass, compilation exits 0, and diff check prints nothing.

- [ ] **Step 6: Commit reporting and the executable runbook**

```bash
git add src/evaluation/v4_campaign_report.py tests/evaluation/test_v4_campaign_report.py tests/integration/render_v4_shadow_review.py docs/evaluations/llm_scene_v4/G4-campaign-runbook.md
git commit -m "feat: produce auditable G4 campaign reports"
```

---

### Task 10: Prepare and execute the real G4 campaign

**Files:**
- Create locally, do not commit: `outputs/campaign/2026-09-04-g4-01/campaign-manifest.json`
- Create locally, do not commit: `outputs/campaign/2026-09-04-g4-01/baseline/`
- Create after human approval: `docs/evaluations/llm_scene_v4/2026-09-04-shadow-evaluation.md`

**Interfaces:**
- Consumes: completed Tasks 1–9 and ten frozen v3 baseline bundles
- Produces: an approved or rejected G4 report; G5 may start only on approval

- [ ] **Step 1: Extract and freeze ten baseline bundles before v3 retirement**

Create `outputs/campaign/2026-09-04-g4-01/baseline-sources.json` with ten exact source run IDs and publish
bundle paths, then run:

```bash
python tests/integration/prepare_v4_g4_baselines.py \
  --input outputs/campaign/2026-09-04-g4-01/baseline-sources.json \
  --output outputs/campaign/2026-09-04-g4-01
```

It must produce exactly ten unique beauty/skincare cases and verify every source-contract/page hash. If fewer
than ten valid packages exist, stop and request explicit approval before generating additional v3 baselines.

- [ ] **Step 2: Run the offline preflight**

Run:

```bash
python tests/integration/render_v4_shadow_review.py \
  --manifest outputs/campaign/2026-09-04-g4-01/campaign-manifest.json \
  --output outputs/campaign/2026-09-04-g4-01
```

Expected: manifest, baseline bytes, thresholds and public/private layout validate without a network call.

- [ ] **Step 3: Obtain explicit project-owner approval for live API cost**

Record the approved campaign ID, maximum ten-case scope and permitted providers in the local campaign journal. Do not infer approval from design or code approval.

- [ ] **Step 4: Start the credential-backed v4 campaign**

Run:

```bash
RUN_LIVE_VISUAL_AI_TESTS=1 python tests/integration/render_v4_shadow_review.py \
  --campaign \
  --manifest outputs/campaign/2026-09-04-g4-01/campaign-manifest.json \
  --output outputs/campaign/2026-09-04-g4-01
```

Expected: all ten v4 shadow runs either reach `WAITING_HUMAN` or preserve a specific failed-case record; no production storage changes.

- [ ] **Step 5: Complete hash-bound Human Review for every shadow run**

For each recorded run, assign its ID to `RUN_REF`, execute `python main.py --review-show "$RUN_REF"`, submit
the approved blind-review intent with `--review-submit`, then execute `python main.py --resume "$RUN_REF"`.
Verify the decision reference and terminal shadow manifest before moving to the next case.

- [ ] **Step 6: Complete blind scoring and evaluate the Gate**

Lock one carousel-level decision per case, unseal identities only after all decisions exist, collect evidence,
and run the report command documented in Task 9.

Expected: the report either proves every G4 threshold or records a No-Go with exact failed evidence. Never lower thresholds after seeing results.

- [ ] **Step 7: Commit only an approved sanitized report**

```bash
git add docs/evaluations/llm_scene_v4/2026-09-04-shadow-evaluation.md
git commit -m "docs: record approved llm scene v4 G4 evidence"
```

Do not commit `outputs/campaign/`, `outputs/shadow/`, model payloads, blind decisions or private mappings.
