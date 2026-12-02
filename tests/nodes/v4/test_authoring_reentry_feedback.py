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


def _oversized_history() -> tuple[Any, ...]:
    from src.nodes.v4.revision_feedback import revision_feedback  # noqa: F401

    failure = NormalizedFailureV4.from_fingerprint(
        FailureFingerprintV4.create(
            node="V4_AUTHORING_QA",
            page_id="page-007",
            failure_code="PAGE_CONTENT_OVERSIZED",
            affected_fragment_ids=(),
            geometry_region=None,
        )
    )
    request = route_revision(
        failure, history=(), candidate_id="candidate-1", prior_revision_id=None
    )
    return (
        append_revision_event(
            request, failure, candidate_id="candidate-1", revision_id="revision-1"
        ),
    )


def test_revision_feedback_carries_repair_hint_for_content_volume() -> None:
    """Runs 2026-09-20 (x3 candidates): REPAGINATE feedback carried only codes
    and page ids, so the model played whack-a-mole — fixing the flagged page
    by pushing fragments onto another page until the budget exhausted. The
    feedback must carry an explicit repair hint (redistribute OR raise
    page_count within 5..18) for content-volume failures."""
    from src.nodes.v4.revision_feedback import revision_feedback

    feedback = revision_feedback(_oversized_history())

    assert feedback is not None
    hints = feedback["repair_hints"]
    assert any("page_count" in hint for hint in hints)
    assert any("6 fragments" in hint or "200" in hint for hint in hints)


def test_authoring_reentry_prompt_embeds_repair_hint() -> None:
    state = _state()
    state["revision_history_v4"] = _oversized_history()
    gateway = RecordingGateway(_draft(), [])

    visual_authoring_node(state, gateway=gateway)

    payload = gateway.calls[0][0].payload
    assert "repair_hints" in payload["revision_feedback"]
    assert "page_count" in payload["prompt"]


def test_repair_hints_absent_when_no_hinted_code_present() -> None:
    from src.nodes.v4.revision_feedback import revision_feedback

    feedback = revision_feedback(_authoring_history())

    assert feedback is not None
    assert feedback["repair_hints"] == ()


def test_revision_feedback_carries_repair_hints_for_beat_binding_codes() -> None:
    """Runs 2026-09-20 (candidates 2-4): BEAT_TASK_KIND_MISMATCH recurred after
    REPAGINATE because the feedback said nothing about the role-compatibility
    rule; BEAT_FRAGMENT_BINDING_MISMATCH likewise (page refs must exactly equal
    the beat's). Hints must name the exact rule so one round suffices."""
    from src.nodes.v4.revision_feedback import revision_feedback

    def _history_for(code: str):
        failure = NormalizedFailureV4.from_fingerprint(
            FailureFingerprintV4.create(
                node="V4_AUTHORING_QA",
                page_id="page-1",
                failure_code=code,
                affected_fragment_ids=("fragment-1",),
                geometry_region=None,
            )
        )
        request = route_revision(
            failure, history=(), candidate_id="candidate-1", prior_revision_id=None
        )
        return (
            append_revision_event(
                request, failure, candidate_id="candidate-1", revision_id="revision-1"
            ),
        )

    task_kind_feedback = revision_feedback(_history_for("BEAT_TASK_KIND_MISMATCH"))
    assert any(
        "task_kind_compatible_roles" in hint for hint in task_kind_feedback["repair_hints"]
    )

    binding_feedback = revision_feedback(_history_for("BEAT_FRAGMENT_BINDING_MISMATCH"))
    assert any(
        "exactly" in hint and "fragment_refs" in hint
        for hint in binding_feedback["repair_hints"]
    )


def test_authoring_reentry_clears_stale_normalized_failures() -> None:
    """Run 2026-09-20T1705: the composition-originated normalized failures
    persisted in checkpoint state; after the authoring re-entry the next
    revision derivation mixed them with the fresh Q1 result and tripped the
    boundary guard. The re-entry target must clear them."""
    from src.schemas.v4.revision import FailureFingerprintV4, NormalizedFailureV4

    stale = NormalizedFailureV4.from_fingerprint(
        FailureFingerprintV4.create(
            node="V4_AUTHORING_QA",
            page_id="page-002",
            failure_code="PAGE_CONTENT_OVERSIZED",
            affected_fragment_ids=(),
            geometry_region=None,
        )
    )
    state = _state()
    state["revision_history_v4"] = _oversized_history()
    state["normalized_failures_v4"] = (stale,)
    gateway = RecordingGateway(_draft(), [])

    patch = visual_authoring_node(state, gateway=gateway)

    assert patch["normalized_failures_v4"] is None


