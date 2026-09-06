"""Critic calibration over the immutable G4 quality-manifest corpus.

The calibration gate runs a critic (repeatedly) over the immutable
quality-manifest corpus and requires:

- every human-rated positive cover passes (missed positives fail closed);
- the known negative inner pages do not ALL pass (a scripted
  pass-everything critic lists every negative as a false pass and fails);
- zero critical human regressions (a negative page the human rates
  unpublishable that the critic waved through);
- stable repeated final decisions per page across runs.

Campaign evidence and G4 release thresholds are evaluated independently in
``v4_campaign_gate``.  A later composition step is responsible for combining
the two gates only after blind decisions have been locked.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .v4_campaign import campaign_page_key


@dataclass(frozen=True)
class CalibrationResult:
    gate_passed: bool
    missed_positive_pages: tuple[str, ...]
    false_passed_negative_pages: tuple[str, ...]
    critical_regressions: tuple[str, ...]
    unstable_pages: tuple[str, ...]
    reasons: tuple[str, ...]


def load_quality_manifest(
    path: Path, *, expect_sha256: str | None = None
) -> dict[str, Any]:
    raw = Path(path).read_bytes()
    if expect_sha256 is not None and hashlib.sha256(raw).hexdigest() != expect_sha256:
        raise ValueError("quality manifest bytes differ from the expected corpus hash")
    manifest = json.loads(raw.decode("utf-8"))
    if not isinstance(manifest.get("cases"), list) or not manifest["cases"]:
        raise ValueError("quality manifest requires a non-empty case corpus")
    for case in manifest["cases"]:
        labels = {page["label"] for page in case["pages"]}
        if "positive" not in labels or "negative" not in labels:
            raise ValueError(
                f"quality case {case.get('case_id')!r} must carry positive and negative labels"
            )
    return manifest


def _final_decision(runs: Sequence[Mapping[str, bool]], page_key: str) -> bool:
    votes = [run[page_key] for run in runs]
    return sum(votes) * 2 > len(votes)


def _page_labels(manifest: Mapping[str, Any]) -> dict[str, str]:
    page_labels: dict[str, str] = {}
    for case in manifest["cases"]:
        for page in case["pages"]:
            key = campaign_page_key(case["case_id"], page["page_id"])
            if key in page_labels:
                raise ValueError(f"duplicate case-qualified page identity: {key}")
            page_labels[key] = page["label"]
    return page_labels


def _validate_critic_run_keys(
    run: Mapping[str, bool], expected_keys: set[str]
) -> None:
    run_keys = tuple(run)
    seen: set[str] = set()
    duplicate_keys: list[str] = []
    for key in run_keys:
        if key in seen:
            duplicate_keys.append(key)
        seen.add(key)
    if duplicate_keys:
        raise ValueError(
            f"critic run contains duplicate case-qualified page identities: "
            f"{sorted(set(duplicate_keys))[:3]}"
        )

    unqualified = tuple(
        key for key in run_keys if not isinstance(key, str) or ":" not in key
    )
    if unqualified:
        raise ValueError(
            f"critic run keys must be case-qualified (case_id:page_id): "
            f"{list(unqualified[:3])}"
        )

    run_key_set = set(run_keys)
    missing = expected_keys - run_key_set
    if missing:
        raise ValueError(
            f"critic run is missing page decisions: {sorted(missing)[:3]}"
        )
    extra = run_key_set - expected_keys
    if extra:
        raise ValueError(
            f"critic run contains extra page decisions: {sorted(extra)[:3]}"
        )


def _validate_human_regression_keys(
    human_regressions: Sequence[str], expected_keys: set[str]
) -> tuple[str, ...]:
    regression_keys = tuple(human_regressions)
    seen: set[str] = set()
    duplicate_keys: list[str] = []
    for key in regression_keys:
        if key in seen:
            duplicate_keys.append(key)
        seen.add(key)
    if duplicate_keys:
        raise ValueError(
            f"human regressions contain duplicate case-qualified page identities: "
            f"{sorted(set(duplicate_keys))[:3]}"
        )

    unqualified = tuple(
        key
        for key in regression_keys
        if not isinstance(key, str) or ":" not in key
    )
    if unqualified:
        raise ValueError(
            f"human regression keys must be case-qualified (case_id:page_id): "
            f"{list(unqualified[:3])}"
        )

    unknown = set(regression_keys) - expected_keys
    if unknown:
        raise ValueError(
            f"human regression keys are unknown to the manifest: "
            f"{sorted(unknown)[:3]}"
        )
    return regression_keys


def evaluate_calibration(
    manifest: Mapping[str, Any],
    critic_runs: Sequence[Mapping[str, bool]],
    *,
    human_regressions: Sequence[str] = (),
) -> CalibrationResult:
    if len(critic_runs) < 2:
        raise ValueError("calibration requires at least two independent critic runs")
    page_labels = _page_labels(manifest)
    positives = tuple(key for key, label in page_labels.items() if label == "positive")
    negatives = tuple(key for key, label in page_labels.items() if label == "negative")
    all_pages = set(page_labels)
    for run in critic_runs:
        _validate_critic_run_keys(run, all_pages)
    regression_keys = _validate_human_regression_keys(human_regressions, all_pages)

    missed = tuple(p for p in positives if not _final_decision(critic_runs, p))
    false_passed = tuple(p for p in negatives if _final_decision(critic_runs, p))
    regressions = tuple(p for p in regression_keys if p in false_passed)
    unstable = tuple(
        sorted(
            page
            for page in all_pages
            if len({run[page] for run in critic_runs}) > 1
        )
    )
    reasons: list[str] = []
    if missed:
        reasons.append(f"missed positive covers: {list(missed)}")
    if false_passed and len(false_passed) == len(negatives):
        reasons.append("every known negative page passed: the critic cannot catch known-bad design")
    elif false_passed:
        reasons.append(f"false-passed negative pages: {list(false_passed)}")
    if regressions:
        reasons.append(f"critical human regressions waved through: {list(regressions)}")
    if unstable:
        reasons.append(f"unstable repeated decisions: {list(unstable)}")
    return CalibrationResult(
        gate_passed=not reasons,
        missed_positive_pages=missed,
        false_passed_negative_pages=false_passed,
        critical_regressions=regressions,
        unstable_pages=unstable,
        reasons=tuple(reasons),
    )
