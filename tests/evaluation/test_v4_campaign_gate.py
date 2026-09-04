"""Evidence-derived G4 campaign release-gate coverage."""

from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path

import pytest

from src.evaluation import v4_calibration
from src.evaluation.v4_campaign import (
    BaselinePageV4,
    BlindDecisionV4,
    BlindVariantIdentityV4,
    CampaignCaseEvidenceV4,
    CampaignEvidenceV4,
    CampaignManifestV4,
)
from src.evaluation.v4_campaign_gate import (
    derive_campaign_metrics,
    evaluate_release_gate,
)


QUALITY_MANIFEST = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "llm_scene_v4"
    / "quality_manifest.json"
)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@pytest.fixture
def valid_campaign():
    def build(
        *,
        topics: int = 10,
        v4_pages: int = 80,
        v4_wins: int = 8,
        attempts_per_candidate: int = 1,
        status: str = "SUCCESS",
        latency_ms: int = 1_000,
        aesthetic_revisions: int = 2,
        critical_regression: bool = False,
    ) -> tuple[CampaignManifestV4, CampaignEvidenceV4, dict]:
        quality_bytes = QUALITY_MANIFEST.read_bytes()
        quality = json.loads(quality_bytes.decode("utf-8"))
        manifest_cases = []
        evidence_cases = []
        page_quotient, page_remainder = divmod(v4_pages, topics)
        for index in range(topics):
            case_id = f"case-{index + 1:02d}"
            topic_fingerprint = _sha256(f"topic-{index + 1}")
            baseline_page = BaselinePageV4.create(
                {
                    "page_id": "page-1",
                    "path": f"baseline/{case_id}/page-1.png",
                    "sha256": _sha256(f"baseline-{case_id}"),
                }
            )
            manifest_cases.append(
                {
                    "case_id": case_id,
                    "domain": "beauty",
                    "subdomain": "skincare",
                    "topic_fingerprint": topic_fingerprint,
                    "source_contract_path": f"baseline/{case_id}/source.json",
                    "source_contract_sha256": _sha256(f"source-{case_id}"),
                    "baseline_bundle_path": f"baseline/{case_id}",
                    "baseline_manifest_sha256": _sha256(f"manifest-{case_id}"),
                    "baseline_pages": [baseline_page.model_dump(mode="json")],
                }
            )

        manifest = CampaignManifestV4.create(
            {
                "campaign_id": "g4-gate-test",
                "thresholds_sha256": hashlib.sha256(quality_bytes).hexdigest(),
                "cases": manifest_cases,
            }
        )
        for index, manifest_case in enumerate(manifest.cases):
            case_page_count = page_quotient + (index < page_remainder)
            pages = [
                BaselinePageV4.create(
                    {
                        "page_id": f"page-{page_index + 1}",
                        "path": f"shadow/{manifest_case.case_id}/page-{page_index + 1}.png",
                        "sha256": _sha256(
                            f"v4-{manifest_case.case_id}-{page_index + 1}"
                        ),
                    }
                ).model_dump(mode="json")
                for page_index in range(case_page_count)
            ]
            v4_label = "A" if index % 2 == 0 else "B"
            v3_label = "B" if v4_label == "A" else "A"
            identity = BlindVariantIdentityV4.create(
                {v4_label: "llm_scene_v4", v3_label: "llm_scene_v3"}
            )
            winner = v4_label if index < v4_wins else v3_label
            decision = BlindDecisionV4.create(
                {
                    "case_id": manifest_case.case_id,
                    "decision": f"{winner}_BETTER",
                    "blind_payload_sha256": _sha256(
                        f"blind-{manifest_case.case_id}"
                    ),
                }
            )
            run_id = f"run-{manifest_case.case_id}"
            candidate_id = f"candidate-{manifest_case.case_id}"
            attempts = [
                {
                    "attempt_id": f"attempt-{manifest_case.case_id}-{attempt_index + 1}",
                    "run_id": run_id,
                    "candidate_id": candidate_id,
                    "status": status,
                    "latency_ms": latency_ms,
                }
                for attempt_index in range(attempts_per_candidate)
            ]
            critical_keys = (
                [f"{manifest_case.case_id}:page-1"]
                if critical_regression and index == 0
                else []
            )
            evidence_cases.append(
                {
                    "case_id": manifest_case.case_id,
                    "topic_fingerprint": manifest_case.topic_fingerprint,
                    "run_id": run_id,
                    "candidate_id": candidate_id,
                    "v4_pages": pages,
                    "attempts": attempts,
                    "aesthetic_revision_count": aesthetic_revisions,
                    "decision": decision.model_dump(mode="json"),
                    "blind_variant_identity": identity.model_dump(mode="json"),
                    "critical_regression_page_keys": critical_keys,
                }
            )
        evidence = CampaignEvidenceV4.create(
            {
                "campaign_id": manifest.campaign_id,
                "campaign_manifest_sha256": manifest.canonical_sha256,
                "cases": evidence_cases,
            }
        )
        return manifest, evidence, quality

    return build