def test_authoring_prompt_requires_whole_set_revalidation() -> None:
    """Option-3 tuning (2026-09-20): candidates kept fixing only the flagged
    pages and re-breaking earlier constraints elsewhere, exhausting the
    budget. The base prompt must demand a whole-set re-validation pass before
    responding."""
    from src.nodes.v4.authoring import _load_prompt

    prompt = _load_prompt()
    assert "Re-validate the WHOLE set" in prompt
    assert "10." in prompt


def test_authoring_reentry_feedback_demands_whole_set_revalidation() -> None:
    state = _state()
    state["revision_history_v4"] = _oversized_history()
    gateway = RecordingGateway(_draft(), [])

    visual_authoring_node(state, gateway=gateway)

    prompt = gateway.calls[0][0].payload["prompt"]
    assert "re-validate the whole set" in prompt


def test_narrative_role_runs_normalized_locally() -> None:
    """Run 2026-09-20T2344: ten NARRATIVE_ROLE_REPEATED findings survived a
    whole-set revalidation round and exhausted the candidate — the provider
    assigns a task-kind-derived constant role to nearly every page. Like
    run 41's composition alternation, breaking three-in-a-row role runs is
    deterministic constraint satisfaction over the provider's own labels and
    must not consume a revision round."""
    from src.nodes.v4.authoring import _normalize_narrative_roles
    from src.schemas.v4.direction import PageBriefDraftV4

    def _page(page_id: str, role: str) -> PageBriefDraftV4:
        return PageBriefDraftV4(
            page_id=page_id,
            sequence=int(page_id.split("-")[1]),
            narrative_role=role,
            beat_ref=f"beat-{page_id}",
            fragment_refs=(f"fragment-{page_id}",),
            visual_priority=(f"fragment-{page_id}",),
            density_budget="medium",
            preferred_compositions=("editorial_hero",),
        )

    pages = tuple(
        _page(f"page-{index}", "护肤步骤")
        for index in range(1, 7)
    )

    normalized = _normalize_narrative_roles(pages)
    roles = [page.narrative_role for page in normalized]

    # First two of a run keep the provider's own label verbatim.
    assert roles[0] == "护肤步骤"
    assert roles[1] == "护肤步骤"
    # No three consecutive pages share one role afterwards.
    for index in range(2, len(roles)):
        assert not (roles[index] == roles[index - 1] == roles[index - 2]), (
            f"run at page {index}: {roles}"
        )
    # And distinct rewrites never collide within the set.
    assert len(set(roles)) >= 3


def test_narrative_role_normalizer_leaves_valid_sets_untouched() -> None:
    from src.nodes.v4.authoring import _normalize_narrative_roles
    from src.schemas.v4.direction import PageBriefDraftV4

    def _page(page_id: str, role: str) -> PageBriefDraftV4:
        return PageBriefDraftV4(
            page_id=page_id,
            sequence=int(page_id.split("-")[1]),
            narrative_role=role,
            beat_ref=f"beat-{page_id}",
            fragment_refs=(f"fragment-{page_id}",),
            visual_priority=(f"fragment-{page_id}",),
            density_budget="medium",
            preferred_compositions=("editorial_hero",),
        )

    pages = (
        _page("page-1", "场景共鸣"),
        _page("page-2", "步骤展开"),
        _page("page-3", "判断标准"),
        _page("page-4", "步骤展开"),
    )

    assert _normalize_narrative_roles(pages) == pages


