"""Regression coverage for immutable, byte-bound G4 campaign inputs."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src.evaluation.v4_campaign import (
    AttemptEvidenceV4,
    BlindDecisionV4,
    CampaignCaseEvidenceV4,
    CampaignEvidenceV4,
    CampaignManifestV4,
    campaign_page_key,
    load_campaign_manifest,
)


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _canonical_sha256(payload: dict) -> str:
    """Hand-derived canonical JSON hash; deliberately independent of production."""

    raw = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return _sha256(raw)


def _with_hash(payload: dict) -> dict:
    result = dict(payload)
    result["canonical_sha256"] = _canonical_sha256(payload)
    return result


def campaign_payload(tmp_path: Path, *, case_count: int) -> tuple[dict, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    quality_path = tmp_path / "quality-manifest.json"
    quality_bytes = json.dumps(
        {
            "campaign": {
                "min_topics": 10,
                "min_pages": 75,
                "min_better_or_equal_ratio": 0.8,
                "max_attempts_per_candidate": 14,
                "max_aesthetic_revisions": 2,
                "max_request_ms": 60000,
            },
            "cases": [{"case_id": "quality-case", "pages": []}],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    quality_path.write_bytes(quality_bytes)

    cases: list[dict] = []
    for number in range(case_count):
        case_id = f"case-{number + 1:02d}"
        root = tmp_path / "baseline" / case_id
        pages_root = root / "pages"
        pages_root.mkdir(parents=True)
        source_path = root / "source-contract.json"
        source_bytes = json.dumps({"title": f"topic-{number + 1}"}, sort_keys=True).encode("utf-8")
        source_path.write_bytes(source_bytes)
        page_path = pages_root / "page-1.png"
        page_bytes = f"png-{number + 1}".encode("ascii")
        page_path.write_bytes(page_bytes)
        page = _with_hash(
            {
                "page_id": "page-1",
                "path": str(page_path),
                "sha256": _sha256(page_bytes),
            }
        )
        baseline_manifest = {
            "case_id": case_id,
            "source_contract_sha256": _sha256(source_bytes),
            "pages": [
                {
                    "page_id": "page-1",
                    "path": "pages/page-1.png",
                    "sha256": _sha256(page_bytes),
                }
            ],
        }
        baseline_bytes = json.dumps(
            baseline_manifest, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        (root / "baseline-manifest.json").write_bytes(baseline_bytes)
        cases.append(
            _with_hash(
                {
                    "case_id": case_id,
                    "domain": "beauty",
                    "subdomain": "skincare",
                    "topic_fingerprint": _sha256(f"topic-{number + 1}".encode("utf-8")),
                    "source_contract_path": str(source_path),
                    "source_contract_sha256": _sha256(source_bytes),
                    "baseline_bundle_path": str(root),
                    "baseline_manifest_sha256": _sha256(baseline_bytes),
                    "baseline_pages": [page],
                }
            )
        )
    return {
        "campaign_id": "g4-contract-test",
        "thresholds_sha256": _sha256(quality_bytes),
        "cases": cases,
    }, quality_path


def _rehash_manifest(payload: dict) -> dict:
    result = dict(payload)
    result["canonical_sha256"] = _canonical_sha256(payload)
    return result


def write_valid_campaign(tmp_path: Path, *, case_count: int) -> tuple[Path, Path]:
    payload, quality_path = campaign_payload(tmp_path, case_count=case_count)
    manifest_path = tmp_path / "campaign-manifest.json"
    manifest_path.write_text(json.dumps(_rehash_manifest(payload)), encoding="utf-8")
    return manifest_path, quality_path


def test_campaign_manifest_rejects_duplicate_cases_and_unqualified_pages(tmp_path):
    """Rejects identity collisions that would collapse distinct campaign evidence."""

    payload, _ = campaign_payload(tmp_path, case_count=10)
    payload["cases"][1]["case_id"] = payload["cases"][0]["case_id"]
    with pytest.raises(ValueError, match="case_id"):
        CampaignManifestV4.create(payload)

    payload, _ = campaign_payload(tmp_path / "unqualified", case_count=10)
    payload["cases"][0]["baseline_pages"][0]["page_id"] = "case-01:page-1"
    with pytest.raises(ValueError, match="page_id"):
        CampaignManifestV4.create(payload)


def test_campaign_page_key_is_case_qualified():
    """Prevents calibration from treating repeated page ordinals as one page."""

    assert campaign_page_key("case-01", "page-1") == "case-01:page-1"
    assert campaign_page_key("case-02", "page-1") != "case-01:page-1"
    with pytest.raises(ValueError, match="cannot contain"):
        campaign_page_key("case-01", "case-01:page-1")


def test_load_campaign_manifest_rechecks_every_source_and_baseline_byte(tmp_path):
    """Catches byte mutation after a campaign manifest was frozen."""

    manifest_path, quality_path = write_valid_campaign(tmp_path, case_count=10)
    loaded = load_campaign_manifest(manifest_path, quality_manifest_path=quality_path)
    baseline = Path(loaded.cases[0].baseline_pages[0].path)
    baseline.write_bytes(b"changed")
    with pytest.raises(ValueError, match="sha256"):
        load_campaign_manifest(manifest_path, quality_manifest_path=quality_path)


def test_loader_rejects_source_outside_its_declared_frozen_bundle(tmp_path):
    """Prevents a valid hash from authorizing a source contract outside the case root."""

    payload, quality_path = campaign_payload(tmp_path, case_count=10)
    outside = tmp_path / "outside-source.json"
    outside_bytes = b'{"title":"outside"}'
    outside.write_bytes(outside_bytes)
    changed_case = dict(payload["cases"][0])
    changed_case.update(
        source_contract_path=str(outside),
        source_contract_sha256=_sha256(outside_bytes),
    )
    changed_case = _with_hash({key: value for key, value in changed_case.items() if key != "canonical_sha256"})
    payload["cases"][0] = changed_case
    manifest_path = tmp_path / "campaign-manifest.json"
    manifest_path.write_text(json.dumps(_rehash_manifest(payload)), encoding="utf-8")

    with pytest.raises(ValueError, match="contain"):
        load_campaign_manifest(manifest_path, quality_manifest_path=quality_path)


def test_loader_rejects_duplicate_topic_fingerprints_even_with_unique_case_ids(tmp_path):
    """Prevents a ten-case campaign from meeting scope by repeating one topic."""

    payload, quality_path = campaign_payload(tmp_path, case_count=10)
    changed_case = dict(payload["cases"][1])
    changed_case["topic_fingerprint"] = payload["cases"][0]["topic_fingerprint"]
    payload["cases"][1] = _with_hash({key: value for key, value in changed_case.items() if key != "canonical_sha256"})
    manifest_path = tmp_path / "campaign-manifest.json"
    manifest_path.write_text(json.dumps(_rehash_manifest(payload)), encoding="utf-8")

    with pytest.raises(ValueError, match="topic_fingerprint"):
        load_campaign_manifest(manifest_path, quality_manifest_path=quality_path)


def test_campaign_evidence_rechecks_nested_decision_hashes_after_model_copy(tmp_path):
    """Catches altered blind outcomes that retain a stale parent evidence hash."""

    manifest_payload, _ = campaign_payload(tmp_path, case_count=10)
    manifest = CampaignManifestV4.create(manifest_payload)
    cases = []
    for case in manifest.cases:
        decision = BlindDecisionV4.create(
            {
                "case_id": case.case_id,
                "decision": "EQUAL",
                "blind_payload_sha256": "a" * 64,
            }
        )
        attempt = AttemptEvidenceV4.create(
            {
                "attempt_id": f"attempt-{case.case_id}",
                "run_id": f"run-{case.case_id}",
                "candidate_id": f"candidate-{case.case_id}",
                "status": "SUCCESS",
                "latency_ms": 123,
            }
        )
        cases.append(
            CampaignCaseEvidenceV4.create(
                {
                    "case_id": case.case_id,
                    "topic_fingerprint": case.topic_fingerprint,
                    "run_id": f"run-{case.case_id}",
                    "candidate_id": f"candidate-{case.case_id}",
                    "v4_pages": [case.baseline_pages[0].model_dump(mode="json")],
                    "attempts": [attempt.model_dump(mode="json")],
                    "aesthetic_revision_count": 0,
                    "decision": decision.model_dump(mode="json"),
                }
            )
        )
    evidence = CampaignEvidenceV4.create(
        {
            "campaign_id": manifest.campaign_id,
            "campaign_manifest_sha256": manifest.canonical_sha256,
            "cases": [case.model_dump(mode="json") for case in cases],
        }
    )
    evidence.validate_integrity(manifest)

    changed_decision = cases[0].decision.model_copy(update={"decision": "A_BETTER"})
    changed_case = cases[0].model_copy(update={"decision": changed_decision})
    changed = evidence.model_copy(update={"cases": (changed_case, *evidence.cases[1:])})
    with pytest.raises(ValueError, match="canonical_sha256"):
        changed.validate_integrity(manifest)