def _replace_case(
    evidence: CampaignEvidenceV4, index: int, **updates
) -> CampaignEvidenceV4:
    payload = evidence.model_dump(mode="json")
    payload["cases"][index].update(updates)
    return CampaignEvidenceV4.create(payload)


def test_release_gate_derives_counts_and_ratio_from_cases(valid_campaign):
    manifest, evidence, quality = valid_campaign(topics=10, v4_pages=80, v4_wins=8)

    result = evaluate_release_gate(quality, manifest, evidence)

    assert result.gate_passed is True
    assert result.metrics.topic_count == 10
    assert result.metrics.v4_page_count == 80
    assert result.metrics.better_or_equal_ratio == 0.8
    assert result.metrics.max_attempts_per_candidate == 1
    assert result.metrics.max_request_ms == 1_000
    assert result.metrics.max_aesthetic_revisions == 2


def test_release_gate_rejects_tampered_decision_hash(valid_campaign):
    manifest, evidence, quality = valid_campaign(v4_wins=10)
    case = evidence.cases[0]
    assert case.decision is not None
    changed_decision = case.decision.model_copy(update={"decision": "B_BETTER"})
    changed_case = case.model_copy(update={"decision": changed_decision})
    changed = evidence.model_copy(
        update={"cases": (changed_case, *evidence.cases[1:])}
    )

    with pytest.raises(ValueError, match="canonical_sha256"):
        evaluate_release_gate(quality, manifest, changed)


@pytest.mark.parametrize("status", ["RUNNING", "UNKNOWN_AFTER_CRASH", "NOT_A_STATUS"])
def test_release_gate_rejects_attempt_without_known_terminal_evidence(
    valid_campaign, status
):
    manifest, evidence, quality = valid_campaign(status=status)

    result = evaluate_release_gate(quality, manifest, evidence)

    assert result.gate_passed is False
    assert any("terminal" in reason for reason in result.reasons)


def test_release_gate_rejects_missing_attempt_or_decision(valid_campaign):
    manifest, evidence, quality = valid_campaign()
    without_attempts = _replace_case(evidence, 0, attempts=[])
    without_decision = _replace_case(evidence, 0, decision=None)

    attempt_result = evaluate_release_gate(quality, manifest, without_attempts)
    decision_result = evaluate_release_gate(quality, manifest, without_decision)

    assert attempt_result.gate_passed is False
    assert any("terminal attempt" in reason for reason in attempt_result.reasons)
    assert decision_result.gate_passed is False
    assert any("decision" in reason for reason in decision_result.reasons)


def test_release_gate_rejects_attempt_identity_budget_latency_and_revision_overflow(
    valid_campaign,
):
    manifest, evidence, quality = valid_campaign(
        attempts_per_candidate=15,
        latency_ms=60_001,
        aesthetic_revisions=3,
    )
    attempt_payloads = [
        attempt.model_dump(mode="json") for attempt in evidence.cases[0].attempts
    ]
    attempt_payloads[0]["candidate_id"] = "unexpected-candidate"
    changed = _replace_case(evidence, 0, attempts=attempt_payloads)

    result = evaluate_release_gate(quality, manifest, changed)

    assert result.gate_passed is False
    assert any("unexpected run/candidate" in reason for reason in result.reasons)
    assert any("15 attempts" in reason for reason in result.reasons)
    assert any("60000" in reason for reason in result.reasons)
    assert any("aesthetic" in reason for reason in result.reasons)