def test_oversized_page_splits_deterministically() -> None:
    """Runs 2026-09-20 (4 candidates): PAGE_CONTENT_OVERSIZED whack-a-mole —
    the provider moves overflow between pages instead of adding pages.
    Splitting an overloaded page's trailing overflow into a fresh page is
    deterministic over the provider's own pagination (same pattern as run
    41's composition alternation) and must not consume revision budget."""
    from src.nodes.v4.authoring import _split_oversized_pages
    from src.schemas.v4.direction import (
        CarouselNarrativeDraftV4,
        NarrativeBeatV4,
        PageBriefDraftV4,
        PageBriefSetDraftV4,
        VisualAuthoringDraftV4,
    )
    from src.schemas.v4.semantic import SemanticContentModelV4
    from src.schemas.v4.content import canonical_sha256_v4 as _sha

    from src.schemas.v4.semantic import SemanticFragmentV4

    # 12 short fragments, no groups: medium budget is 9 fragments / 320 chars.
    fragments = tuple(
        SemanticFragmentV4(
            fragment_id=f"frag-{index:02d}",
            source_atom_id=f"atom-{index:02d}",
            start=0,
            end=10,
            exact_text="短文字" * 2,
            semantic_role="paragraph",
            sequence_index=index,
        )
        for index in range(12)
    )
    payload = {
        "content_atom_set_sha256": "1" * 64,
        "fragments": fragments,
        "groups": (),
    }
    semantic = SemanticContentModelV4(**payload, canonical_sha256=_sha(payload))

    page = PageBriefDraftV4(
        page_id="page-1",
        sequence=1,
        narrative_role="步骤",
        beat_ref="beat-1",
        fragment_refs=tuple(f"frag-{index:02d}" for index in range(12)),
        visual_priority=("frag-00",),
        density_budget="medium",
        preferred_compositions=("editorial_hero", "checklist"),
    )
    beats = [NarrativeBeatV4(
        beat_id="beat-1", sequence=1, task_kind="context",
        fragment_refs=page.fragment_refs, task="task",
    )]
    other_pages = [page]
    for index in range(4):
        other_pages.append(PageBriefDraftV4(
            page_id=f"page-{index + 2}",
            sequence=index + 2,
            narrative_role=f"role-{index + 2}",
            beat_ref=f"beat-{index + 2}",
            fragment_refs=(f"frag-{index + 8:02d}",),
            visual_priority=(f"frag-{index + 8:02d}",),
            density_budget="medium",
            preferred_compositions=("checklist",),
        ))
        beats.append(NarrativeBeatV4(
            beat_id=f"beat-{index + 2}", sequence=index + 2, task_kind="context",
            fragment_refs=(f"frag-{index + 8:02d}",), task="task",
        ))
    narrative = CarouselNarrativeDraftV4(
        template_family="pink_red",
        page_count=5,
        beats=tuple(beats),
        density_curve=("medium",) * 5,
        variation_strategy="v",
        continuity_strategy="c",
        art_direction="a",
    )
    draft = VisualAuthoringDraftV4(
        narrative=narrative,
        page_brief_set=PageBriefSetDraftV4(pages=tuple(other_pages)),
    )

    split = _split_oversized_pages(draft, semantic)

    assert split.narrative.page_count == 6
    pages = split.page_brief_set.pages
    assert len(pages) == 6
    first, second = pages[0], pages[1]
    assert len(first.fragment_refs) == 9
    assert len(second.fragment_refs) == 3
    assert second.page_id == "page-1-x"
    assert second.beat_ref == "beat-1-x"
    assert second.visual_priority == second.fragment_refs[:1]
    # Beats mirror the split exactly.
    beats = {beat.beat_id: beat for beat in split.narrative.beats}
    assert tuple(beats["beat-1"].fragment_refs) == first.fragment_refs
    assert tuple(beats["beat-1-x"].fragment_refs) == second.fragment_refs
    # Curve extended, sequences one-based continuous.
    assert len(split.narrative.density_curve) == 6
    assert [p.sequence for p in pages] == list(range(1, 7))


def test_split_skips_group_locked_and_single_fragment_overloads() -> None:
    from src.nodes.v4.authoring import _split_oversized_pages
    from src.schemas.v4.direction import (
        CarouselNarrativeDraftV4,
        NarrativeBeatV4,
        PageBriefDraftV4,
        PageBriefSetDraftV4,
        VisualAuthoringDraftV4,
    )
    from src.schemas.v4.semantic import SemanticContentModelV4
    from src.schemas.v4.content import canonical_sha256_v4 as _sha

    from src.schemas.v4.semantic import SemanticFragmentV4, SemanticGroupV4

    fragments = tuple(
        SemanticFragmentV4(
            fragment_id=f"frag-{index:02d}",
            source_atom_id=f"atom-{index:02d}",
            start=0,
            end=10,
            exact_text="很长" * 60,
            semantic_role="paragraph",
            sequence_index=index,
        )
        for index in range(2)
    )
    group = SemanticGroupV4(
        group_id="g1", group_kind="table", fragment_ids=("frag-00", "frag-01"), ordering=0
    )
    payload = {
        "content_atom_set_sha256": "1" * 64,
        "fragments": fragments,
        "groups": (),
    }
    semantic = SemanticContentModelV4(**payload, canonical_sha256=_sha(payload))
    grouped_payload = {
        "content_atom_set_sha256": "1" * 64,
        "fragments": fragments,
        "groups": (group,),
    }
    grouped = SemanticContentModelV4(
        **grouped_payload, canonical_sha256=_sha(grouped_payload)
    )

    page = PageBriefDraftV4(
        page_id="page-1",
        sequence=1,
        narrative_role="r",
        beat_ref="beat-1",
        fragment_refs=("frag-00", "frag-01"),
        visual_priority=("frag-00",),
        density_budget="low",
        preferred_compositions=("editorial_hero",),
    )
    narrative = CarouselNarrativeDraftV4(
        template_family="pink_red",
        page_count=5,
        beats=(NarrativeBeatV4(beat_id="beat-1", sequence=1, task_kind="context", fragment_refs=page.fragment_refs, task="t"),),
        density_curve=("low",) * 5,
        variation_strategy="v",
        continuity_strategy="c",
        art_direction="a",
    )
    draft = VisualAuthoringDraftV4(
        narrative=narrative,
        page_brief_set=PageBriefSetDraftV4(pages=(page,)),
    )

    # Group-locked: unchanged even though the pair overloads a low page.
    assert _split_oversized_pages(draft, grouped) is draft
    # Un-grouped but every single fragment already exceeds the budget:
    # a single-fragment page cannot be split further, so it stays too.
    single = draft.page_brief_set.pages[0].model_copy(
        update={"fragment_refs": ("frag-00",), "visual_priority": ("frag-00",)}
    )
    single_draft = VisualAuthoringDraftV4(
        narrative=narrative,
        page_brief_set=PageBriefSetDraftV4(pages=(single,)),
    )
    assert _split_oversized_pages(single_draft, semantic) is single_draft


