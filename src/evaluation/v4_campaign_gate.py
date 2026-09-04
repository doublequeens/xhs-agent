"""Fail-closed G4 release decisions derived only from campaign evidence."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, StrictStr

from src.schemas.v4.runtime import ATTEMPT_TERMINAL_STATUSES

from .v4_campaign import (
    CampaignEvidenceV4,
    CampaignManifestV4,
    _TRUSTED_QUALITY_MANIFEST_PATH,
    _TRUSTED_QUALITY_MANIFEST_SHA256,
)


class CampaignThresholdsV4(BaseModel):
    """Strict projection of the predeclared canonical G4 thresholds."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    min_topics: StrictInt = Field(ge=1)
    min_pages: StrictInt = Field(ge=1)
    min_better_or_equal_ratio: StrictFloat = Field(ge=0.0, le=1.0)
    max_attempts_per_candidate: StrictInt = Field(ge=1)
    max_aesthetic_revisions: StrictInt = Field(ge=0)
    max_request_ms: StrictInt = Field(ge=1)
    note: StrictStr = Field(min_length=1)


@dataclass(frozen=True)
class CampaignMetricsV4:
    topic_count: int
    v4_page_count: int
    better_or_equal_count: int
    better_or_equal_ratio: float
    critical_regressions: tuple[str, ...]
    critical_regression_count: int
    max_attempts_per_candidate: int
    max_request_ms: int
    max_aesthetic_revisions: int
    integrity_failures: tuple[str, ...]


@dataclass(frozen=True)
class ReleaseGateResult:
    gate_passed: bool
    metrics: CampaignMetricsV4
    reasons: tuple[str, ...]


def _trusted_thresholds(
    quality_manifest: Mapping[str, Any], campaign_manifest: CampaignManifestV4
) -> CampaignThresholdsV4:
    try:
        raw = _TRUSTED_QUALITY_MANIFEST_PATH.read_bytes()
        trusted = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("trusted G4 quality manifest is not readable canonical JSON") from error
    digest = hashlib.sha256(raw).hexdigest()
    if digest != _TRUSTED_QUALITY_MANIFEST_SHA256:
        raise ValueError("trusted G4 quality manifest sha256 drifted")
    if not isinstance(quality_manifest, Mapping) or dict(quality_manifest) != trusted:
        raise ValueError("quality_manifest must exactly match the trusted G4 quality manifest")
    if campaign_manifest.thresholds_sha256 != digest:
        raise ValueError(
            "campaign thresholds_sha256 does not match the trusted G4 quality manifest"
        )
    return CampaignThresholdsV4.model_validate(trusted["campaign"])


