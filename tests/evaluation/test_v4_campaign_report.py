"""Hash-locked blind workspace and sanitized G4 report coverage."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import src.evaluation.v4_campaign_report as campaign_report
from src.evaluation.v4_calibration import CalibrationResult
from src.evaluation.v4_campaign import (
    BlindDecisionV4,
    CampaignCaseV4,
    CampaignEvidenceV4,
    CampaignManifestV4,
)
from src.evaluation.v4_campaign_gate import (
    CampaignMetricsV4,
    CampaignThresholdsV4,
    ReleaseGateResult,
)
from src.evaluation.v4_campaign_report import (
    CampaignReportResultV4,
    VerificationCommandEvidenceV4,
    VerificationEvidenceV4,
    bind_blind_review_evidence,
    load_blind_decisions,
    load_blind_workspace,
    write_blind_workspace,
    write_sanitized_report,
)
from src.evaluation.v4_campaign_runner import CampaignRunner
from src.evaluation.v4_comparison import VariantBundle, VariantPage


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _png(path: Path, colour: tuple[int, int, int]) -> bytes:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (12, 16), colour).save(path, format="PNG")
    return path.read_bytes()


@pytest.fixture
def campaign_inputs(tmp_path: Path):
    cases = []
    bundles = {}
    for ordinal in range(1, 11):
        case_id = f"case-{ordinal:02d}"
        baseline_root = tmp_path / "baseline" / case_id
        baseline_page = baseline_root / "pages" / "page-1.png"
        baseline_bytes = _png(baseline_page, (ordinal, 10, 20))
        baseline_contact = baseline_root / "contact-sheet.png"
        _png(baseline_contact, (ordinal, 20, 30))
        source = baseline_root / "source-contract.json"
        source.write_text("{}", encoding="utf-8")
        baseline_manifest = baseline_root / "baseline-manifest.json"
        baseline_manifest.write_text(
            json.dumps(
                {
                    "case_id": case_id,
                    "source_contract_sha256": _sha256(source.read_bytes()),
                    "pages": [
                        {
                            "page_id": "page-1",
                            "path": "pages/page-1.png",
                            "sha256": _sha256(baseline_bytes),
                        }
                    ],
                    "contact_sheet": {
                        "path": "contact-sheet.png",
                        "sha256": _sha256(baseline_contact.read_bytes()),
                    },
                },
                sort_keys=True,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        case = CampaignCaseV4.create(
            {
                "case_id": case_id,
                "domain": "beauty",
                "subdomain": "skincare",
                "topic_fingerprint": _sha256(case_id.encode()),
                "source_contract_path": str(source),
                "source_contract_sha256": _sha256(source.read_bytes()),
                "baseline_bundle_path": str(baseline_root),
                "baseline_manifest_sha256": _sha256(baseline_manifest.read_bytes()),
                "baseline_pages": [
                    {
                        "page_id": "page-1",
                        "path": str(baseline_page),
                        "sha256": _sha256(baseline_bytes),
                    }
                ],
            }
        )
        cases.append(case)

        shadow_root = tmp_path / "shadow" / case_id
        shadow_page = shadow_root / "pages" / "page-v4.png"
        _png(shadow_page, (ordinal, 30, 40))
        shadow_contact = shadow_root / "contact-sheet.png"
        _png(shadow_contact, (ordinal, 40, 50))
        bundles[case_id] = (
            VariantBundle(
                "llm_scene_v3",
                f"private topic {ordinal}",
                (VariantPage("page-1", baseline_page, True),),
                baseline_contact,
                999,
                999999,
                99,
            ),
            VariantBundle(
                "llm_scene_v4",
                f"private topic {ordinal}",
                (VariantPage("page-v4", shadow_page, True),),
                shadow_contact,
                999,
                999999,
                99,
            ),
        )
    manifest = CampaignManifestV4.create(
        {
            "campaign_id": "g4-report-test",
            "thresholds_sha256": "a" * 64,
            "cases": [case.model_dump(mode="json") for case in cases],
        }
    )
    return manifest, bundles


@pytest.fixture
def campaign_workspace(campaign_inputs, tmp_path):
    manifest, bundles = campaign_inputs
    return write_blind_workspace(manifest, bundles, tmp_path / "comparison")


def _decision(workspace, case_id: str, *, issues: tuple[str, ...] = ()) -> BlindDecisionV4:
    return BlindDecisionV4.create(
        {
            "case_id": case_id,
            "decision": "EQUAL",
            "blind_payload_sha256": workspace.blind_payload_sha256(case_id),
            "critical_page_issues": issues,
        }
    )


def test_identity_cannot_be_unsealed_before_all_decisions_are_locked(campaign_workspace):
    campaign_workspace.write_decision(_decision(campaign_workspace, "case-01"))

    with pytest.raises(ValueError, match="all campaign decisions"):
        campaign_workspace.unseal_identities()


def test_all_decisions_unseal_only_hash_bound_identities(campaign_workspace):
    for case_id in campaign_workspace.case_ids:
        campaign_workspace.write_decision(_decision(campaign_workspace, case_id))

    decisions = load_blind_decisions(campaign_workspace)
    identities = campaign_workspace.unseal_identities()

    assert tuple(decision.case_id for decision in decisions) == campaign_workspace.case_ids
    assert tuple(identities) == campaign_workspace.case_ids
    assert all(set(identity.model_dump(exclude={"canonical_sha256"}).values()) == {"llm_scene_v3", "llm_scene_v4"} for identity in identities.values())
    public_text = "\n".join(
        path.read_text("utf-8")
        for path in campaign_workspace.public_root.rglob("*.json")
    )
    assert "llm_scene" not in public_text
    assert "private topic" not in public_text
    assert str(campaign_workspace.root.parent) not in public_text


def test_decisions_are_exclusive_and_validate_anonymous_page_membership(campaign_workspace):
    decision = _decision(campaign_workspace, "case-01", issues=("A:1",))
    campaign_workspace.write_decision(decision)

    with pytest.raises(FileExistsError, match="already exists"):
        campaign_workspace.write_decision(decision)
    with pytest.raises(ValueError, match="anonymous side and ordinal"):
        campaign_workspace.write_decision(_decision(campaign_workspace, "case-02", issues=("freeform leak",)))
    with pytest.raises(ValueError, match="not in the blind payload"):
        campaign_workspace.write_decision(_decision(campaign_workspace, "case-02", issues=("B:2",)))


@pytest.mark.parametrize("target", ["blind-payload.json", "A/pages/01.png", "B/contact-sheet.png"])
def test_unseal_reopens_public_payload_and_every_image_byte(campaign_workspace, target):
    for case_id in campaign_workspace.case_ids:
        campaign_workspace.write_decision(_decision(campaign_workspace, case_id))
    path = campaign_workspace.public_root / "case-01" / target
    path.write_bytes(b"tampered")

    with pytest.raises(ValueError, match="public blind package"):
        campaign_workspace.unseal_identities()


def test_unseal_rejects_extra_decision_and_symlink_traversal(campaign_workspace, tmp_path):
    for case_id in campaign_workspace.case_ids:
        campaign_workspace.write_decision(_decision(campaign_workspace, case_id))
    (campaign_workspace.decisions_root / "extra.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="exactly match"):
        campaign_workspace.unseal_identities()

    (campaign_workspace.decisions_root / "extra.json").unlink()
    case_root = campaign_workspace.public_root / "case-01"
    payload = case_root / "blind-payload.json"
    payload.unlink()
    payload.symlink_to(tmp_path / "outside.json")
    with pytest.raises(ValueError, match="public blind package"):
        campaign_workspace.unseal_identities()


def test_load_workspace_revalidates_campaign_binding(campaign_inputs, campaign_workspace):
    manifest, _bundles = campaign_inputs
    changed = CampaignManifestV4.create(
        {
            **manifest.model_dump(mode="python", exclude={"canonical_sha256"}),
            "campaign_id": "different-campaign",
        }
    )

    assert load_blind_workspace(manifest, campaign_workspace.root).case_ids == campaign_workspace.case_ids
    with pytest.raises(ValueError, match="campaign binding"):
        load_blind_workspace(changed, campaign_workspace.root)


def _predecision_evidence(manifest, bundles) -> CampaignEvidenceV4:
    cases = []
    for case in manifest.cases:
        v4 = next(bundle for bundle in bundles[case.case_id] if bundle.workflow_version == "llm_scene_v4")
        cases.append(
            {
                "case_id": case.case_id,
                "topic_fingerprint": case.topic_fingerprint,
                "run_id": f"private-run-{case.case_id}",
                "candidate_id": "candidate-1",
                "v4_pages": [
                    {
                        "page_id": page.page_id,
                        "path": f"pages/{ordinal:02d}-{page.page_id}.png",
                        "sha256": _sha256(page.image_path.read_bytes()),
                    }
                    for ordinal, page in enumerate(v4.pages, start=1)
                ],
                "attempts": [],
            }
        )
    return CampaignEvidenceV4.create(
        {
            "campaign_id": manifest.campaign_id,
            "campaign_manifest_sha256": manifest.canonical_sha256,
            "cases": cases,
        }
    )


def test_evidence_join_rechecks_fresh_completed_page_and_contact_bytes(campaign_inputs, campaign_workspace):
    manifest, bundles = campaign_inputs
    for case_id in campaign_workspace.case_ids:
        campaign_workspace.write_decision(_decision(campaign_workspace, case_id))
    evidence = _predecision_evidence(manifest, bundles)

    joined = bind_blind_review_evidence(campaign_workspace, evidence, bundles=bundles)

    assert all(case.decision is not None for case in joined.cases)
    assert all(case.blind_variant_identity is not None for case in joined.cases)

    v4 = next(bundle for bundle in bundles["case-01"] if bundle.workflow_version == "llm_scene_v4")
    v4.contact_sheet_path.write_bytes(b"changed after blind packaging")
    with pytest.raises(ValueError, match="fresh completed bundle"):
        bind_blind_review_evidence(campaign_workspace, evidence, bundles=bundles)


def test_workspace_rejects_unsafe_case_filename_before_writes(campaign_inputs, tmp_path):
    manifest, bundles = campaign_inputs
    payload = manifest.model_dump(mode="python", exclude={"canonical_sha256"})
    cases = list(payload["cases"])
    unsafe = dict(cases[0])
    unsafe["case_id"] = "../escape"
    # Recreate the nested hashes coherently; the campaign model permits slash IDs,
    # while the filesystem boundary must reject them.
    unsafe_case = CampaignCaseV4.create(unsafe)
    cases[0] = unsafe_case.model_dump(mode="python")
    payload["cases"] = cases
    unsafe_manifest = CampaignManifestV4.create(payload)

    with pytest.raises(ValueError, match="safe filename component"):
        write_blind_workspace(unsafe_manifest, bundles, tmp_path / "unsafe")
    assert not (tmp_path / "unsafe").exists()


def test_workspace_rejects_baseline_contact_not_bound_by_frozen_manifest(campaign_inputs, tmp_path):
    manifest, bundles = campaign_inputs
    v3, v4 = bundles["case-01"]
    replacement = tmp_path / "replacement-contact.png"
    _png(replacement, (1, 2, 3))
    changed = VariantBundle(
        v3.workflow_version,
        v3.topic,
        v3.pages,
        replacement,
        v3.attempts,
        v3.latency_ms,
        v3.revision_rounds,
    )

    with pytest.raises(ValueError, match="baseline contact sheet"):
        write_blind_workspace(
            manifest,
            {**bundles, "case-01": (changed, v4)},
            tmp_path / "comparison-changed",
        )


def test_workspace_rejects_a_symlinked_parent_before_writes(campaign_inputs, tmp_path):
    manifest, bundles = campaign_inputs
    real_parent = (tmp_path / "real-workspace-parent").absolute()
    real_parent.mkdir()
    linked_parent = (tmp_path / "linked-workspace-parent").absolute()
    linked_parent.symlink_to(real_parent, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        write_blind_workspace(manifest, bundles, linked_parent / "comparison")

    assert not (real_parent / "comparison").exists()


@pytest.mark.parametrize(
    "corrupted_relative",
    ("blind-payload.json", "A/pages/01.png", "B/contact-sheet.png"),
)
def test_workspace_validates_all_public_bytes_before_promotion(
    campaign_inputs, monkeypatch, tmp_path, corrupted_relative
):
    manifest, bundles = campaign_inputs
    destination = tmp_path / "comparison-corrupt-public"
    real_compose = campaign_report.compose_blind_package

    def compose_corrupted(*args, **kwargs):
        package = real_compose(*args, **kwargs)
        (package.payload_path.parent / corrupted_relative).write_bytes(b"corrupted")
        return package

    monkeypatch.setattr(campaign_report, "compose_blind_package", compose_corrupted)

    with pytest.raises(ValueError, match="public blind package"):
        write_blind_workspace(manifest, bundles, destination)

    assert not destination.exists()


def test_workspace_validates_private_identity_before_promotion(
    campaign_inputs, monkeypatch, tmp_path
):
    manifest, bundles = campaign_inputs
    destination = tmp_path / "comparison-corrupt-private"
    real_exclusive_json = campaign_report._exclusive_json

    def write_corrupted_identity(path, payload, *, private):
        real_exclusive_json(path, payload, private=private)
        if path.parent.name == "identities":
            path.write_bytes(b"{}")

    monkeypatch.setattr(campaign_report, "_exclusive_json", write_corrupted_identity)

    with pytest.raises(ValueError, match="private identity"):
        write_blind_workspace(manifest, bundles, destination)

    assert not destination.exists()


def _verification_evidence(
    *, failed_command_id: str | None = None, omit_command_id: str | None = None
) -> VerificationEvidenceV4:
    command_ids = (
        "g4-offline-tests",
        "compileall",
        "main-help",
        "campaign-help",
        "diff-check",
    )
    commands = []
    for command_id in command_ids:
        if command_id == omit_command_id:
            continue
        failed = command_id == failed_command_id
        commands.append(
            VerificationCommandEvidenceV4(
                command_id=command_id,
                outcome="FAILED" if failed else "PASSED",
                passed_count=0 if failed else (31 if command_id == "g4-offline-tests" else 1),
                failed_count=1 if failed else 0,
                skipped_count=0,
            )
        )
    return VerificationEvidenceV4(
        source_tree_id="a" * 40,
        origin="OPERATOR_RECORDED",
        commands=tuple(commands),
    )


_DEFAULT_VERIFICATION = object()


def _passing_report_result(
    *, verification_evidence=_DEFAULT_VERIFICATION
) -> CampaignReportResultV4:
    thresholds = CampaignThresholdsV4(
        min_topics=10,
        min_pages=75,
        min_better_or_equal_ratio=0.8,
        max_attempts_per_candidate=14,
        max_aesthetic_revisions=2,
        max_request_ms=60000,
        note="fixture only",
    )
    metrics = CampaignMetricsV4(
        topic_count=10,
        v4_page_count=80,
        better_or_equal_count=8,
        better_or_equal_ratio=0.8,
        critical_regressions=(),
        critical_regression_count=0,
        max_attempts_per_candidate=14,
        max_request_ms=60000,
        max_aesthetic_revisions=2,
        integrity_failures=(),
    )
    return CampaignReportResultV4(
        campaign_id="g4-report-test",
        report_date="2026-09-06",
        reviewer_role="independent-blind-reviewer",
        case_ids=tuple(f"case-{ordinal:02d}" for ordinal in range(1, 11)),
        thresholds=thresholds,
        release_gate=ReleaseGateResult(True, metrics, ()),
        calibration=CalibrationResult(True, (), (), (), (), ()),
        verification_evidence=(
            _verification_evidence()
            if verification_evidence is _DEFAULT_VERIFICATION
            else verification_evidence
        ),
        approval_status="PENDING_OWNER_APPROVAL",
        evidence_scope="OFFLINE_FIXTURE",
    )


@pytest.mark.parametrize(
    "forbidden_relative",
    ("outputs/publish/report.md", "data/chroma/report.md"),
)
def test_report_writer_rejects_protected_repository_roots_before_writes(
    monkeypatch, tmp_path, forbidden_relative
):
    protected_repository = (tmp_path / "protected-repository").absolute()
    protected_repository.mkdir()
    destination = protected_repository / forbidden_relative
    monkeypatch.setattr(
        CampaignRunner,
        "_repository_root",
        staticmethod(lambda: protected_repository),
    )

    with pytest.raises(ValueError, match="forbidden"):
        write_sanitized_report(_passing_report_result(), destination)

    assert not destination.exists()


def test_report_writer_rejects_a_symlinked_parent_before_writes(tmp_path):
    real_parent = (tmp_path / "real-report-parent").absolute()
    real_parent.mkdir()
    linked_parent = (tmp_path / "linked-report-parent").absolute()
    linked_parent.symlink_to(real_parent, target_is_directory=True)
    destination = linked_parent / "report.md"

    with pytest.raises(ValueError, match="symlink"):
        write_sanitized_report(_passing_report_result(), destination)

    assert not (real_parent / "report.md").exists()


def test_report_renders_closed_structured_verification_evidence(tmp_path):
    text = write_sanitized_report(
        _passing_report_result(), tmp_path / "report.md"
    ).read_text("utf-8")

    assert "Tested source tree: `" + "a" * 40 + "`" in text
    assert "Verification result: `PASSED`" in text
    assert "| `g4-offline-tests` | PASSED | 31 | 0 | 0 |" in text
    assert "operator-supplied" in text
    assert "does not independently prove command execution" in text


@pytest.mark.parametrize(
    ("evidence", "expected_status"),
    (
        (None, "NOT_RECORDED"),
        (_verification_evidence(failed_command_id="compileall"), "FAILED"),
        (_verification_evidence(omit_command_id="diff-check"), "INCOMPLETE"),
    ),
)
def test_missing_failed_or_partial_verification_cannot_report_combined_pass(
    tmp_path, evidence, expected_status
):
    result = _passing_report_result(verification_evidence=evidence)

    text = write_sanitized_report(
        result, tmp_path / f"{expected_status}.md"
    ).read_text("utf-8")

    assert f"Verification result: `{expected_status}`" in text
    assert "Combined G4 result | FAIL" in text


def test_verification_evidence_rejects_unknown_commands_and_inconsistent_counts():
    with pytest.raises(ValueError, match="command_id"):
        VerificationCommandEvidenceV4(
            command_id="arbitrary-shell",
            outcome="PASSED",
            passed_count=1,
            failed_count=0,
            skipped_count=0,
        )
    with pytest.raises(ValueError, match="counts"):
        VerificationCommandEvidenceV4(
            command_id="compileall",
            outcome="PASSED",
            passed_count=1,
            failed_count=1,
            skipped_count=0,
        )
    with pytest.raises(ValueError, match="outcome"):
        VerificationCommandEvidenceV4(
            command_id="compileall",
            outcome=[],
            passed_count=0,
            failed_count=0,
            skipped_count=0,
        )


def test_sanitized_report_contains_checked_metrics_but_no_private_material(tmp_path):
    thresholds = CampaignThresholdsV4(
        min_topics=10,
        min_pages=75,
        min_better_or_equal_ratio=0.8,
        max_attempts_per_candidate=14,
        max_aesthetic_revisions=2,
        max_request_ms=60000,
        note="fixture only",
    )
    metrics = CampaignMetricsV4(
        topic_count=10,
        v4_page_count=80,
        better_or_equal_count=8,
        better_or_equal_ratio=0.8,
        critical_regressions=(),
        critical_regression_count=0,
        max_attempts_per_candidate=14,
        max_request_ms=60000,
        max_aesthetic_revisions=2,
        integrity_failures=(),
    )
    gate = ReleaseGateResult(True, metrics, ("unsafe /Users/person topic llm_scene_v3 GEMINI_API_KEY",))
    calibration = CalibrationResult(True, (), (), (), (), ("unsafe provider payload",))
    result = CampaignReportResultV4(
        campaign_id="g4-report-test",
        report_date="2026-09-06",
        reviewer_role="independent-blind-reviewer",
        case_ids=tuple(f"case-{ordinal:02d}" for ordinal in range(1, 11)),
        thresholds=thresholds,
        release_gate=gate,
        calibration=calibration,
        verification_evidence=_verification_evidence(),
        approval_status="PENDING_OWNER_APPROVAL",
        evidence_scope="OFFLINE_FIXTURE",
    )

    path = write_sanitized_report(result, tmp_path / "report.md")
    text = path.read_text("utf-8")

    assert "better-or-equal" in text
    assert "0.800" in text
    assert "10" in text and "80" in text and "14" in text and "60000" in text
    assert "Calibration | PASS" in text
    assert "PENDING_OWNER_APPROVAL" in text
    assert "OFFLINE_FIXTURE" in text
    for forbidden in (
        "GEMINI_API_KEY",
        "identity.private",
        "llm_scene_v3",
        "/Users/",
        "provider payload",
    ):
        assert forbidden not in text


def test_missing_calibration_and_gate_failure_are_reported_with_closed_reasons(tmp_path):
    thresholds = CampaignThresholdsV4(
        min_topics=10,
        min_pages=75,
        min_better_or_equal_ratio=0.8,
        max_attempts_per_candidate=14,
        max_aesthetic_revisions=2,
        max_request_ms=60000,
        note="fixture only",
    )
    metrics = CampaignMetricsV4(9, 70, 7, 7 / 9, (), 0, 15, 60001, 3, ("private run-id",))
    result = CampaignReportResultV4(
        campaign_id="g4-report-test",
        report_date="2026-09-06",
        reviewer_role="independent-blind-reviewer",
        case_ids=tuple(f"case-{ordinal:02d}" for ordinal in range(1, 11)),
        thresholds=thresholds,
        release_gate=ReleaseGateResult(False, metrics, ("secret path",)),
        calibration=None,
    )

    text = write_sanitized_report(result, tmp_path / "failed.md").read_text("utf-8")

    assert "Calibration | MISSING" in text
    assert "evidence_integrity_failed" in text
    assert "insufficient_topics" in text
    assert "release_gate_failed" in text
    assert "secret path" not in text


def test_sanitized_report_rejects_filename_safe_markdown_case_id(tmp_path):
    thresholds = CampaignThresholdsV4(
        min_topics=10,
        min_pages=75,
        min_better_or_equal_ratio=0.8,
        max_attempts_per_candidate=14,
        max_aesthetic_revisions=2,
        max_request_ms=60000,
        note="fixture only",
    )
    metrics = CampaignMetricsV4(10, 75, 8, 0.8, (), 0, 14, 60000, 2, ())
    result = CampaignReportResultV4(
        campaign_id="g4-report-test",
        report_date="2026-09-06",
        reviewer_role="independent-blind-reviewer",
        # A backtick is a valid single filename component but not safe to put
        # unescaped into the Markdown report's case-ID code span.
        case_ids=("case`01",),
        thresholds=thresholds,
        release_gate=ReleaseGateResult(True, metrics, ()),
        calibration=None,
    )

    with pytest.raises(ValueError, match="case_id"):
        write_sanitized_report(result, tmp_path / "report.md")
    assert not (tmp_path / "report.md").exists()


def test_evaluation_package_exports_the_task9_interfaces():
    import src.evaluation as evaluation

    assert evaluation.write_blind_workspace is write_blind_workspace
    assert evaluation.load_blind_decisions is load_blind_decisions
    assert evaluation.write_sanitized_report is write_sanitized_report
    assert evaluation.bind_blind_review_evidence is bind_blind_review_evidence
    assert evaluation.VerificationCommandEvidenceV4 is VerificationCommandEvidenceV4
    assert evaluation.VerificationEvidenceV4 is VerificationEvidenceV4