def test_density_snaps_into_family_envelope() -> None:
    """Run 2026-09-20T0111: FAMILY_DENSITY_OUT_OF_ENVELOPE exhausted a
    candidate after the model re-chose an out-of-envelope curve. Snapping an
    invalid density to the NEAREST envelope-legal level (curve and pages
    kept in sync) is deterministic over the provider's own choice."""
    from src.nodes.v4.authoring import _snap_density_to_family_envelope
    from src.schemas.v4.direction import (
        CarouselNarrativeDraftV4,
        NarrativeBeatV4,
        PageBriefDraftV4,
        PageBriefSetDraftV4,
        VisualAuthoringDraftV4,
    )

    def _draft(family, densities):
        pages = tuple(
            PageBriefDraftV4(
                page_id=f"page-{index + 1}",
                sequence=index + 1,
                narrative_role=f"role-{index + 1}",
                beat_ref=f"beat-{index + 1}",
                fragment_refs=(f"fragment-{index}",),
                visual_priority=(f"fragment-{index}",),
                density_budget=density,
                preferred_compositions=("editorial_hero",),
            )
            for index, density in enumerate(densities)
        )
        narrative = CarouselNarrativeDraftV4(
            template_family=family,
            page_count=len(pages),
            beats=tuple(
                NarrativeBeatV4(
                    beat_id=f"beat-{index + 1}",
                    sequence=index + 1,
                    task_kind="context",
                    fragment_refs=(f"fragment-{index}",),
                    task="t",
                )
                for index in range(len(pages))
            ),
            density_curve=tuple(densities),
            variation_strategy="v",
            continuity_strategy="c",
            art_direction="a",
        )
        return VisualAuthoringDraftV4(
            narrative=narrative,
            page_brief_set=PageBriefSetDraftV4(pages=pages),
        )

    # green_catalog (0.45-0.85) excludes low: snap low -> medium.
    snapped = _snap_density_to_family_envelope(_draft("green_catalog", ("low", "medium", "high", "medium", "medium")))
    assert [page.density_budget for page in snapped.page_brief_set.pages] == [
        "medium", "medium", "high", "medium", "medium",
    ]
    assert snapped.narrative.density_curve == ("medium", "medium", "high", "medium", "medium")

    # white_quote (0.1-0.42) allows only low: high/medium snap -> low.
    strict = _snap_density_to_family_envelope(_draft("white_quote", ("high", "medium", "low", "low", "low")))
    assert [page.density_budget for page in strict.page_brief_set.pages] == [
        "low", "low", "low", "low", "low",
    ]

    # Already-legal densities are untouched.
    valid = _draft("pink_red", ("medium", "high", "medium", "high", "medium"))
    assert _snap_density_to_family_envelope(valid) is valid