def test_release_gate_rejects_low_pages_ratio_and_any_critical_regression(
    valid_campaign,
):
    manifest, evidence, quality = valid_campaign(
        v4_pages=70,
        v4_wins=7,
        critical_regression=True,
    )

    result = evaluate_release_gate(quality, manifest, evidence)

    assert result.gate_passed is False
    assert result.metrics.critical_regression_count == 1
    assert any("70 v4 pages" in reason for reason in result.reasons)
    assert any("better-or-equal" in reason for reason in result.reasons)
    assert any("critical" in reason for reason in result.reasons)


def test_release_gate_rejects_critical_issue_recorded_by_the_blind_decision(
    valid_campaign,
):
    manifest, evidence, quality = valid_campaign()
    case = evidence.cases[0]
    decision = BlindDecisionV4.create(
        {
            "case_id": case.case_id,
            "decision": "A_BETTER",
            "blind_payload_sha256": case.decision.blind_payload_sha256,
            "critical_page_issues": ["unpublishable cover"],
        }
    )
    changed = _replace_case(
        evidence, 0, decision=decision.model_dump(mode="json")
    )

    result = evaluate_release_gate(quality, manifest, changed)

    assert result.gate_passed is False
    assert result.metrics.critical_regressions == ("unpublishable cover",)


def test_coherently_rehashed_private_mapping_changes_derived_v4_outcome(
    valid_campaign,
):
    manifest, evidence, _quality = valid_campaign(v4_wins=8)
    before = derive_campaign_metrics(manifest, evidence)
    identity = evidence.cases[0].blind_variant_identity
    assert identity is not None
    swapped = BlindVariantIdentityV4.create({"A": identity.B, "B": identity.A})
    changed = _replace_case(
        evidence, 0, blind_variant_identity=swapped.model_dump(mode="json")
    )

    after = derive_campaign_metrics(manifest, changed)

    assert before.better_or_equal_ratio == 0.8
    assert after.better_or_equal_ratio == 0.7


def test_gate_requires_private_mapping_and_exact_manifest_case_set(valid_campaign):
    manifest, evidence, quality = valid_campaign()
    with pytest.raises(ValueError, match="private A/B identity"):
        _replace_case(evidence, 0, blind_variant_identity=None)

    extra_payload = evidence.cases[0].model_dump(mode="json")
    extra_payload.update(
        case_id="extra-case",
        topic_fingerprint=_sha256("extra-topic"),
        run_id="run-extra-case",
        candidate_id="candidate-extra-case",
        critical_regression_page_keys=[],
    )
    extra_payload["decision"] = BlindDecisionV4.create(
        {
            "case_id": "extra-case",
            "decision": "A_BETTER",
            "blind_payload_sha256": _sha256("blind-extra-case"),
        }
    ).model_dump(mode="json")
    for attempt in extra_payload["attempts"]:
        attempt.update(run_id="run-extra-case", candidate_id="candidate-extra-case")
    extra_case = CampaignCaseEvidenceV4.create(extra_payload)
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
        evaluate_release_gate(quality, manifest, changed)


def test_gate_rejects_threshold_hash_or_caller_quality_manifest_drift(valid_campaign):
    manifest, evidence, quality = valid_campaign()
    weakened_quality = json.loads(json.dumps(quality))
    weakened_quality["campaign"]["min_pages"] = 1
    with pytest.raises(ValueError, match="trusted"):
        evaluate_release_gate(weakened_quality, manifest, evidence)

    changed_manifest = CampaignManifestV4.create(
        {
            **manifest.model_dump(mode="json", exclude={"canonical_sha256"}),
            "thresholds_sha256": "0" * 64,
        }
    )
    changed_evidence = CampaignEvidenceV4.create(
        {
            **evidence.model_dump(mode="json", exclude={"canonical_sha256"}),
            "campaign_manifest_sha256": changed_manifest.canonical_sha256,
        }
    )
    with pytest.raises(ValueError, match="thresholds_sha256"):
        evaluate_release_gate(quality, changed_manifest, changed_evidence)


def test_release_gate_exposes_no_caller_supplied_aggregate_overrides():
    assert tuple(inspect.signature(evaluate_release_gate).parameters) == (
        "quality_manifest",
        "campaign_manifest",
        "evidence",
    )
    assert not hasattr(v4_calibration, "evaluate_release_gate")
