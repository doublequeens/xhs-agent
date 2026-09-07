"""Ledger-backed evidence-derived G4 campaign release-gate coverage."""

from __future__ import annotations

import hashlib
import inspect
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.evaluation import v4_calibration
from src.evaluation.v4_campaign import (
    AttemptEvidenceV4,
    BaselinePageV4,
    BlindDecisionV4,
    BlindVariantIdentityV4,
    CampaignCaseEvidenceV4,
    CampaignEvidenceV4,
    CampaignManifestV4,
)
from src.evaluation.v4_campaign_gate import derive_campaign_metrics, evaluate_release_gate
from src.schemas.v4.runtime import AttemptStarted, canonical_json
from src.schemas.v4.revision import FailureFingerprintV4, RevisionEventV4
from src.visual_runtime.attempt_ledger import AttemptLedger


QUALITY_MANIFEST = Path(__file__).resolve().parents[1] / "fixtures" / "llm_scene_v4" / "quality_manifest.json"
UTC = timezone.utc


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _projection_sha256(ledger: AttemptLedger, attempt_id: str) -> str:
    return _sha256(canonical_json(ledger.projection(attempt_id).model_dump(mode="json")))


def _references(ledger: AttemptLedger, run_id: str, candidate_id: str) -> list[dict]:
    return [
        AttemptEvidenceV4.create(
            {"attempt_id": event.attempt_id, "projection_sha256": _projection_sha256(ledger, event.attempt_id)}
        ).model_dump(mode="json")
        for event in ledger.events()
        if isinstance(event, AttemptStarted)
        and (event.run_id, event.candidate_id) == (run_id, candidate_id)
    ]


def _append_attempt(
    ledger: AttemptLedger,
    case: CampaignCaseEvidenceV4,
    *,
    status: str,
    latency_ms: int = 1_000,
    revision_id: str | None = None,
    parent_revision_id: str | None = None,
) -> str:
    started_at = datetime(2026, 9, 5, 12, 0, tzinfo=UTC)
    prefix = f"revision-{case.case_id}"
    revision_id = revision_id or f"{prefix}-2"
    if parent_revision_id is None:
        parent_revision_id = f"{prefix}-1"
    started = ledger.start(
        AttemptStarted(
            run_id=case.run_id,
            workflow_version="llm_scene_v4",
            run_mode="shadow",
            candidate_id=case.candidate_id,
            revision_id=revision_id,
            parent_revision_id=parent_revision_id,
            node="visual_critic",
            page_ids=("page-1",),
            operation_kind="critic",
            attempt_number=99,
            request_fingerprint=_sha256(f"extra-{case.case_id}-{status}-{latency_ms}"),
            started_at=started_at,
            deadline_at=started_at + timedelta(seconds=120),
        )
    )
    if status == "RUNNING":
        return started.attempt_id
    if status == "UNKNOWN_AFTER_CRASH":
        ledger.reconcile_attempt(started.attempt_id, reconciled_at=started_at + timedelta(milliseconds=1))
        return started.attempt_id
    ledger.finish(
        started.attempt_id,
        status=status,
        completed_at=started_at + timedelta(milliseconds=latency_ms),
        latency_ms=latency_ms,
    )
    return started.attempt_id


def _revision_event(
    case_id: str,
    ordinal: int,
    *,
    candidate_id: str,
    target_layer: str = "AESTHETIC",
) -> RevisionEventV4:
    fingerprint = FailureFingerprintV4.create(
        node="V4_VISUAL_CRITIC" if target_layer == "AESTHETIC" else "V4_RENDER_QA",
        page_id=f"page-{ordinal}",
        failure_code=(
            "AESTHETIC_REVIEW_FAILED"
            if target_layer == "AESTHETIC"
            else "RENDER_OVERFLOW"
        ),
        affected_fragment_ids=(),
        geometry_region=None,
    )
    return RevisionEventV4.create(
        candidate_id=candidate_id,
        revision_id=f"repair-{case_id}-{ordinal}",
        prior_revision_id=(
            None if ordinal == 1 else f"repair-{case_id}-{ordinal - 1}"
        ),
        fingerprint=fingerprint,
        target_layer=target_layer,
        affected_pages=(fingerprint.page_id,),
        operation="REVIEW_AESTHETIC" if target_layer == "AESTHETIC" else "RERENDER",
    )