def test_beat_task_kinds_cover_fragment_roles() -> None:
    """Run 2026-09-20T0111: BEAT_TASK_KIND_MISMATCH (all pages) exhausted a
    candidate. Given a beat's fragment roles, a covering task_kind is
    computable from the supplied compatibility table; re-typing an
    incompatible beat to the minimal covering kind is deterministic over the
    provider's own grouping."""
    from src.nodes.v4.authoring import _normalize_beat_task_kinds
    from src.schemas.v4.direction import (
        CarouselNarrativeDraftV4,
        NarrativeBeatV4,
        PageBriefDraftV4,
        PageBriefSetDraftV4,
        VisualAuthoringDraftV4,
    )
    from src.schemas.v4.semantic import SemanticContentModelV4, SemanticFragmentV4
    from src.schemas.v4.content import canonical_sha256_v4 as _sha

    fragments = tuple(
        SemanticFragmentV4(
            fragment_id=fid,
            source_atom_id="atom-1",
            start=0,
            end=5,
            exact_text="文本",
            semantic_role=role,
            sequence_index=index,
        )
        for index, (fid, role) in enumerate(
            (("fragment-0", "warning"), ("fragment-1", "paragraph"), ("fragment-2", "step"))
        )
    )
    payload = {"content_atom_set_sha256": "1" * 64, "fragments": fragments, "groups": ()}
    semantic = SemanticContentModelV4(**payload, canonical_sha256=_sha(payload))

    pages = tuple(
        PageBriefDraftV4(
            page_id=f"page-{index + 1}",
            sequence=index + 1,
            narrative_role=f"role-{index + 1}",
            beat_ref=f"beat-{index + 1}",
            fragment_refs=(f"fragment-{index}",),
            visual_priority=(f"fragment-{index}",),
            density_budget="medium",
            preferred_compositions=("editorial_hero",),
        )
        for index in range(3)
    )
    narrative = CarouselNarrativeDraftV4(
        template_family="pink_red",
        page_count=3 + 2,
        beats=(
            # warning under "step" is invalid -> should become diagnosis.
            NarrativeBeatV4(beat_id="beat-1", sequence=1, task_kind="step", fragment_refs=("fragment-0",), task="t"),
            # paragraph under "context" is valid -> unchanged.
            NarrativeBeatV4(beat_id="beat-2", sequence=2, task_kind="context", fragment_refs=("fragment-1",), task="t"),
            # step under "context" is invalid -> should become step.
            NarrativeBeatV4(beat_id="beat-3", sequence=3, task_kind="context", fragment_refs=("fragment-2",), task="t"),
        ),
        density_curve=("medium",) * 5,
        variation_strategy="v",
        continuity_strategy="c",
        art_direction="a",
    )
    draft = VisualAuthoringDraftV4(
        narrative=narrative,
        page_brief_set=PageBriefSetDraftV4(pages=pages),
    )

    normalized = _normalize_beat_task_kinds(draft, semantic)
    kinds = {beat.beat_id: beat.task_kind for beat in normalized.narrative.beats}
    assert kinds["beat-1"] == "diagnosis"
    assert kinds["beat-2"] == "context"
    assert kinds["beat-3"] == "step"


def test_oversized_page_splits_recursively_until_fitting() -> None:
    """A page needing MULTIPLE cuts (three long paragraphs on a low-density
    page, none group-locked) must keep splitting until every resulting page
    fits its budget — one cut leaves the overflow page still overloaded and
    Q1 flags it again (run 2026-09-21T0237: six pages kept tripping)."""
    from src.nodes.v4.authoring import _split_oversized_pages
    from src.schemas.v4.direction import (
        CarouselNarrativeDraftV4,
        NarrativeBeatV4,
        PageBriefDraftV4,
        PageBriefSetDraftV4,
        VisualAuthoringDraftV4,
    )
    from src.schemas.v4.semantic import SemanticContentModelV4, SemanticFragmentV4
    from src.schemas.v4.content import canonical_sha256_v4 as _sha

    # Three 150-char paragraphs: low budget is 6 fragments / 200 chars, so a
    # page holding all three (450 chars) needs two cuts -> three pages.
    fragments = tuple(
        SemanticFragmentV4(
            fragment_id=f"frag-{index}",
            source_atom_id="atom-1",
            start=0,
            end=150,
            exact_text="字" * 150,
            semantic_role="paragraph",
            sequence_index=index,
        )
        for index in range(3)
    )
    payload = {"content_atom_set_sha256": "1" * 64, "fragments": fragments, "groups": ()}
    semantic = SemanticContentModelV4(**payload, canonical_sha256=_sha(payload))

    page = PageBriefDraftV4(
        page_id="page-1",
        sequence=1,
        narrative_role="说明",
        beat_ref="beat-1",
        fragment_refs=("frag-0", "frag-1", "frag-2"),
        visual_priority=("frag-0",),
        density_budget="low",
        preferred_compositions=("editorial_hero",),
    )
    filler = tuple(
        PageBriefDraftV4(
            page_id=f"page-{index + 2}",
            sequence=index + 2,
            narrative_role=f"role-{index + 2}",
            beat_ref=f"beat-{index + 2}",
            fragment_refs=(f"frag-extra-{index}",),
            visual_priority=(f"frag-extra-{index}",),
            density_budget="low",
            preferred_compositions=("checklist",),
        )
        for index in range(4)
    )
    narrative = CarouselNarrativeDraftV4(
        template_family="soft_pink",
        page_count=5,
        beats=(
            NarrativeBeatV4(beat_id="beat-1", sequence=1, task_kind="context", fragment_refs=page.fragment_refs, task="t"),
            *(
                NarrativeBeatV4(
                    beat_id=f"beat-{index + 2}",
                    sequence=index + 2,
                    task_kind="context",
                    fragment_refs=(f"frag-extra-{index}",),
                    task="t",
                )
                for index in range(4)
            ),
        ),
        density_curve=("low",) * 5,
        variation_strategy="v",
        continuity_strategy="c",
        art_direction="a",
    )
    draft = VisualAuthoringDraftV4(
        narrative=narrative,
        page_brief_set=PageBriefSetDraftV4(pages=(page, *filler)),
    )

    split = _split_oversized_pages(draft, semantic)

    pages = split.page_brief_set.pages
    assert len(pages) == 7
    firsts = [p for p in pages if p.page_id.startswith("page-1")]
    assert [p.page_id for p in firsts] == ["page-1", "page-1-x", "page-1-x2"]
    # Every resulting page fits the low budget.
    for result in firsts:
        owned = sum(
            len(fragments[0].exact_text)
            for ref in result.fragment_refs
        )
        assert len(result.fragment_refs) <= 6
        assert owned <= 200
    assert split.narrative.page_count == 7
    assert len(split.narrative.density_curve) == 7
    assert [p.sequence for p in pages] == list(range(1, 8))


