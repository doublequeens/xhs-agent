"""Fail-closed G4 release decisions derived only from campaign evidence."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, StrictStr

from src.schemas.v4.runtime import (
    ATTEMPT_TERMINAL_STATUSES,
    AttemptProjection,
    AttemptStarted,
    canonical_json,
)
from src.visual_runtime.attempt_ledger import AttemptLedger

from .v4_campaign import (
    CampaignEvidenceV4,
    CampaignManifestV4,
    _TRUSTED_QUALITY_MANIFEST_PATH,
    _TRUSTED_QUALITY_MANIFEST_SHA256,
    campaign_page_key,
)


_ANONYMOUS_PAGE_RE = re.compile(r"^([AB]):([1-9][0-9]*)$")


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


def _projection_sha256(attempt_ledger: AttemptLedger, attempt_id: str) -> str:
    projection = attempt_ledger.projection(attempt_id)
    return hashlib.sha256(
        canonical_json(projection.model_dump(mode="json")).encode("utf-8")
    ).hexdigest()


def _revision_count(
    projections: list[AttemptProjection], case_id: str
) -> tuple[int, tuple[str, ...]]:
    """Validate one candidate's revision lineage and count non-root revisions."""

    parents: dict[str, str | None] = {}
    failures: list[str] = []
    for projection in projections:
        existing_parent = parents.setdefault(
            projection.revision_id, projection.parent_revision_id
        )
        if existing_parent != projection.parent_revision_id:
            failures.append(
                f"case {case_id} revision {projection.revision_id} has conflicting parents"
            )
    roots = [revision_id for revision_id, parent in parents.items() if parent is None]
    if len(roots) != 1:
        failures.append(
            f"case {case_id} revision lineage requires exactly one root; found {len(roots)}"
        )
    for revision_id, parent in parents.items():
        if parent is not None and parent not in parents:
            failures.append(
                f"case {case_id} revision {revision_id} references unknown parent {parent}"
            )
        if parent == revision_id:
            failures.append(f"case {case_id} revision {revision_id} is self-parented")
    for revision_id in parents:
        visited: set[str] = set()
        current = revision_id
        while current in parents and current not in visited:
            visited.add(current)
            parent = parents[current]
            if parent is None:
                break
            current = parent
        else:
            failures.append(f"case {case_id} revision lineage contains a cycle at {current}")
    return max(len(parents) - 1, 0), tuple(failures)


def derive_campaign_metrics(
    manifest: CampaignManifestV4,
    evidence: CampaignEvidenceV4,
    *,
    attempt_ledger: AttemptLedger,
) -> CampaignMetricsV4:
    """Revalidate evidence and derive all request metrics from durable ledger events."""

    evidence.validate_integrity(manifest)
    started_by_identity: dict[tuple[str, str], list[AttemptStarted]] = {}
    for event in attempt_ledger.events():
        if isinstance(event, AttemptStarted):
            started_by_identity.setdefault(
                (event.run_id, event.candidate_id), []
            ).append(event)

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
    manifest_cases = {case.case_id: case for case in manifest.cases}

    for case in evidence.cases:
        case_identity = (case.run_id, case.candidate_id)
        if case_identity in seen_case_candidates:
            integrity_failures.append(
                f"case {case.case_id} reuses run/candidate identity {case_identity!r}"
            )
        seen_case_candidates.add(case_identity)

        starts = started_by_identity.get(case_identity, [])
        expected_attempt_ids = {started.attempt_id for started in starts}
        references = {reference.attempt_id: reference for reference in case.attempts}
        reference_attempt_ids = set(references)
        if reference_attempt_ids != expected_attempt_ids:
            integrity_failures.append(
                f"case {case.case_id} evidence attempt IDs must exactly match durable ledger starts"
            )
        maximum_attempts = max(maximum_attempts, len(expected_attempt_ids))

        projections = []
        for started in starts:
            if started.attempt_id in seen_attempt_ids:
                integrity_failures.append(
                    f"attempt {started.attempt_id} appears more than once in campaign evidence"
                )
            seen_attempt_ids.add(started.attempt_id)
            projection = attempt_ledger.projection(started.attempt_id)
            projections.append(projection)
            reference = references.get(started.attempt_id)
            if (
                reference is not None
                and reference.projection_sha256
                != _projection_sha256(attempt_ledger, started.attempt_id)
            ):
                integrity_failures.append(
                    f"attempt {started.attempt_id} projection_sha256 does not match durable ledger projection"
                )
            if (
                projection.status not in ATTEMPT_TERMINAL_STATUSES
                or projection.terminal_sequence is None
                or (projection.completed_at is None and projection.reconciled_at is None)
            ):
                integrity_failures.append(
                    f"attempt {started.attempt_id} lacks an acceptable durable terminal event "
                    f"(status={projection.status})"
                )
                continue
            if projection.completed_at is None:
                integrity_failures.append(
                    f"attempt {started.attempt_id} has no completed_at timestamp for elapsed-time evaluation"
                )
                continue
            wall_elapsed_ms = (
                projection.completed_at - projection.started_at
            ).total_seconds() * 1000
            maximum_request_ms = max(
                maximum_request_ms,
                math.ceil(max(projection.latency_ms or 0, wall_elapsed_ms)),
            )

        revision_count, revision_failures = _revision_count(projections, case.case_id)
        maximum_revisions = max(maximum_revisions, revision_count)
        integrity_failures.extend(revision_failures)

        critical_regressions.extend(case.critical_regression_page_keys)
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
        for issue in case.decision.critical_page_issues:
            match = _ANONYMOUS_PAGE_RE.fullmatch(issue)
            if match is None:
                # Legacy/unrecognized issue text cannot be attributed safely;
                # retain the fail-closed behavior instead of discarding it.
                critical_regressions.append(issue)
                continue
            side, raw_ordinal = match.groups()
            ordinal = int(raw_ordinal)
            version = getattr(case.blind_variant_identity, side)
            pages = (
                case.v4_pages
                if version == "llm_scene_v4"
                else manifest_cases[case.case_id].baseline_pages
            )
            if ordinal > len(pages):
                integrity_failures.append(
                    f"case {case.case_id} anonymous critical page {issue} is outside its bound carousel"
                )
                continue
            if version == "llm_scene_v4":
                critical_regressions.append(
                    campaign_page_key(case.case_id, pages[ordinal - 1].page_id)
                )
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
    *,
    attempt_ledger: AttemptLedger,
) -> ReleaseGateResult:
    """Evaluate fixed G4 thresholds without accepting aggregate overrides."""

    thresholds = _trusted_thresholds(quality_manifest, campaign_manifest)
    metrics = derive_campaign_metrics(
        campaign_manifest, evidence, attempt_ledger=attempt_ledger
    )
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
