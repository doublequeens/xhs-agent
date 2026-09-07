"""Campaign CLI remains explicit and cannot activate during offline review."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest


SCRIPT_PATH = Path(__file__).with_name("render_v4_shadow_review.py")


def _load_script():
    spec = importlib.util.spec_from_file_location("v4_campaign_cli", SCRIPT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_campaign_cli_without_flag_never_constructs_live_runner(monkeypatch, tmp_path):
    script = _load_script()
    monkeypatch.setattr(script, "CampaignRunner", lambda *args, **kwargs: pytest.fail("live runner constructed"))
    assert script.main(["--output", str(tmp_path)]) == 0


def test_campaign_cli_requires_manifest_before_creating_output(monkeypatch, tmp_path):
    script = _load_script()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    with pytest.raises(SystemExit):
        script.main(["--campaign", "--output", str(tmp_path / "not-created")])
    assert not (tmp_path / "not-created").exists()


def test_campaign_cli_rejects_a_publish_root_before_constructing_runner(monkeypatch, tmp_path):
    script = _load_script()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(script, "load_campaign_manifest", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(script.CampaignRunner, "production", lambda *_args, **_kwargs: pytest.fail("runner constructed"))

    with pytest.raises(ValueError, match="forbidden"):
        script.main(["--campaign", "--manifest", str(tmp_path / "campaign.json"), "--output", "outputs/publish/nested"])


def test_campaign_cli_resumes_exact_case_through_runner(monkeypatch, tmp_path):
    script = _load_script()
    intent = tmp_path / "intent.json"
    intent.write_text('{"action":"APPROVE"}', encoding="utf-8")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(script, "load_campaign_manifest", lambda *_args, **_kwargs: object())
    calls = []

    class Runner:
        _validated_output_root = staticmethod(lambda root: root)

        @classmethod
        def production(cls, manifest, *, output_root, registry_path):
            assert manifest is not None
            assert output_root == tmp_path / "campaign"
            assert registry_path == script.ROOT / "data" / "agent_runs.sqlite"
            return cls()

        def resume_case(self, case_id, review_intent):
            calls.append((case_id, review_intent))
            return type("Progress", (), {"failed": 0, "to_json": lambda self: "{}"})()

    monkeypatch.setattr(script, "CampaignRunner", Runner)
    assert script.main([
        "--campaign", "--manifest", str(tmp_path / "campaign.json"),
        "--output", str(tmp_path / "campaign"), "--resume-case", "case-01", "--intent", str(intent),
    ]) == 0
    assert calls == [("case-01", {"action": "APPROVE"})]


@pytest.mark.parametrize("action_args", [["--prepare-blind"], ["--report", "report.md", "--calibration-runs", "runs.json"]])
def test_campaign_postprocessing_needs_no_credential_or_live_runner(monkeypatch, tmp_path, action_args):
    script = _load_script()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(script, "load_campaign_manifest", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        script.CampaignRunner,
        "production",
        lambda *_args, **_kwargs: pytest.fail("postprocessing must not construct live runner"),
    )
    calls = []
    monkeypatch.setattr(script, "_prepare_blind_workspace", lambda *args, **kwargs: calls.append(("prepare", args, kwargs)))
    monkeypatch.setattr(script, "_write_campaign_report", lambda *args, **kwargs: calls.append(("report", args, kwargs)) or True)
    if "runs.json" in action_args:
        (tmp_path / "runs.json").write_text("[]", encoding="utf-8")

    normalized = [str(tmp_path / value) if value.endswith(".json") or value.endswith(".md") else value for value in action_args]
    result = script.main(
        [
            "--campaign",
            "--manifest",
            str(tmp_path / "campaign.json"),
            "--output",
            str(tmp_path / "campaign"),
            *normalized,
        ]
    )

    assert result == 0
    assert calls and calls[0][0] == ("prepare" if "--prepare-blind" in action_args else "report")


def test_campaign_cli_locks_one_anonymous_carousel_decision(monkeypatch, tmp_path):
    script = _load_script()
    decision_path = tmp_path / "decision.json"
    decision_path.write_text(
        json.dumps(
            {
                "case_id": "case-01",
                "decision": "A_BETTER",
                "critical_pages": ["B:2"],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(script, "load_campaign_manifest", lambda *_args, **_kwargs: object())
    observed = []
    workspace = type(
        "Workspace",
        (),
        {
            "blind_payload_sha256": lambda self, case_id: "a" * 64,
            "write_decision": lambda self, decision: observed.append(decision),
        },
    )()
    monkeypatch.setattr(script, "load_blind_workspace", lambda *_args, **_kwargs: workspace)

    assert script.main(
        [
            "--campaign",
            "--manifest",
            str(tmp_path / "campaign.json"),
            "--output",
            str(tmp_path / "campaign"),
            "--blind-decision",
            str(decision_path),
        ]
    ) == 0

    assert len(observed) == 1
    assert observed[0].case_id == "case-01"
    assert observed[0].critical_page_issues == ("B:2",)
    assert observed[0].blind_payload_sha256 == "a" * 64


def test_report_requires_calibration_before_opening_campaign_state(monkeypatch, tmp_path):
    script = _load_script()
    monkeypatch.setattr(
        script.CampaignRunner,
        "existing",
        lambda *_args, **_kwargs: pytest.fail("missing calibration must fail first"),
        raising=False,
    )

    with pytest.raises(SystemExit):
        script.main(
            [
                "--campaign",
                "--manifest",
                str(tmp_path / "campaign.json"),
                "--output",
                str(tmp_path / "campaign"),
                "--report",
                str(tmp_path / "report.md"),
            ]
        )


@pytest.mark.parametrize(
    "forbidden_relative",
    ("outputs/publish/report.md", "data/chroma/report.md"),
)
def test_report_rejects_protected_destination_before_opening_campaign_state(
    monkeypatch, tmp_path, forbidden_relative
):
    script = _load_script()
    protected_repository = (tmp_path / "protected-repository").absolute()
    protected_repository.mkdir()
    destination = protected_repository / forbidden_relative
    monkeypatch.setattr(
        script.CampaignRunner,
        "_repository_root",
        staticmethod(lambda: protected_repository),
    )
    monkeypatch.setattr(
        script,
        "load_campaign_manifest",
        lambda *_args, **_kwargs: pytest.fail("campaign state opened"),
    )
    monkeypatch.setattr(
        script.CampaignRunner,
        "existing",
        lambda *_args, **_kwargs: pytest.fail("campaign runner opened"),
    )

    with pytest.raises(ValueError, match="forbidden"):
        script.main(
            [
                "--campaign",
                "--manifest",
                str((tmp_path / "campaign.json").absolute()),
                "--output",
                str((tmp_path / "campaign-state").absolute()),
                "--report",
                str(destination),
                "--calibration-runs",
                str((tmp_path / "calibration.json").absolute()),
            ]
        )

    assert not destination.exists()


def test_report_cli_rejects_a_caller_selected_verification_status(monkeypatch, tmp_path):
    script = _load_script()
    monkeypatch.setattr(
        script,
        "load_campaign_manifest",
        lambda *_args, **_kwargs: pytest.fail("campaign state opened"),
    )

    with pytest.raises(SystemExit):
        script.main(
            [
                "--campaign",
                "--manifest",
                str((tmp_path / "campaign.json").absolute()),
                "--output",
                str((tmp_path / "campaign-state").absolute()),
                "--report",
                str((tmp_path / "report.md").absolute()),
                "--calibration-runs",
                str((tmp_path / "calibration.json").absolute()),
                "--verification-status",
                "PASSED",
            ]
        )


def test_campaign_cli_executes_blind_prepare_decisions_and_sanitized_report(monkeypatch, tmp_path):
    from PIL import Image

    from src.evaluation.v4_campaign import (
        CampaignCaseV4,
        CampaignEvidenceV4,
        CampaignManifestV4,
    )
    from src.evaluation.v4_campaign_gate import CampaignMetricsV4, ReleaseGateResult
    from src.evaluation.v4_comparison import VariantBundle, VariantPage

    script = _load_script()

    def digest(raw: bytes) -> str:
        import hashlib

        return hashlib.sha256(raw).hexdigest()

    cases = []
    evidence_cases = []
    bundles = {}
    for ordinal in range(1, 11):
        case_id = f"case-{ordinal:02d}"
        baseline_root = tmp_path / "baseline" / case_id
        baseline_root.mkdir(parents=True)
        source = baseline_root / "source.json"
        source.write_text("{}", encoding="utf-8")
        baseline_page = baseline_root / "baseline.png"
        baseline_contact = baseline_root / "contact.png"
        shadow_page = tmp_path / "shadow" / case_id / "shadow.png"
        shadow_contact = tmp_path / "shadow" / case_id / "contact.png"
        shadow_page.parent.mkdir(parents=True)
        for path, colour in (
            (baseline_page, (ordinal, 1, 2)),
            (baseline_contact, (ordinal, 2, 3)),
            (shadow_page, (ordinal, 3, 4)),
            (shadow_contact, (ordinal, 4, 5)),
        ):
            Image.new("RGB", (12, 16), colour).save(path, format="PNG")
        manifest_file = baseline_root / "baseline-manifest.json"
        manifest_file.write_text(
            json.dumps(
                {
                    "case_id": case_id,
                    "source_contract_sha256": digest(source.read_bytes()),
                    "pages": [
                        {
                            "page_id": "page-1",
                            "path": "baseline.png",
                            "sha256": digest(baseline_page.read_bytes()),
                        }
                    ],
                    "contact_sheet": {
                        "path": "contact.png",
                        "sha256": digest(baseline_contact.read_bytes()),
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
                "topic_fingerprint": digest(f"topic-{ordinal}".encode()),
                "source_contract_path": str(source),
                "source_contract_sha256": digest(source.read_bytes()),
                "baseline_bundle_path": str(baseline_root),
                "baseline_manifest_sha256": digest(manifest_file.read_bytes()),
                "baseline_pages": [
                    {
                        "page_id": "page-1",
                        "path": str(baseline_page),
                        "sha256": digest(baseline_page.read_bytes()),
                    }
                ],
            }
        )
        cases.append(case)
        evidence_cases.append(
            {
                "case_id": case_id,
                "topic_fingerprint": case.topic_fingerprint,
                "run_id": f"private-run-{case_id}",
                "candidate_id": "candidate-1",
                "v4_pages": [
                    {
                        "page_id": "page-v4",
                        "path": "pages/01-page-v4.png",
                        "sha256": digest(shadow_page.read_bytes()),
                    }
                ],
                "attempts": [],
            }
        )
        bundles[case_id] = (
            VariantBundle(
                "llm_scene_v3",
                "private topic",
                (VariantPage("page-1", baseline_page, True),),
                baseline_contact,
                0,
                0,
                0,
            ),
            VariantBundle(
                "llm_scene_v4",
                "private topic",
                (VariantPage("page-v4", shadow_page, True),),
                shadow_contact,
                0,
                0,
                0,
            ),
        )
    manifest = CampaignManifestV4.create(
        {
            "campaign_id": "g4-cli-lifecycle",
            "thresholds_sha256": "a" * 64,
            "cases": [case.model_dump(mode="json") for case in cases],
        }
    )
    evidence = CampaignEvidenceV4.create(
        {
            "campaign_id": manifest.campaign_id,
            "campaign_manifest_sha256": manifest.canonical_sha256,
            "cases": evidence_cases,
        }
    )

    class ExistingRunner:
        attempt_ledger = object()

        def collect_evidence(self):
            return evidence

        def close(self):
            return None

    campaign_root = tmp_path / "campaign-state"
    campaign_root.mkdir()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(script, "load_campaign_manifest", lambda *_args, **_kwargs: manifest)
    monkeypatch.setattr(script.CampaignRunner, "_validated_output_root", staticmethod(Path))
    monkeypatch.setattr(script.CampaignRunner, "existing", lambda *_args, **_kwargs: ExistingRunner())
    monkeypatch.setattr(script.CampaignRunner, "production", lambda *_args, **_kwargs: pytest.fail("live runner constructed"))
    monkeypatch.setattr(script, "_build_completed_bundles", lambda *_args, **_kwargs: bundles)
    metrics = CampaignMetricsV4(10, 75, 8, 0.8, (), 0, 14, 60000, 2, ())
    monkeypatch.setattr(
        script,
        "evaluate_release_gate",
        lambda *_args, **_kwargs: ReleaseGateResult(True, metrics, ()),
    )

    base = [
        "--campaign",
        "--manifest",
        str(tmp_path / "campaign.json"),
        "--output",
        str(campaign_root),
    ]
    assert script.main([*base, "--prepare-blind"]) == 0
    for case_id in (case.case_id for case in manifest.cases):
        decision_path = tmp_path / f"{case_id}.json"
        decision_path.write_text(
            json.dumps(
                {
                    "case_id": case_id,
                    "decision": "EQUAL",
                    "critical_pages": [],
                }
            ),
            encoding="utf-8",
        )
        assert script.main([*base, "--blind-decision", str(decision_path)]) == 0

    quality = script.load_quality_manifest(script.MANIFEST_PATH)
    honest = {
        f"{case['case_id']}:{page['page_id']}": page["label"] == "positive"
        for case in quality["cases"]
        for page in case["pages"]
    }
    calibration_path = tmp_path / "calibration.json"
    calibration_path.write_text(json.dumps([honest, honest]), encoding="utf-8")
    verification_path = tmp_path / "verification.json"
    verification_path.write_text(
        json.dumps(
            {
                "source_tree_id": "a" * 40,
                "origin": "OPERATOR_RECORDED",
                "commands": [
                    {
                        "command_id": command_id,
                        "outcome": "PASSED",
                        "passed_count": 31 if command_id == "g4-offline-tests" else 1,
                        "failed_count": 0,
                        "skipped_count": 0,
                    }
                    for command_id in (
                        "g4-offline-tests",
                        "compileall",
                        "main-help",
                        "campaign-help",
                        "diff-check",
                    )
                ],
            }
        ),
        encoding="utf-8",
    )
    report_path = tmp_path / "report.md"

    assert script.main(
        [
            *base,
            "--report",
            str(report_path),
            "--calibration-runs",
            str(calibration_path),
            "--report-date",
            "2026-09-06",
            "--verification-evidence",
            str(verification_path),
        ]
    ) == 0
    report = report_path.read_text("utf-8")
    assert "Combined G4 result | PASS" in report
    assert "PENDING_OWNER_APPROVAL" in report
    assert "CAMPAIGN_STATE" in report
    assert "Verification result: `PASSED`" in report
    assert "Tested source tree: `" + "a" * 40 + "`" in report
    assert "private topic" not in report
    assert "private-run" not in report
    assert "llm_scene" not in report