def test_fragment_ownership_deduplicated_deterministically() -> None:
    """Run 2026-09-21T1134: repairing volume introduced
    FRAGMENT_OWNERSHIP_DUPLICATED, which then recurred and exhausted the
    candidate. Ownership is a set-partition over the model's own grouping:
    first-claim-wins dedup, missing fragments to the last page, empty pages
    dropped (never below the 5-page floor), and beats re-mirrored — all
    deterministic, none a new semantic decision."""
    from src.nodes.v4.authoring import _normalize_fragment_ownership
    from src.schemas.v4.direction import (
        CarouselNarrativeDraftV4,
        NarrativeBeatV4,
        PageBriefDraftV4,
        PageBriefSetDraftV4,
        VisualAuthoringDraftV4,
    )
    from src.schemas.v4.semantic import SemanticContentModelV4, SemanticFragmentV4
    from src.schemas.v4.content import canonical_sha256_v4 as _sha

    fragments = tuple(
        SemanticFragmentV4(
            fragment_id=f"frag-{index}",
            source_atom_id="atom-1",
            start=0,
            end=5,
            exact_text="文本",
            semantic_role=role,
            sequence_index=index,
        )
        for index, role in enumerate(
            ("paragraph", "paragraph", "note", "paragraph", "paragraph",
             "paragraph", "paragraph", "paragraph", "paragraph")
        )
    )
    payload = {"content_atom_set_sha256": "1" * 64, "fragments": fragments, "groups": ()}
    semantic = SemanticContentModelV4(**payload, canonical_sha256=_sha(payload))

    def _page(page_id, sequence, refs, priority):
        return PageBriefDraftV4(
            page_id=page_id,
            sequence=sequence,
            narrative_role=f"role-{sequence}",
            beat_ref=f"beat-{sequence}",
            fragment_refs=refs,
            visual_priority=priority,
            density_budget="medium",
            preferred_compositions=("editorial_hero",),
        )

    pages = (
        _page("page-1", 1, ("frag-0", "frag-1"), ("frag-0",)),          # claims frag-0/1
        _page("page-2", 2, ("frag-1", "frag-2", "frag-8"), ("frag-2",)),  # dup frag-1, note-only priority
        _page("page-3", 3, (), ()),                                     # empty
        _page("page-4", 4, ("frag-3",), ("frag-3",)),
        _page("page-5", 5, ("frag-4",), ("frag-4",)),
        _page("page-6", 6, ("frag-5",), ("frag-5",)),
        # frag-6..7 unowned anywhere -> appended to the last page
    )
    beat_refs = [tuple(pages[i].fragment_refs) for i in range(6)]
    beat_refs[2] = ("frag-0",)  # stale mirror for the empty page (untrusted input)
    beats = tuple(
        NarrativeBeatV4(
            beat_id=f"beat-{index + 1}",
            sequence=index + 1,
            task_kind="context",
            fragment_refs=beat_refs[index],
            task="t",
        )
        for index in range(6)
    )
    narrative = CarouselNarrativeDraftV4(
        template_family="pink_red",
        page_count=6,
        beats=beats,
        density_curve=("medium",) * 6,
        variation_strategy="v",
        continuity_strategy="c",
        art_direction="a",
    )
    draft = VisualAuthoringDraftV4(
        narrative=narrative,
        page_brief_set=PageBriefSetDraftV4(pages=pages),
    )

    normalized = _normalize_fragment_ownership(draft, semantic)
    result_pages = normalized.page_brief_set.pages

    # Empty page dropped, 5 pages remain, sequences renumbered.
    assert [p.sequence for p in result_pages] == [1, 2, 3, 4, 5]
    owned = [ref for page in result_pages for ref in page.fragment_refs]
    # Every fragment exactly once (dedup + missing appended).
    assert sorted(owned) == sorted(f"frag-{i}" for i in range(9))
    assert len(owned) == len(set(owned)) == 9
    # The duplicate was removed from the LATER page.
    assert "frag-1" in result_pages[0].fragment_refs
    assert "frag-1" not in result_pages[1].fragment_refs
    # Note-only priority swapped to a non-note fragment of the same page.
    note_page = result_pages[1]
    assert note_page.visual_priority and note_page.visual_priority != ("frag-2",)
    # Beats mirror pages exactly.
    result_beats = {beat.beat_id: beat for beat in normalized.narrative.beats}
    for page in result_pages:
        assert tuple(result_beats[page.beat_ref].fragment_refs) == page.fragment_refs
    assert normalized.narrative.page_count == 5


