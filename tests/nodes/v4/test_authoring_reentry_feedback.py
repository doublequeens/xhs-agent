"""Revision re-entry must send a genuinely different authoring request.

The gateway fingerprints requests by payload, so a revision re-entry with an
unchanged payload silently reuses the rejected draft and deterministically
reproduces the same Q1 failure (observed on runs 23/25).  When the state
carries revision history, ``visual_authoring_node`` must include explicit
failure feedback in the prompt and payload — new fingerprint, actionable
guidance — while a fresh first pass must stay byte-identical to preserve the
resume/reuse semantics.
"""

from __future__ import annotations

from typing import Any

from src.nodes.v4.authoring import visual_authoring_node
from src.schemas.v4.revision import (
    FailureFingerprintV4,
    NormalizedFailureV4,
)
from src.visual_design.v4.revisions import append_revision_event, route_revision

from tests.nodes.v4.test_authoring import RecordingGateway, _draft, _state


def _authoring_history() -> tuple[Any, ...]:
    failure = NormalizedFailureV4.from_fingerprint(
        FailureFingerprintV4.create(
            node="V4_AUTHORING_QA",
            page_id="page-2",
            failure_code="COMPOSITION_REPEATED",
            affected_fragment_ids=(),
            geometry_region=None,
        )
    )
    request = route_revision(
        failure, history=(), candidate_id="candidate-1", prior_revision_id=None
    )
    event = append_revision_event(
        request, failure, candidate_id="candidate-1", revision_id="revision-1"
    )
    return (event,)


def test_authoring_reentry_payload_carries_prior_failure_feedback() -> None:
    state = _state()
    state["revision_history_v4"] = _authoring_history()
    gateway = RecordingGateway(_draft(), [])

    visual_authoring_node(state, gateway=gateway)

    payload = gateway.calls[0][0].payload
    assert payload["revision_feedback"]["prior_revisions"] == 1
    assert "COMPOSITION_REPEATED" in payload["revision_feedback"]["failed_checks"][0]["failure_codes"]
    assert "page-2" in payload["revision_feedback"]["failed_checks"][0]["affected_pages"]
    assert "COMPOSITION_REPEATED" in payload["prompt"]
    assert "page-2" in payload["prompt"]


def test_authoring_reentry_feedback_tolerates_checkpoint_rebuilt_events() -> None:
    """LangGraph rebuilds persisted events with model_construct: nested raw dicts."""

    state = _state()
    state["revision_history_v4"] = tuple(
        event.model_dump(mode="python") for event in _authoring_history()
    )
    gateway = RecordingGateway(_draft(), [])

    visual_authoring_node(state, gateway=gateway)

    payload = gateway.calls[0][0].payload
    assert payload["revision_feedback"]["prior_revisions"] == 1
    assert "COMPOSITION_REPEATED" in payload["prompt"]


def test_authoring_first_pass_payload_has_no_revision_feedback() -> None:
    gateway = RecordingGateway(_draft(), [])

    visual_authoring_node(_state(), gateway=gateway)

    payload = gateway.calls[0][0].payload
    assert "revision_feedback" not in payload
    assert "Revision feedback" not in payload["prompt"]


def test_adjacent_repeated_first_composition_normalizes_locally() -> None:
    """Run 41: one COMPOSITION_REPEATED exhausted the whole candidate budget.
    Adjacent first-composition deduplication is deterministic over the
    provider's own candidate lists and must not need a revision round."""

    from src.nodes.v4.authoring import _normalize_adjacent_first_compositions
    from src.schemas.v4.direction import PageBriefDraftV4

    def _page(page_id: str, compositions: tuple[str, ...]) -> PageBriefDraftV4:
        return PageBriefDraftV4(
            page_id=page_id,
            sequence=int(page_id.split("-")[1]),
            fragment_refs=(f"fragment-{page_id}",),
            visual_priority=(f"fragment-{page_id}",),
            density_budget="low",
            preferred_compositions=compositions,
        )

    pages = (
        _page("page-1", ("editorial_hero", "step_flow")),
        _page("page-2", ("editorial_hero", "checklist")),
        _page("page-3", ("editorial_hero",)),  # no alternative
    )
    normalized = _normalize_adjacent_first_compositions(pages)

    assert normalized[0].preferred_compositions[0] == "editorial_hero"
    assert normalized[1].preferred_compositions[0] == "checklist"
    # No alternative: kept as declared (Q1 still owns the final verdict).
    assert normalized[2].preferred_compositions == ("editorial_hero",)


def test_three_consecutive_high_densities_clamp_to_medium() -> None:
    """Run 45: DENSITY_CURVE_UNBALANCED. Three-plus consecutive high-density
    pages clamp every third one down to medium in both the narrative curve
    and the page budgets, keeping them equal."""

    from src.nodes.v4.authoring import _normalize_density_curve
    from src.schemas.v4.direction import (
        CarouselNarrativeDraftV4,
        PageBriefDraftV4,
        PageBriefSetDraftV4,
        VisualAuthoringDraftV4,
    )

    def _page(sequence: int, density: str) -> PageBriefDraftV4:
        return PageBriefDraftV4(
            page_id=f"page-{sequence}",
            sequence=sequence,
            fragment_refs=(f"fragment-{sequence}",),
            visual_priority=(f"fragment-{sequence}",),
            density_budget=density,
            preferred_compositions=("step_flow",),
        )

    draft = VisualAuthoringDraftV4(
        narrative=CarouselNarrativeDraftV4(
            template_family="pink_red",
            page_count=5,
            beats=(),
            density_curve=("high", "high", "high", "high", "low"),
            variation_strategy="alternate",
            continuity_strategy="carry",
            art_direction="clean",
        ),
        page_brief_set=PageBriefSetDraftV4(
            pages=(
                _page(1, "high"),
                _page(2, "high"),
                _page(3, "high"),
                _page(4, "high"),
                _page(5, "low"),
            )
        ),
    )

    normalized = _normalize_density_curve(draft)

    assert normalized.narrative.density_curve == ("high", "high", "medium", "high", "low")
    assert tuple(page.density_budget for page in normalized.page_brief_set.pages) == (
        "high",
        "high",
        "medium",
        "high",
        "low",
    )