def derive_campaign_metrics(
    manifest: CampaignManifestV4, evidence: CampaignEvidenceV4
) -> CampaignMetricsV4:
    """Revalidate and reduce raw per-case evidence into G4 campaign metrics."""

    evidence.validate_integrity(manifest)
    topic_count = len({case.topic_fingerprint for case in manifest.cases})
    v4_page_count = sum(len(case.v4_pages) for case in evidence.cases)
    better_or_equal_count = 0
    critical_regressions: list[str] = []
    integrity_failures: list[str] = []
    maximum_attempts = 0
    maximum_request_ms = 0
    maximum_revisions = 0
    seen_case_candidates: set[tuple[str, str]] = set()
    seen_attempt_ids: set[str] = set()

    for case in evidence.cases:
        case_identity = (case.run_id, case.candidate_id)
        if case_identity in seen_case_candidates:
            integrity_failures.append(
                f"case {case.case_id} reuses run/candidate identity {case_identity!r}"
            )
        seen_case_candidates.add(case_identity)

        maximum_attempts = max(maximum_attempts, len(case.attempts))
        maximum_revisions = max(maximum_revisions, case.aesthetic_revision_count)
        if not case.attempts:
            integrity_failures.append(
                f"case {case.case_id} has no terminal attempt evidence"
            )
        for attempt in case.attempts:
            maximum_request_ms = max(maximum_request_ms, attempt.latency_ms)
            if attempt.attempt_id in seen_attempt_ids:
                integrity_failures.append(
                    f"attempt {attempt.attempt_id} appears more than once in campaign evidence"
                )
            seen_attempt_ids.add(attempt.attempt_id)
            if (attempt.run_id, attempt.candidate_id) != case_identity:
                integrity_failures.append(
                    f"attempt {attempt.attempt_id} has unexpected run/candidate identity"
                )
            if attempt.status not in ATTEMPT_TERMINAL_STATUSES:
                integrity_failures.append(
                    f"attempt {attempt.attempt_id} lacks known terminal cleanup evidence "
                    f"(status={attempt.status})"
                )

        critical_regressions.extend(case.critical_regression_page_keys)
        if case.decision is not None:
            critical_regressions.extend(case.decision.critical_page_issues)
        if case.decision is None:
            integrity_failures.append(
                f"case {case.case_id} is missing its terminal blind decision"
            )
            continue
        if case.blind_variant_identity is None:
            integrity_failures.append(
                f"case {case.case_id} is missing its private A/B identity evidence"
            )
            continue
        if case.decision.decision == "EQUAL":
            better_or_equal_count += 1
            continue
        winning_label = case.decision.decision[0]
        if getattr(case.blind_variant_identity, winning_label) == "llm_scene_v4":
            better_or_equal_count += 1

    ratio = better_or_equal_count / topic_count if topic_count else 0.0
    critical_tuple = tuple(critical_regressions)
    return CampaignMetricsV4(
        topic_count=topic_count,
        v4_page_count=v4_page_count,
        better_or_equal_count=better_or_equal_count,
        better_or_equal_ratio=ratio,
        critical_regressions=critical_tuple,
        critical_regression_count=len(critical_tuple),
        max_attempts_per_candidate=maximum_attempts,
        max_request_ms=maximum_request_ms,
        max_aesthetic_revisions=maximum_revisions,
        integrity_failures=tuple(integrity_failures),
    )


def evaluate_release_gate(
    quality_manifest: Mapping[str, Any],
    campaign_manifest: CampaignManifestV4,
    evidence: CampaignEvidenceV4,
) -> ReleaseGateResult:
    """Evaluate fixed G4 thresholds without accepting aggregate overrides."""

    thresholds = _trusted_thresholds(quality_manifest, campaign_manifest)
    metrics = derive_campaign_metrics(campaign_manifest, evidence)
    reasons = list(metrics.integrity_failures)
    if metrics.topic_count < thresholds.min_topics:
        reasons.append(
            f"campaign covered {metrics.topic_count} topics; requires {thresholds.min_topics}"
        )
    if metrics.v4_page_count < thresholds.min_pages:
        reasons.append(
            f"campaign covered {metrics.v4_page_count} v4 pages; requires {thresholds.min_pages}"
        )
    if metrics.better_or_equal_ratio < thresholds.min_better_or_equal_ratio:
        reasons.append(
            f"better-or-equal ratio {metrics.better_or_equal_ratio:.3f} is below the "
            f"predeclared threshold {thresholds.min_better_or_equal_ratio:.2f}"
        )
    if metrics.critical_regressions:
        reasons.append(
            f"critical v4 regressions: {list(metrics.critical_regressions)}"
        )
    if metrics.max_attempts_per_candidate > thresholds.max_attempts_per_candidate:
        reasons.append(
            f"candidate used {metrics.max_attempts_per_candidate} attempts; budget is "
            f"{thresholds.max_attempts_per_candidate}"
        )
    if metrics.max_aesthetic_revisions > thresholds.max_aesthetic_revisions:
        reasons.append(
            f"candidate consumed {metrics.max_aesthetic_revisions} aesthetic revisions; "
            f"budget is {thresholds.max_aesthetic_revisions}"
        )
    if metrics.max_request_ms > thresholds.max_request_ms:
        reasons.append(
            f"request took {metrics.max_request_ms}ms; deadline budget is "
            f"{thresholds.max_request_ms}ms"
        )
    return ReleaseGateResult(
        gate_passed=not reasons,
        metrics=metrics,
        reasons=tuple(reasons),
    )


__all__ = [
    "CampaignMetricsV4",
    "CampaignThresholdsV4",
    "ReleaseGateResult",
    "derive_campaign_metrics",
    "evaluate_release_gate",
]