def _boundary_draft(page_count: int, overloaded: bool = True):
    from src.schemas.v4.direction import (CarouselNarrativeDraftV4, NarrativeBeatV4,
        PageBriefDraftV4, PageBriefSetDraftV4, VisualAuthoringDraftV4)
    from src.schemas.v4.semantic import SemanticContentModelV4, SemanticFragmentV4, SemanticGroupV4
    from src.schemas.v4.content import canonical_sha256_v4

    first_count = 10 if overloaded else 1
    count = first_count + page_count - 1
    fragments = tuple(SemanticFragmentV4(fragment_id=f'f{i}', source_atom_id=f'a{i}',
        start=0, end=4, exact_text='文字', semantic_role='paragraph', sequence_index=i)
        for i in range(count))
    groups = (SemanticGroupV4(group_id='g', group_kind='ordered', fragment_ids=('f8', 'f9'), ordering=0),) if overloaded else ()
    payload = {'content_atom_set_sha256': '1' * 64, 'fragments': fragments, 'groups': groups}
    semantic = SemanticContentModelV4(**payload, canonical_sha256=canonical_sha256_v4(payload))
    refs = [tuple(f'f{i}' for i in range(first_count))] + [(f'f{i}',) for i in range(first_count, count)]
    pages = tuple(PageBriefDraftV4(page_id=f'p{i}', sequence=i, narrative_role=f'role{i}',
        beat_ref=f'b{i}', fragment_refs=ref, visual_priority=ref[:1], density_budget='medium',
        preferred_compositions=('checklist',)) for i, ref in enumerate(refs, 1))
    beats = tuple(NarrativeBeatV4(beat_id=f'b{i}', sequence=i, task_kind='context',
        fragment_refs=ref, task='task') for i, ref in enumerate(refs, 1))
    narrative = CarouselNarrativeDraftV4(template_family='pink_red', page_count=page_count,
        beats=beats, density_curve=('medium',) * page_count, variation_strategy='v',
        continuity_strategy='c', art_direction='a')
    return VisualAuthoringDraftV4(narrative=narrative, page_brief_set=PageBriefSetDraftV4(pages=pages)), semantic


def test_split_reserves_remaining_pages_and_preserves_groups_and_copy():
    from src.nodes.v4.authoring import _split_oversized_pages
    draft, semantic = _boundary_draft(17)
    result = _split_oversized_pages(draft, semantic)
    assert result.narrative.page_count == 18
    pages = result.page_brief_set.pages
    assert tuple(ref for page in pages for ref in page.fragment_refs) == tuple(
        ref for page in draft.page_brief_set.pages for ref in page.fragment_refs)
    assert any('f8' in page.fragment_refs and 'f9' in page.fragment_refs for page in pages)


def test_full_page_budget_retains_overload_for_typed_q1_feedback():
    from src.nodes.v4.authoring import _split_oversized_pages
    from src.schemas.v4.direction import PageBriefCandidateV4, PageBriefSetCandidateV4
    from src.visual_design.v4.authoring_qa import evaluate_authoring
    draft, semantic = _boundary_draft(18)
    result = _split_oversized_pages(draft, semantic)
    assert result == draft
    candidate = PageBriefSetCandidateV4(page_count=18, template_family='pink_red',
        pages=tuple(PageBriefCandidateV4.model_validate(page.model_dump()) for page in result.page_brief_set.pages))
    qa = evaluate_authoring(candidate, semantic)
    assert not qa.passed
    assert any(issue.code == 'PAGE_CONTENT_OVERSIZED' and issue.page_id == 'p1' for issue in qa.issues)
    fitting, semantic = _boundary_draft(18, overloaded=False)
    assert _split_oversized_pages(fitting, semantic) == fitting