@pytest.fixture
def valid_campaign(tmp_path):
    ledgers: list[AttemptLedger] = []

    def build(
        *,
        topics: int = 10,
        v4_pages: int = 80,
        v4_wins: int = 8,
        attempts_per_candidate: int = 3,
        status: str = "SUCCESS",
        latency_ms: int = 1_000,
        aesthetic_revisions: int = 2,
        critical_regression: bool = False,
    ) -> tuple[CampaignManifestV4, CampaignEvidenceV4, dict, AttemptLedger]:
        quality_bytes = QUALITY_MANIFEST.read_bytes()
        quality = json.loads(quality_bytes.decode("utf-8"))
        ledger = AttemptLedger(tmp_path / f"attempts-{len(ledgers)}.sqlite")
        ledgers.append(ledger)
        manifest_cases, evidence_cases = [], []
        page_quotient, page_remainder = divmod(v4_pages, topics)
        for index in range(topics):
            case_id = f"case-{index + 1:02d}"
            fingerprint = _sha256(f"topic-{index + 1}")
            page = BaselinePageV4.create(
                {"page_id": "page-1", "path": f"baseline/{case_id}/page-1.png", "sha256": _sha256(f"baseline-{case_id}")}
            )
            manifest_cases.append(
                {
                    "case_id": case_id,
                    "domain": "beauty",
                    "subdomain": "skincare",
                    "topic_fingerprint": fingerprint,
                    "source_contract_path": f"baseline/{case_id}/source.json",
                    "source_contract_sha256": _sha256(f"source-{case_id}"),
                    "baseline_bundle_path": f"baseline/{case_id}",
                    "baseline_manifest_sha256": _sha256(f"manifest-{case_id}"),
                    "baseline_pages": [page.model_dump(mode="json")],
                }
            )
        manifest = CampaignManifestV4.create(
            {"campaign_id": "g4-gate-test", "thresholds_sha256": hashlib.sha256(quality_bytes).hexdigest(), "cases": manifest_cases}
        )
        ledger.bind_campaign(manifest.campaign_id, manifest.canonical_sha256)
        for index, manifest_case in enumerate(manifest.cases):
            page_count = page_quotient + (index < page_remainder)
            pages = [
                BaselinePageV4.create(
                    {"page_id": f"page-{number + 1}", "path": f"shadow/{manifest_case.case_id}/page-{number + 1}.png", "sha256": _sha256(f"v4-{manifest_case.case_id}-{number + 1}")}
                ).model_dump(mode="json")
                for number in range(page_count)
            ]
            v4_label = "A" if index % 2 == 0 else "B"
            v3_label = "B" if v4_label == "A" else "A"
            identity = BlindVariantIdentityV4.create({v4_label: "llm_scene_v4", v3_label: "llm_scene_v3"})
            winner = v4_label if index < v4_wins else v3_label
            decision = BlindDecisionV4.create(
                {"case_id": manifest_case.case_id, "decision": f"{winner}_BETTER", "blind_payload_sha256": _sha256(f"blind-{manifest_case.case_id}")}
            )
            run_id, candidate_id = f"run-{manifest_case.case_id}", "candidate-a"
            for revision_ordinal in range(1, aesthetic_revisions + 1):
                ledger.record_revision_event(
                    run_id,
                    _revision_event(
                        manifest_case.case_id,
                        revision_ordinal,
                        candidate_id=candidate_id,
                    ),
                )
            revisions = [(f"revision-{manifest_case.case_id}-0", None)] + [
                (f"revision-{manifest_case.case_id}-{revision}", f"revision-{manifest_case.case_id}-{revision - 1}")
                for revision in range(1, aesthetic_revisions + 1)
            ]
            for attempt_index in range(max(attempts_per_candidate, len(revisions))):
                revision_id, parent_revision_id = revisions[min(attempt_index, len(revisions) - 1)]
                started_at = datetime(2026, 9, 5, 10, 0, tzinfo=UTC) + timedelta(seconds=index * 100 + attempt_index)
                started = ledger.start(
                    AttemptStarted(
                        run_id=run_id,
                        workflow_version="llm_scene_v4",
                        run_mode="shadow",
                        candidate_id=candidate_id,
                        revision_id=revision_id,
                        parent_revision_id=parent_revision_id,
                        node="visual_critic",
                        page_ids=("page-1",),
                        operation_kind="critic",
                        attempt_number=attempt_index + 1,
                        request_fingerprint=_sha256(f"request-{manifest_case.case_id}-{attempt_index}"),
                        started_at=started_at,
                        deadline_at=started_at + timedelta(seconds=120),
                    )
                )
                if status == "RUNNING":
                    continue
                if status == "UNKNOWN_AFTER_CRASH":
                    ledger.reconcile_attempt(started.attempt_id, reconciled_at=started_at + timedelta(milliseconds=1))
                else:
                    ledger.finish(started.attempt_id, status=status, completed_at=started_at + timedelta(milliseconds=latency_ms), latency_ms=latency_ms)
            evidence_cases.append(
                {
                    "case_id": manifest_case.case_id,
                    "topic_fingerprint": manifest_case.topic_fingerprint,
                    "run_id": run_id,
                    "candidate_id": candidate_id,
                    "v4_pages": pages,
                    "attempts": _references(ledger, run_id, candidate_id),
                    "decision": decision.model_dump(mode="json"),
                    "blind_variant_identity": identity.model_dump(mode="json"),
                    "critical_regression_page_keys": [f"{manifest_case.case_id}:page-1"] if critical_regression and index == 0 else [],
                }
            )
        evidence = CampaignEvidenceV4.create(
            {"campaign_id": manifest.campaign_id, "campaign_manifest_sha256": manifest.canonical_sha256, "cases": evidence_cases}
        )
        return manifest, evidence, quality, ledger

    yield build
    for ledger in ledgers:
        ledger.close()


