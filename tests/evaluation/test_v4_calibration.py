"""Critic calibration gate over the immutable quality-manifest corpus."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.evaluation.v4_calibration import (
    evaluate_calibration,
    evaluate_release_gate,
    load_quality_manifest,
)
from src.evaluation.v4_campaign import campaign_page_key

MANIFEST = Path(__file__).resolve().parents[1] / "fixtures" / "llm_scene_v4" / "quality_manifest.json"


def quality_manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def scripted_critic_that_passes_all(manifest: dict) -> list[dict]:
    return [
        {
            campaign_page_key(case["case_id"], page["page_id"]): True
            for case in manifest["cases"]
            for page in case["pages"]
        }
    ] * 2


def honest_critic(manifest: dict) -> list[dict]:
    run = {
        campaign_page_key(case["case_id"], page["page_id"]): page["label"] == "positive"
        for case in manifest["cases"]
        for page in case["pages"]
    }
    return [dict(run), dict(run)]


def test_calibration_counts_same_page_id_in_different_cases_separately():
    manifest = quality_manifest()
    run = {
        campaign_page_key(case["case_id"], page["page_id"]): page["label"] == "positive"
        for case in manifest["cases"]
        for page in case["pages"]
    }
    result = evaluate_calibration(manifest, [run, dict(run)])
    assert result.gate_passed is True
    assert len(run) == sum(len(case["pages"]) for case in manifest["cases"])


def test_unqualified_critic_run_is_rejected():
    manifest = quality_manifest()
    run = {page["page_id"]: True for case in manifest["cases"] for page in case["pages"]}
    with pytest.raises(ValueError, match="case-qualified"):
        evaluate_calibration(manifest, [run, dict(run)])


def test_missing_qualified_critic_identity_is_rejected():
    manifest = quality_manifest()
    run = honest_critic(manifest)[0]
    missing_key = campaign_page_key(manifest["cases"][0]["case_id"], "page-1")
    del run[missing_key]
    with pytest.raises(ValueError, match=missing_key):
        evaluate_calibration(manifest, [run, dict(run)])


def test_extra_qualified_critic_identity_is_rejected():
    manifest = quality_manifest()
    run = honest_critic(manifest)[0]
    run["beauty-20260805:page-99"] = True
    with pytest.raises(ValueError, match="extra"):
        evaluate_calibration(manifest, [run, dict(run)])


def test_duplicate_manifest_page_identity_is_rejected():
    manifest = quality_manifest()
    duplicate = dict(manifest["cases"][0]["pages"][0])
    manifest["cases"][0]["pages"].append(duplicate)
    with pytest.raises(ValueError, match="duplicate"):
        evaluate_calibration(manifest, honest_critic(manifest))


def test_release_gate_rejects_known_negative_false_passes():
    manifest = quality_manifest()
    result = evaluate_calibration(manifest, scripted_critic_that_passes_all(manifest))
    assert result.gate_passed is False
    assert result.false_passed_negative_pages
    assert len(result.false_passed_negative_pages) == sum(
        page["label"] == "negative"
        for case in manifest["cases"]
        for page in case["pages"]
    )


def test_honest_critic_passes_the_calibration_gate():
    manifest = quality_manifest()
    result = evaluate_calibration(manifest, honest_critic(manifest))
    assert result.gate_passed is True
    assert result.false_passed_negative_pages == ()
    assert result.missed_positive_pages == ()
    assert result.unstable_pages == ()


def test_missed_positive_cover_fails_closed():
    manifest = quality_manifest()
    runs = honest_critic(manifest)
    positive_id = next(
        campaign_page_key(case["case_id"], page["page_id"])
        for case in manifest["cases"]
        for page in case["pages"]
        if page["label"] == "positive"
    )
    for run in runs:
        run[positive_id] = False
    result = evaluate_calibration(manifest, runs)
    assert result.gate_passed is False
    assert result.missed_positive_pages == (positive_id,)


def test_unstable_repeated_decisions_fail_the_gate():
    manifest = quality_manifest()
    runs = honest_critic(manifest)
    negative_id = next(
        campaign_page_key(case["case_id"], page["page_id"])
        for case in manifest["cases"]
        for page in case["pages"]
        if page["label"] == "negative"
    )
    runs[1][negative_id] = True
    result = evaluate_calibration(manifest, runs)
    assert result.gate_passed is False
    assert negative_id in result.unstable_pages


def test_critical_human_regression_fails_the_gate():
    manifest = quality_manifest()
    negative_id = next(
        campaign_page_key(case["case_id"], page["page_id"])
        for case in manifest["cases"]
        for page in case["pages"]
        if page["label"] == "negative"
    )
    runs = honest_critic(manifest)
    for run in runs:
        run[negative_id] = True  # critic waved an unpublishable page through
    result = evaluate_calibration(manifest, runs, human_regressions=(negative_id,))
    assert result.gate_passed is False
    assert result.critical_regressions == (negative_id,)


def test_release_gate_aggregates_predeclared_campaign_thresholds():
    manifest = quality_manifest()
    runs = honest_critic(manifest)
    result = evaluate_release_gate(
        manifest,
        runs,
        better_or_equal_ratio=0.85,
        topics=10,
        pages=80,
        max_attempts_per_candidate=9,
        max_request_ms=30_000,
    )
    assert result.gate_passed is True
    failing = evaluate_release_gate(
        manifest,
        runs,
        better_or_equal_ratio=0.5,
        topics=10,
        pages=80,
        max_attempts_per_candidate=9,
        max_request_ms=30_000,
    )
    assert failing.gate_passed is False
    assert failing.reasons


def test_load_quality_manifest_verifies_corpus_integrity():
    loaded = load_quality_manifest(MANIFEST)
    assert loaded is not None
    with pytest.raises(Exception):
        load_quality_manifest(MANIFEST, expect_sha256="0" * 64)


def test_release_gate_enforces_the_predeclared_aesthetic_revision_budget():
    manifest = quality_manifest()
    runs = honest_critic(manifest)
    over_budget = evaluate_release_gate(
        manifest,
        runs,
        better_or_equal_ratio=0.9,
        topics=10,
        pages=80,
        max_attempts_per_candidate=9,
        max_request_ms=30_000,
        max_aesthetic_revisions=3,
    )
    assert over_budget.gate_passed is False
    assert any("aesthetic" in reason for reason in over_budget.reasons)
    within_budget = evaluate_release_gate(
        manifest,
        runs,
        better_or_equal_ratio=0.9,
        topics=10,
        pages=80,
        max_attempts_per_candidate=9,
        max_request_ms=30_000,
        max_aesthetic_revisions=2,
    )
    assert within_budget.gate_passed is True