def test_split_keeps_noncontiguous_and_overlapping_groups_together():
    from src.nodes.v4.authoring import _split_oversized_pages
    from src.schemas.v4.content import canonical_sha256_v4
    from src.schemas.v4.direction import PageBriefCandidateV4, PageBriefSetCandidateV4
    from src.schemas.v4.semantic import SemanticContentModelV4, SemanticGroupV4
    from src.visual_design.v4.authoring_qa import evaluate_authoring

    for group_refs in ((('f0', 'f9'),), (('f1', 'f8'), ('f7', 'f9'))):
        draft, original = _boundary_draft(17)
        groups = tuple(SemanticGroupV4(group_id=f'g{i}', group_kind='ordered',
            fragment_ids=refs, ordering=i) for i, refs in enumerate(group_refs))
        payload = {'content_atom_set_sha256': original.content_atom_set_sha256,
            'fragments': original.fragments, 'groups': groups}
        semantic = SemanticContentModelV4(**payload, canonical_sha256=canonical_sha256_v4(payload))
        result = _split_oversized_pages(draft, semantic)
        pages = result.page_brief_set.pages
        assert tuple(ref for page in pages for ref in page.fragment_refs) == tuple(
            ref for page in draft.page_brief_set.pages for ref in page.fragment_refs)
        for refs in group_refs:
            assert any(set(refs).issubset(page.fragment_refs) for page in pages)
        candidate = PageBriefSetCandidateV4(page_count=len(pages), template_family='pink_red',
            pages=tuple(PageBriefCandidateV4.model_validate(page.model_dump()) for page in pages))
        qa = evaluate_authoring(candidate, semantic)
        oversized = [issue for issue in qa.issues if issue.code == 'PAGE_CONTENT_OVERSIZED']
        if group_refs == (('f0', 'f9'),):
            assert result == draft
            assert oversized and oversized[0].page_id == 'p1'
        else:
            assert len(pages) == 18
            assert not oversized


def _draft_with_split_dependencies(*, priority=("f9",), supports=("f8", "f9")):
    from src.schemas.v4.direction import AssetDirectiveDraftV4
    draft, semantic = _boundary_draft(17)
    page = draft.page_brief_set.pages[0]
    directive = AssetDirectiveDraftV4(directive_id="asset-1", page_id=page.page_id,
        role="object", purpose="supporting", supports_fragment_refs=supports,
        preferred_source="none")
    page = page.model_copy(update={"visual_priority": priority, "asset_directives": (directive,)})
    pages = (page, *draft.page_brief_set.pages[1:])
    return draft.model_copy(update={"page_brief_set": draft.page_brief_set.model_copy(update={"pages": pages})}), semantic


def test_split_partitions_priority_and_moves_wholly_overflow_directive():
    from src.nodes.v4.authoring import _split_oversized_pages
    draft, semantic = _draft_with_split_dependencies()
    result = _split_oversized_pages(draft, semantic)
    head, tail = result.page_brief_set.pages[:2]
    assert head.visual_priority and set(head.visual_priority) <= set(head.fragment_refs)
    assert tail.visual_priority == ("f9",)
    assert not head.asset_directives
    assert len(tail.asset_directives) == 1
    moved = tail.asset_directives[0]
    assert moved.page_id == tail.page_id
    assert moved.supports_fragment_refs == ("f8", "f9")
    assert moved.model_copy(update={"page_id": "p1"}) == draft.page_brief_set.pages[0].asset_directives[0]
    from src.nodes.v4.authoring import _derive_page_candidate
    from src.schemas.v4.direction import PageBriefSetCandidateV4
    from src.visual_design.v4.authoring_qa import evaluate_authoring
    candidate = PageBriefSetCandidateV4(page_count=len(result.page_brief_set.pages),
        template_family="pink_red", pages=tuple(_derive_page_candidate(page) for page in result.page_brief_set.pages))
    issues = evaluate_authoring(candidate, semantic).issues
    assert not {"VISUAL_PRIORITY_UNKNOWN", "ASSET_DIRECTIVE_FRAGMENT_CROSS_PAGE"} & {issue.code for issue in issues}


def test_split_refuses_cut_spanning_directive_supports():
    from src.nodes.v4.authoring import _split_oversized_pages
    draft, semantic = _draft_with_split_dependencies(priority=("f0",), supports=("f0", "f9"))
    assert _split_oversized_pages(draft, semantic) == draft


def test_split_chooses_earlier_cut_to_preserve_directive_and_group():
    from src.nodes.v4.authoring import _split_oversized_pages
    draft, semantic = _draft_with_split_dependencies(priority=("f7",), supports=("f7", "f8"))
    result = _split_oversized_pages(draft, semantic)
    head, tail = result.page_brief_set.pages[:2]
    assert head.fragment_refs == tuple(f"f{i}" for i in range(7))
    assert tail.fragment_refs == ("f7", "f8", "f9")
    assert tail.asset_directives[0].supports_fragment_refs == ("f7", "f8")
    assert tail.visual_priority == ("f7",)
