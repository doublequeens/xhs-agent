"""Regression coverage for immutable, byte-bound G4 campaign inputs."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src.evaluation.v4_campaign import (
    AttemptEvidenceV4,
    BaselinePageV4,
    BlindDecisionV4,
    BlindVariantIdentityV4,
    CampaignCaseEvidenceV4,
    CampaignEvidenceV4,
    CampaignManifestV4,
    campaign_page_key,
    load_campaign_manifest,
)


QUALITY_MANIFEST = (
    Path(__file__).resolve().parents[1] / "fixtures" / "llm_scene_v4" / "quality_manifest.json"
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
    quality_path = QUALITY_MANIFEST
    quality_bytes = quality_path.read_bytes()

    cases: list[dict] = []
    for number in range(case_count):
        case_id = f"case-{number + 1:02d}"
        root = tmp_path / "baseline" / case_id
        pages_root = root / "pages"
        pages_root.mkdir(parents=True)
        source_path = root / "source-contract.json"
        source_bytes = json.dumps(
            {
                "domain": "beauty",
                "profile_version": "beauty-v1",
                "focus_keyword": f"keyword-{number + 1}",
                "topic": f"topic-{number + 1}",
                "topic_id": f"topic-{number + 1}",
                "angle": "angle",
                "angle_id": "angle-1",
                "target_group": "target group",
                "core_pain": "core pain",
                "title": "Frozen title",
                "cover_copy": "Frozen cover",
                "first_screen_promise": "Frozen promise",
                "content": "Frozen content",
                "hashtags": ["#frozen"],
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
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


def _write_rehashed_manifest(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(_rehash_manifest(payload)), encoding="utf-8")


def _rehash_case(case: dict) -> dict:
    return _with_hash({key: value for key, value in case.items() if key != "canonical_sha256"})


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


def test_blind_variant_identity_requires_exact_distinct_v3_v4_labels():
    """Prevents ambiguous or non-v3/v4 private mappings from entering Gate evidence."""

    identity = BlindVariantIdentityV4.create(
        {"A": "llm_scene_v3", "B": "llm_scene_v4"}
    )
    assert identity.A == "llm_scene_v3"
    assert identity.B == "llm_scene_v4"

    for payload in (
        {"A": "llm_scene_v4", "B": "llm_scene_v4"},
        {"A": "llm_scene_v2", "B": "llm_scene_v4"},
        {"A": "llm_scene_v3", "B": "llm_scene_v4", "C": "llm_scene_v2"},
    ):
        with pytest.raises(ValueError):
            BlindVariantIdentityV4.create(payload)


def test_blind_variant_identity_rejects_stale_hash_after_label_flip():
    """Catches private A/B identity tampering that retains its old canonical hash."""

    identity = BlindVariantIdentityV4.create(
        {"A": "llm_scene_v3", "B": "llm_scene_v4"}
    )
    changed = identity.model_copy(
        update={"A": "llm_scene_v4", "B": "llm_scene_v3"}
    )

    with pytest.raises(ValueError, match="canonical_sha256"):
        changed.validate_integrity()


def test_case_evidence_parent_hash_binds_private_variant_identity():
    """Catches replacement of a valid private mapping under a stale case hash."""

    page = BaselinePageV4.create(
        {"page_id": "page-1", "path": "page-1.png", "sha256": "a" * 64}
    )
    attempt = AttemptEvidenceV4.create(
        {
            "attempt_id": "attempt-1",
            "run_id": "run-1",
            "candidate_id": "candidate-1",
            "status": "SUCCESS",
            "latency_ms": 1,
        }
    )
    decision = BlindDecisionV4.create(
        {
            "case_id": "case-01",
            "decision": "A_BETTER",
            "blind_payload_sha256": "b" * 64,
        }
    )
    identity = BlindVariantIdentityV4.create(
        {"A": "llm_scene_v4", "B": "llm_scene_v3"}
    )
    case = CampaignCaseEvidenceV4.create(
        {
            "case_id": "case-01",
            "topic_fingerprint": "c" * 64,
            "run_id": "run-1",
            "candidate_id": "candidate-1",
            "v4_pages": [page.model_dump(mode="json")],
            "attempts": [attempt.model_dump(mode="json")],
            "aesthetic_revision_count": 0,
            "decision": decision.model_dump(mode="json"),
            "blind_variant_identity": identity.model_dump(mode="json"),
        }
    )
    swapped = BlindVariantIdentityV4.create(
        {"A": "llm_scene_v3", "B": "llm_scene_v4"}
    )
    changed = case.model_copy(update={"blind_variant_identity": swapped})

    with pytest.raises(ValueError, match="canonical_sha256"):
        changed.validate_integrity()


def test_post_review_case_evidence_requires_private_identity_with_decision():
    """Prevents a completed blind decision from being stored without its A/B key."""

    page = BaselinePageV4.create(
        {"page_id": "page-1", "path": "page-1.png", "sha256": "a" * 64}
    )
    attempt = AttemptEvidenceV4.create(
        {
            "attempt_id": "attempt-1",
            "run_id": "run-1",
            "candidate_id": "candidate-1",
            "status": "SUCCESS",
            "latency_ms": 1,
        }
    )
    decision = BlindDecisionV4.create(
        {
            "case_id": "case-01",
            "decision": "A_BETTER",
            "blind_payload_sha256": "b" * 64,
        }
    )

    with pytest.raises(ValueError, match="private A/B identity"):
        CampaignCaseEvidenceV4.create(
            {
                "case_id": "case-01",
                "topic_fingerprint": "c" * 64,
                "run_id": "run-1",
                "candidate_id": "candidate-1",
                "v4_pages": [page.model_dump(mode="json")],
                "attempts": [attempt.model_dump(mode="json")],
                "aesthetic_revision_count": 0,
                "decision": decision.model_dump(mode="json"),
            }
        )


def test_load_campaign_manifest_rechecks_each_frozen_source_and_baseline_page_byte(tmp_path):
    """Catches source and baseline page byte mutation after a manifest was frozen."""

    manifest_path, quality_path = write_valid_campaign(tmp_path, case_count=10)
    loaded = load_campaign_manifest(manifest_path, quality_manifest_path=quality_path)
    source = Path(loaded.cases[0].source_contract_path)
    source.write_bytes(b"changed")
    with pytest.raises(ValueError, match="sha256"):
        load_campaign_manifest(manifest_path, quality_manifest_path=quality_path)

    manifest_path, quality_path = write_valid_campaign(tmp_path / "page", case_count=10)
    loaded = load_campaign_manifest(manifest_path, quality_manifest_path=quality_path)
    baseline = Path(loaded.cases[0].baseline_pages[0].path)
    baseline.write_bytes(b"changed")
    with pytest.raises(ValueError, match="sha256"):
        load_campaign_manifest(manifest_path, quality_manifest_path=quality_path)


def test_loader_rejects_baseline_manifest_byte_drift_without_a_rehashed_case_reference(tmp_path):
    """Catches a changed baseline manifest before trusting its page declarations."""

    manifest_path, quality_path = write_valid_campaign(tmp_path, case_count=10)
    loaded = load_campaign_manifest(manifest_path, quality_manifest_path=quality_path)
    baseline_manifest_path = Path(loaded.cases[0].baseline_bundle_path) / "baseline-manifest.json"
    baseline_manifest_path.write_bytes(baseline_manifest_path.read_bytes() + b"\n")

    with pytest.raises(ValueError, match="baseline manifest sha256"):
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


def test_campaign_manifest_requires_ten_beauty_skincare_cases(tmp_path):
    """Prevents under-sized or non-skincare corpora from satisfying the G4 scope."""

    payload, _ = campaign_payload(tmp_path, case_count=9)
    with pytest.raises(ValueError, match="at least 10"):
        CampaignManifestV4.create(payload)

    payload, _ = campaign_payload(tmp_path / "domain", case_count=10)
    payload["cases"][0]["domain"] = "wellness"
    with pytest.raises(ValueError, match="beauty"):
        CampaignManifestV4.create(payload)


def test_loader_rejects_substituted_threshold_file_even_when_manifest_rehashes_to_it(tmp_path):
    """Prevents a caller from weakening the trusted G4 thresholds by replacement."""

    payload, _ = campaign_payload(tmp_path, case_count=10)
    weakened = tmp_path / "weakened-quality-manifest.json"
    weakened_bytes = json.dumps(
        {"campaign": {"min_topics": 1, "min_pages": 1}},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    weakened.write_bytes(weakened_bytes)
    payload["thresholds_sha256"] = _sha256(weakened_bytes)
    manifest_path = tmp_path / "campaign-manifest.json"
    _write_rehashed_manifest(manifest_path, payload)

    with pytest.raises(ValueError, match="trusted"):
        load_campaign_manifest(manifest_path, quality_manifest_path=weakened)


def test_loader_rejects_correctly_hashed_malformed_source_contract(tmp_path):
    """Prevents a byte-hashed non-publish-package source from seeding a v4 run."""

    payload, quality_path = campaign_payload(tmp_path, case_count=10)
    case = dict(payload["cases"][0])
    malformed = b'{"title":"not a complete publish package"}'
    Path(case["source_contract_path"]).write_bytes(malformed)
    case["source_contract_sha256"] = _sha256(malformed)
    baseline_manifest_path = Path(case["baseline_bundle_path"]) / "baseline-manifest.json"
    baseline_manifest = json.loads(baseline_manifest_path.read_text(encoding="utf-8"))
    baseline_manifest["source_contract_sha256"] = case["source_contract_sha256"]
    baseline_manifest_bytes = json.dumps(
        baseline_manifest, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    baseline_manifest_path.write_bytes(baseline_manifest_bytes)
    case["baseline_manifest_sha256"] = _sha256(baseline_manifest_bytes)
    payload["cases"][0] = _rehash_case(case)
    manifest_path = tmp_path / "campaign-manifest.json"
    _write_rehashed_manifest(manifest_path, payload)

    with pytest.raises(ValueError, match="source contract"):
        load_campaign_manifest(manifest_path, quality_manifest_path=quality_path)


def test_loader_rejects_baseline_manifest_path_that_differs_from_case_page_binding(tmp_path):
    """Prevents a baseline manifest from naming a different in-root PNG with the same hash."""

    payload, quality_path = campaign_payload(tmp_path, case_count=10)
    case = dict(payload["cases"][0])
    root = Path(case["baseline_bundle_path"])
    original = root / "pages" / "page-1.png"
    alternate = root / "pages" / "alternate.png"
    alternate.write_bytes(original.read_bytes())
    baseline_manifest_path = root / "baseline-manifest.json"
    baseline_manifest = json.loads(baseline_manifest_path.read_text(encoding="utf-8"))
    baseline_manifest["pages"][0]["path"] = "pages/alternate.png"
    baseline_manifest_bytes = json.dumps(
        baseline_manifest, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    baseline_manifest_path.write_bytes(baseline_manifest_bytes)
    case["baseline_manifest_sha256"] = _sha256(baseline_manifest_bytes)
    payload["cases"][0] = _rehash_case(case)
    manifest_path = tmp_path / "campaign-manifest.json"
    _write_rehashed_manifest(manifest_path, payload)

    with pytest.raises(ValueError, match="path"):
        load_campaign_manifest(manifest_path, quality_manifest_path=quality_path)


def test_case_evidence_rejects_unknown_or_malformed_critical_page_keys():
    """Prevents regression evidence from smuggling empty or non-existent page identities."""

    page = BaselinePageV4.create(
        {"page_id": "page-1", "path": "page-1.png", "sha256": "a" * 64}
    )
    attempt = AttemptEvidenceV4.create(
        {
            "attempt_id": "attempt-1",
            "run_id": "run-1",
            "candidate_id": "candidate-1",
            "status": "SUCCESS",
            "latency_ms": 1,
        }
    )
    payload = {
        "case_id": "case-01",
        "topic_fingerprint": "b" * 64,
        "run_id": "run-1",
        "candidate_id": "candidate-1",
        "v4_pages": [page.model_dump(mode="json")],
        "attempts": [attempt.model_dump(mode="json")],
        "aesthetic_revision_count": 0,
    }
    for key in ("case-01:", "case-01:page-1:extra", "case-01:unknown"):
        with pytest.raises(ValueError, match="case-qualified"):
            CampaignCaseEvidenceV4.create({**payload, "critical_regression_page_keys": [key]})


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
        identity = BlindVariantIdentityV4.create(
            {"A": "llm_scene_v3", "B": "llm_scene_v4"}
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
                    "blind_variant_identity": identity.model_dump(mode="json"),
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