def _replace_case(evidence: CampaignEvidenceV4, index: int, **updates) -> CampaignEvidenceV4:
    payload = evidence.model_dump(mode="json")
    payload["cases"][index].update(updates)
    return CampaignEvidenceV4.create(payload)


def test_release_gate_derives_counts_ratio_and_budgets_from_ledger(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign(topics=10, v4_pages=80, v4_wins=8)
    result = evaluate_release_gate(quality, manifest, evidence, attempt_ledger=ledger)
    assert result.gate_passed is True
    assert result.metrics.topic_count == 10
    assert result.metrics.v4_page_count == 80
    assert result.metrics.better_or_equal_ratio == 0.8
    assert result.metrics.max_attempts_per_candidate == 3
    assert result.metrics.max_request_ms == 1_000
    assert result.metrics.max_aesthetic_revisions == 2


@pytest.mark.parametrize(("status", "expected"), [("RUNNING", "terminal"), ("UNKNOWN_AFTER_CRASH", "terminal")])
def test_release_gate_rejects_ledger_attempt_without_acceptable_terminal_event(valid_campaign, status, expected):
    manifest, evidence, quality, ledger = valid_campaign(status=status)
    result = evaluate_release_gate(quality, manifest, evidence, attempt_ledger=ledger)
    assert result.gate_passed is False
    assert any(expected in reason for reason in result.reasons)


@pytest.mark.parametrize("status", ["RUNNING", "UNKNOWN_AFTER_CRASH", "SUCCESS"])
def test_release_gate_rejects_coherently_rehashed_evidence_that_omits_ledger_attempt(valid_campaign, status):
    manifest, evidence, quality, ledger = valid_campaign()
    _append_attempt(ledger, evidence.cases[0], status=status, latency_ms=60_001 if status == "SUCCESS" else 1_000)
    result = evaluate_release_gate(quality, manifest, evidence, attempt_ledger=ledger)
    assert result.gate_passed is False
    assert any("exactly match" in reason for reason in result.reasons)


def test_omitted_overdeadline_ledger_attempt_still_contributes_to_derived_latency(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign()
    _append_attempt(ledger, evidence.cases[0], status="SUCCESS", latency_ms=60_001)

    result = evaluate_release_gate(quality, manifest, evidence, attempt_ledger=ledger)

    assert result.gate_passed is False
    assert result.metrics.max_request_ms == 60_001


def test_release_gate_rejects_projection_hash_drift(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign()
    attempts = [attempt.model_dump(mode="json") for attempt in evidence.cases[0].attempts]
    attempts[0]["projection_sha256"] = "0" * 64
    changed = _replace_case(evidence, 0, attempts=attempts)
    result = evaluate_release_gate(quality, manifest, changed, attempt_ledger=ledger)
    assert result.gate_passed is False
    assert any("projection_sha256" in reason for reason in result.reasons)


def test_release_gate_derives_revision_lineage_and_rejects_over_budget(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign(aesthetic_revisions=3)
    result = evaluate_release_gate(quality, manifest, evidence, attempt_ledger=ledger)
    assert result.gate_passed is False
    assert result.metrics.max_aesthetic_revisions == 3
    assert any("aesthetic" in reason for reason in result.reasons)


def test_release_gate_counts_only_canonical_aesthetic_revision_events(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign(aesthetic_revisions=2)
    case = evidence.cases[0]
    ledger.record_revision_event(
        case.run_id,
        _revision_event(
            case.case_id,
            3,
            candidate_id=case.candidate_id,
            target_layer="RENDER",
        ),
    )

    result = evaluate_release_gate(
        quality, manifest, evidence, attempt_ledger=ledger
    )

    assert len(ledger.revision_events(case.run_id, case.candidate_id)) == 3
    assert result.gate_passed is True
    assert result.metrics.max_aesthetic_revisions == 2


def test_release_gate_never_infers_aesthetic_budget_from_attempt_revision_ids(
    valid_campaign,
):
    manifest, evidence, quality, ledger = valid_campaign(aesthetic_revisions=0)
    case = evidence.cases[0]
    _append_attempt(
        ledger,
        case,
        status="SUCCESS",
        revision_id="attempt-only-child",
        parent_revision_id="attempt-only-root",
    )
    changed = _replace_case(
        evidence,
        0,
        attempts=_references(ledger, case.run_id, case.candidate_id),
    )

    result = evaluate_release_gate(
        quality, manifest, changed, attempt_ledger=ledger
    )

    assert result.gate_passed is True
    assert result.metrics.max_aesthetic_revisions == 0


@pytest.mark.filterwarnings("ignore:Pydantic serializer warnings:UserWarning")
def test_real_graph_third_aesthetic_revision_reaches_ledger_and_fails_gate(
    monkeypatch, tmp_path, valid_campaign
):
    from langgraph.checkpoint.memory import InMemorySaver

    import src.nodes as shared_nodes
    from src.graph_v4 import create_graph_v4
    from src.nodes.v4 import critic as v4critic
    from src.visual_ai.gateway import ProviderConfig, VisualLLMGateway
    from tests.integration.v4_harness import HarnessStopped, V4Harness

    manifest, evidence, quality, ledger = valid_campaign(aesthetic_revisions=0)
    case = evidence.cases[0]
    # Keep lazy imports for unrelated content/memory nodes outside this visual
    # boundary test; V4Harness replaces every one before the graph executes.
    for node_name in (
        "domain_router_node",
        "domain_confirmation_node",
        "retrieve_memory_node",
        "topic_signal_collector_node",
        "creative_brief_builder_node",
        "topic_ideator_node",
        "topic_diversity_filter_node",
        "angle_strategist_node",
        "novelty_guard_node",
        "virality_scorer_node",
        "evidence_brief_node",
        "outline_architect_node",
        "draft_writer_node",
        "title_lab_node",
        "title_ranker_node",
        "hashtag_node",
        "assembler_node",
        "r1_reflector_node",
        "r2_compliance_node",
        "decision_engine_node",
        "content_writer_node",
    ):
        monkeypatch.setitem(shared_nodes.__dict__, node_name, lambda *_args, **_kwargs: {})
    harness = V4Harness(monkeypatch, tmp_path / "graph", thread_id=case.run_id)
    harness._install_stubs(critic_passes=False)
    failed_critic = v4critic.aesthetic_critic_node
    critic_calls = 0

    def three_distinct_failures_then_stop(state, **kwargs):
        nonlocal critic_calls
        critic_calls += 1
        if critic_calls > 3:
            raise HarnessStopped("three durable revision events recorded")
        result = failed_critic(state, **kwargs)
        failures = result["normalized_failures_v4"]
        return {
            **result,
            "normalized_failures_v4": (failures[critic_calls - 1],),
        }

    monkeypatch.setattr(
        v4critic, "aesthetic_critic_node", three_distinct_failures_then_stop
    )
    gateway = VisualLLMGateway(
        worker=object(),
        ledger=ledger,
        provider_config=ProviderConfig(provider="fake", model="fake", api_key=""),
    )
    graph = create_graph_v4(
        checkpointer=InMemorySaver(), gateway=gateway
    )
    initial = {
        **harness.initial_state("shadow"),
        "run_id": case.run_id,
        "candidate_id": case.candidate_id,
    }

    with pytest.raises(HarnessStopped, match="three durable"):
        graph.invoke(initial, harness.config())

    events = ledger.revision_events(case.run_id, case.candidate_id)
    assert [event.target_layer for event in events] == [
        "AESTHETIC",
        "AESTHETIC",
        "AESTHETIC",
    ]
    result = evaluate_release_gate(
        quality, manifest, evidence, attempt_ledger=ledger
    )
    assert result.gate_passed is False
    assert result.metrics.max_aesthetic_revisions == 3
    assert any("aesthetic revisions" in reason for reason in result.reasons)


def test_release_gate_rejects_durable_revision_event_with_missing_parent(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign()
    case = evidence.cases[0]
    base = _revision_event(
        case.case_id, 3, candidate_id=case.candidate_id
    )
    orphan = RevisionEventV4.create(
        candidate_id=base.candidate_id,
        revision_id=base.revision_id,
        prior_revision_id="revision-missing",
        fingerprints=base.fingerprints,
        target_layer=base.target_layer,
        affected_pages=base.affected_pages,
        operation=base.operation,
        page_brief_set_sha256=base.page_brief_set_sha256,
        carousel_design_plan_sha256=base.carousel_design_plan_sha256,
        approved_grammar_alternatives=base.approved_grammar_alternatives,
    )
    ledger.connection.execute(
        "INSERT INTO visual_revision_events "
        "(run_id, candidate_id, revision_id, prior_revision_id, target_layer, "
        "canonical_sha256, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            case.run_id,
            orphan.candidate_id,
            orphan.revision_id,
            orphan.prior_revision_id,
            orphan.target_layer,
            orphan.canonical_sha256,
            canonical_json(orphan.model_dump(mode="json")),
        ),
    )

    result = evaluate_release_gate(quality, manifest, evidence, attempt_ledger=ledger)

    assert result.gate_passed is False
    assert any("parent lineage" in reason for reason in result.reasons)


def test_release_gate_distinguishes_missing_revision_evidence_from_empty_history(
    valid_campaign,
):
    manifest, evidence, quality, ledger = valid_campaign(aesthetic_revisions=0)
    ledger.connection.execute("DROP TABLE visual_revision_events")

    result = evaluate_release_gate(
        quality, manifest, evidence, attempt_ledger=ledger
    )

    assert result.gate_passed is False
    assert any("revision evidence" in reason for reason in result.reasons)


def test_release_gate_rejects_tampered_decision_hash(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign(v4_wins=10)
    case = evidence.cases[0]
    assert case.decision is not None
    changed = evidence.model_copy(update={"cases": (case.model_copy(update={"decision": case.decision.model_copy(update={"decision": "B_BETTER"})}), *evidence.cases[1:])})
    with pytest.raises(ValueError, match="canonical_sha256"):
        evaluate_release_gate(quality, manifest, changed, attempt_ledger=ledger)


def test_release_gate_rejects_low_pages_ratio_and_critical_regression(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign(v4_pages=70, v4_wins=7, critical_regression=True)
    result = evaluate_release_gate(quality, manifest, evidence, attempt_ledger=ledger)
    assert result.gate_passed is False
    assert result.metrics.critical_regression_count == 1
    assert any("70 v4 pages" in reason for reason in result.reasons)
    assert any("better-or-equal" in reason for reason in result.reasons)
    assert any("critical" in reason for reason in result.reasons)


def test_release_gate_rejects_critical_issue_recorded_by_blind_decision(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign()
    case = evidence.cases[0]
    assert case.decision is not None
    decision = BlindDecisionV4.create(
        {
            "case_id": case.case_id,
            "decision": "A_BETTER",
            "blind_payload_sha256": case.decision.blind_payload_sha256,
            "critical_page_issues": ["unpublishable cover"],
        }
    )
    changed = _replace_case(evidence, 0, decision=decision.model_dump(mode="json"))

    result = evaluate_release_gate(quality, manifest, changed, attempt_ledger=ledger)

    assert result.gate_passed is False
    assert result.metrics.critical_regressions == ("unpublishable cover",)


def test_gate_attributes_anonymous_critical_issue_to_v4_after_unseal(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign()
    case = evidence.cases[0]
    assert case.decision is not None and case.blind_variant_identity is not None
    v4_label = "A" if case.blind_variant_identity.A == "llm_scene_v4" else "B"
    decision = BlindDecisionV4.create(
        {
            "case_id": case.case_id,
            "decision": case.decision.decision,
            "blind_payload_sha256": case.decision.blind_payload_sha256,
            "critical_page_issues": [f"{v4_label}:1"],
        }
    )

    result = evaluate_release_gate(
        quality,
        manifest,
        _replace_case(evidence, 0, decision=decision.model_dump(mode="json")),
        attempt_ledger=ledger,
    )

    assert result.gate_passed is False
    assert result.metrics.critical_regressions == (f"{case.case_id}:{case.v4_pages[0].page_id}",)


def test_gate_does_not_count_anonymous_v3_issue_as_v4_regression(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign()
    case = evidence.cases[0]
    assert case.decision is not None and case.blind_variant_identity is not None
    v3_label = "A" if case.blind_variant_identity.A == "llm_scene_v3" else "B"
    decision = BlindDecisionV4.create(
        {
            "case_id": case.case_id,
            "decision": case.decision.decision,
            "blind_payload_sha256": case.decision.blind_payload_sha256,
            "critical_page_issues": [f"{v3_label}:1"],
        }
    )

    result = evaluate_release_gate(
        quality,
        manifest,
        _replace_case(evidence, 0, decision=decision.model_dump(mode="json")),
        attempt_ledger=ledger,
    )

    assert result.gate_passed is True
    assert result.metrics.critical_regressions == ()


def test_gate_fails_closed_on_out_of_range_anonymous_critical_issue(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign()
    case = evidence.cases[0]
    assert case.decision is not None
    decision = BlindDecisionV4.create(
        {
            "case_id": case.case_id,
            "decision": case.decision.decision,
            "blind_payload_sha256": case.decision.blind_payload_sha256,
            "critical_page_issues": ["A:999"],
        }
    )

    result = evaluate_release_gate(
        quality,
        manifest,
        _replace_case(evidence, 0, decision=decision.model_dump(mode="json")),
        attempt_ledger=ledger,
    )

    assert result.gate_passed is False
    assert any("anonymous critical page" in failure for failure in result.metrics.integrity_failures)


def test_coherently_rehashed_private_mapping_changes_derived_v4_outcome(valid_campaign):
    manifest, evidence, _quality, ledger = valid_campaign(v4_wins=8)
    before = derive_campaign_metrics(manifest, evidence, attempt_ledger=ledger)
    identity = evidence.cases[0].blind_variant_identity
    assert identity is not None
    changed = _replace_case(evidence, 0, blind_variant_identity=BlindVariantIdentityV4.create({"A": identity.B, "B": identity.A}).model_dump(mode="json"))
    after = derive_campaign_metrics(manifest, changed, attempt_ledger=ledger)
    assert before.better_or_equal_ratio == 0.8
    assert after.better_or_equal_ratio == 0.7


def test_gate_rejects_extra_case_before_reading_ledger(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign()
    payload = evidence.cases[0].model_dump(mode="json")
    payload.update(
        case_id="extra-case",
        topic_fingerprint=_sha256("extra-topic"),
        run_id="run-extra-case",
        candidate_id="candidate-extra-case",
    )
    payload["decision"] = BlindDecisionV4.create(
        {
            "case_id": "extra-case",
            "decision": "A_BETTER",
            "blind_payload_sha256": _sha256("blind-extra-case"),
        }
    ).model_dump(mode="json")
    extra_case = CampaignCaseEvidenceV4.create(payload)
    changed = CampaignEvidenceV4.create(
        {
            **evidence.model_dump(mode="json", exclude={"canonical_sha256"}),
            "cases": [
                *[case.model_dump(mode="json") for case in evidence.cases],
                extra_case.model_dump(mode="json"),
            ],
        }
    )

    with pytest.raises(ValueError, match="exactly match"):
        evaluate_release_gate(quality, manifest, changed, attempt_ledger=ledger)


def test_gate_rejects_threshold_hash_or_caller_quality_manifest_drift(valid_campaign):
    manifest, evidence, quality, ledger = valid_campaign()
    weakened_quality = json.loads(json.dumps(quality))
    weakened_quality["campaign"]["min_pages"] = 1
    with pytest.raises(ValueError, match="trusted"):
        evaluate_release_gate(weakened_quality, manifest, evidence, attempt_ledger=ledger)


def test_release_gate_requires_keyword_only_ledger_and_no_aggregate_overrides():
    signature = inspect.signature(evaluate_release_gate)
    assert tuple(signature.parameters) == ("quality_manifest", "campaign_manifest", "evidence", "attempt_ledger")
    assert signature.parameters["attempt_ledger"].kind is inspect.Parameter.KEYWORD_ONLY
    assert not hasattr(v4_calibration, "evaluate_release_gate")
