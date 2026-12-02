"""RED tests for deterministic, bounded v4 revision routing."""

from __future__ import annotations

import pytest

from src.schemas.v4.revision import (
    FailureFingerprintV4,
    NormalizedFailureV4,
    RevisionEventV4,
    VisualExecutionInterrupted,
)
from src.visual_design.v4.revisions import append_revision_event, deserialize_revision_state, route_revision, serialize_revision_state


def _approved_layout_context(alternative="comparison_grid"):
    from src.nodes.v4.composition import build_layout_program
    from src.nodes.v4.layout import aggregate_layout_plan
    from src.schemas.assets import AssetManifest
    from src.schemas.v4.content import canonical_sha256_v4
    from src.schemas.v4.direction import PageBriefSetV4, PageBriefV4, VisualDirectionPlanV4
    from src.visual_design.v4.compiler import LayoutCompilerInputsV4, compile_layout
    from src.visual_design.v4.tokens import get_family_tokens
    from tests.nodes.v4.test_layout import _direction_upstream

    atom_set, semantic, page_set, narrative, direction, _compiled = _direction_upstream()
    first_payload = page_set.pages[0].model_dump(mode="python")
    first_payload["preferred_compositions"] = ("editorial_hero", alternative)
    first_payload.pop("canonical_sha256", None)
    first_page = PageBriefV4(**first_payload, canonical_sha256=canonical_sha256_v4(first_payload))
    page_payload = page_set.model_dump(mode="python")
    page_payload["pages"] = (first_page, *page_set.pages[1:])
    page_payload.pop("canonical_sha256", None)
    updated_pages = PageBriefSetV4(**page_payload, canonical_sha256=canonical_sha256_v4(page_payload))
    direction_payload = direction.model_dump(mode="python")
    direction_payload.update({"page_brief_set": updated_pages, "page_brief_set_sha256": updated_pages.canonical_sha256})
    direction_payload.pop("canonical_sha256", None)
    updated_direction = VisualDirectionPlanV4(**direction_payload, canonical_sha256=canonical_sha256_v4(direction_payload))
    compiled = tuple(
        compile_layout(
            build_layout_program(page, "editorial_hero", family="pink_red", narrative=narrative),
            LayoutCompilerInputsV4(
                page_brief=page, semantic_content_model=semantic, content_atom_set=atom_set,
                asset_manifest=AssetManifest(items=()), candidate_id="candidate-a", revision=1,
                run_id="run-a", visual_direction_plan=updated_direction,
            ),
        )
        for page in updated_pages.pages
    )
    plan = aggregate_layout_plan(
        compiled, content_atom_set=atom_set, semantic_content_model=semantic,
        page_brief_set=updated_pages, asset_manifest=AssetManifest(items=()),
        family_tokens=get_family_tokens("pink_red"), revision=1, candidate_id="candidate-a",
        run_id="run-a", visual_direction_plan=updated_direction,
    )
    return updated_pages, plan


def _failure(*, page_id: str = "page-9", code: str = "RENDER_OVERFLOW") -> NormalizedFailureV4:
    nodes = {
        "VISIBLE_TEXT_MUTATED": "V4_SEMANTIC_QA",
        "PAGE_BRIEF_DUTY_EMPTY": "V4_AUTHORING_QA",
        "ASSET_DIRECTIVE_MISMATCH": "V4_AUTHORING_QA",
        "COMPOSITION_REPEATED": "V4_AUTHORING_QA",
        "FAMILY_MISMATCH": "V4_AUTHORING_QA",
        "PAGE_CONTENT_OVERSIZED": "V4_AUTHORING_QA",
        "AESTHETIC_REVIEW_FAILED": "V4_VISUAL_CRITIC",
    }
    fingerprint = FailureFingerprintV4.create(
        node=nodes.get(code, "V4_RENDER_QA"),
        page_id=page_id,
        failure_code=code,
        affected_fragment_ids=("fragment-1",),
        geometry_region="body",
    )
    return NormalizedFailureV4.from_fingerprint(fingerprint)


def _event(failure: NormalizedFailureV4, operation: str, revision_id: str, prior_revision_id: str | None = None) -> RevisionEventV4:
    return RevisionEventV4.create(
        candidate_id="candidate-a",
        revision_id=revision_id,
        prior_revision_id=prior_revision_id,
        fingerprint=failure.fingerprint,
        target_layer="LAYOUT",
        affected_pages=(failure.page_id,),
        operation=operation,
    )


def test_second_same_fingerprint_without_approved_grammar_exhausts() -> None:
    """Would fail if layout could choose an arbitrary grammar without Page Brief approval."""
    failure = _failure()

    with pytest.raises(VisualExecutionInterrupted):
        route_revision(
            failure,
            history=(_event(failure, "REFLOW", "revision-1"),),
            candidate_id="candidate-a",
            prior_revision_id="revision-1",
        )


def test_second_layout_uses_only_hash_bound_page_brief_alternative() -> None:
    """Would fail if second layout repair could choose a grammar outside Page Brief approval."""
    failure = _failure(page_id="page-1")
    page_set, plan = _approved_layout_context()

    request = route_revision(
        failure, history=(_event(failure, "REFLOW", "revision-1"),),
        candidate_id="candidate-a", prior_revision_id="revision-1",
        page_brief_set=page_set, carousel_design_plan=plan,
    )

    assert request.permitted_operations == ("CHANGE_GRAMMAR",)
    assert request.approved_grammar_alternatives[0].grammar_id == "comparison_grid"
    assert request.page_brief_set_sha256 == page_set.canonical_sha256
    assert request.carousel_design_plan_sha256 == plan.canonical_sha256


def test_third_same_fingerprint_exhausts_candidate() -> None:
    """Would fail if a third identical failure silently repaginates."""
    failure = _failure(page_id="page-1")
    page_set, plan = _approved_layout_context()
    first = _event(failure, "REFLOW", "revision-1")
    second_request = route_revision(
        failure, history=(first,), candidate_id="candidate-a", prior_revision_id="revision-1",
        page_brief_set=page_set, carousel_design_plan=plan,
    )
    second = append_revision_event(
        second_request, failure, candidate_id="candidate-a", revision_id="revision-2",
        page_brief_set=page_set, carousel_design_plan=plan,
    )
    history = (
        first,
        second,
    )

    with pytest.raises(VisualExecutionInterrupted) as exc:
        route_revision(
            failure,
            history=history,
            candidate_id="candidate-a",
            prior_revision_id="revision-2",
        )

    assert exc.value.execution_state == "INTERRUPTED_EXHAUSTED"
    assert exc.value.repeated_fingerprints == (failure.fingerprint.canonical_sha256,)


def test_unknown_code_and_forged_fingerprint_fail_closed() -> None:
    """Would fail if routing trusted caller-controlled code or digest fields."""
    with pytest.raises(ValueError):
        FailureFingerprintV4.create(
            node="V4_RENDER_QA",
            page_id="page-9",
            failure_code="INVENTED_FAILURE",
            affected_fragment_ids=(),
            geometry_region=None,
        )

    failure = _failure()
    forged = failure.model_copy(
        update={"fingerprint": failure.fingerprint.model_copy(update={"canonical_sha256": "0" * 64})}
    )
    with pytest.raises(ValueError):
        route_revision(forged, history=(), candidate_id="candidate-a", prior_revision_id=None)


def test_history_with_forged_operation_does_not_consume_budget() -> None:
    """Would fail if a caller could spend a repair slot using a mismatched operation."""
    failure = _failure()
    forged_event = _event(failure, "RERENDER", "revision-1")

    with pytest.raises(ValueError):
        route_revision(
            failure,
            history=(forged_event,),
            candidate_id="candidate-a",
            prior_revision_id="revision-1",
        )


@pytest.mark.parametrize(
    ("node", "code", "first_operation"),
    [
        ("V4_SEMANTIC_QA", "VISIBLE_TEXT_MUTATED", "REBUILD_SEMANTIC"),
        ("V4_AUTHORING_QA", "PAGE_BRIEF_DUTY_EMPTY", "REPAGINATE"),
        ("V4_AUTHORING_QA", "ASSET_DIRECTIVE_MISMATCH", "REBIND_ASSET"),
        ("V4_AUTHORING_QA", "COMPOSITION_REPEATED", "REPAGINATE"),
        ("V4_RENDER_QA", "RENDER_FONT", "RERENDER"),
        ("V4_VISUAL_CRITIC", "AESTHETIC_REVIEW_FAILED", "REVIEW_AESTHETIC"),
    ],
)
def test_second_identical_nonlayout_failure_gets_documented_second_round(node: str, code: str, first_operation: str) -> None:
    """Budget contract (2026-09-22 update, user-approved): every layer gets
    TWO repair rounds per fingerprint — the third occurrence interrupts
    (graph_v4 docstring wording). Live evidence: authoring outputs need
    >=3 distinct repair rounds, and the stricter one-round budget killed
    otherwise-healthy candidates (runs 2026-09-22T1409/T1513)."""
    failure = NormalizedFailureV4.from_fingerprint(
        FailureFingerprintV4.create(
            node=node,
            page_id="page-9",
            failure_code=code,
            affected_fragment_ids=(),
            geometry_region=None,
        )
    )
    if code == "COMPOSITION_REPEATED":
        failure = NormalizedFailureV4.from_fingerprint(
            FailureFingerprintV4.create(
                node=node, page_id="page-1", failure_code=code,
                affected_fragment_ids=(), geometry_region=None,
            )
        )
        page_set, plan = _approved_layout_context()
        request = route_revision(
            failure, history=(), candidate_id="candidate-a", prior_revision_id=None,
            page_brief_set=page_set, carousel_design_plan=plan,
        )
        event = append_revision_event(
            request, failure, candidate_id="candidate-a", revision_id="revision-1",
            page_brief_set=page_set, carousel_design_plan=plan,
        )
    else:
        event = RevisionEventV4.create(
            candidate_id="candidate-a",
            revision_id="revision-1",
            prior_revision_id=None,
            fingerprint=failure.fingerprint,
            target_layer={
                "VISIBLE_TEXT_MUTATED": "SEMANTIC",
                "PAGE_BRIEF_DUTY_EMPTY": "AUTHORING",
                "ASSET_DIRECTIVE_MISMATCH": "ASSET",
                "RENDER_FONT": "RENDER",
                "AESTHETIC_REVIEW_FAILED": "AESTHETIC",
            }[code],
            affected_pages=(failure.page_id,),
            operation=first_operation,
        )

    second = route_revision(failure, history=(event,), candidate_id="candidate-a", prior_revision_id="revision-1")
    assert second.permitted_operations == (first_operation,)

    second_event = append_revision_event(
        second, failure, candidate_id="candidate-a", revision_id="revision-2"
    ) if code != "COMPOSITION_REPEATED" else RevisionEventV4.create(
        candidate_id="candidate-a",
        revision_id="revision-2",
        prior_revision_id="revision-1",
        fingerprint=failure.fingerprint,
        target_layer="AUTHORING",
        affected_pages=(failure.page_id,),
        operation=first_operation,
    )
    with pytest.raises(VisualExecutionInterrupted):
        route_revision(
            failure,
            history=(event, second_event),
            candidate_id="candidate-a",
            prior_revision_id="revision-2",
        )


@pytest.mark.parametrize(
    ("failure", "contracts"),
    [
        (_failure(code="VISIBLE_TEXT_MUTATED"), ("semantic_content_model", "semantic_qa_result", "page_brief_set", "visual_direction_plan", "authoring_qa_result", "asset_manifest", "carousel_design_plan", "design_plan_qa_result", "render_manifest", "render_qa_result", "visual_critique", "human_review", "final_policy_attestation")),
        (_failure(code="PAGE_BRIEF_DUTY_EMPTY"), ("page_brief_set", "visual_direction_plan", "authoring_qa_result", "asset_manifest", "carousel_design_plan", "design_plan_qa_result", "render_manifest", "render_qa_result", "visual_critique", "human_review", "final_policy_attestation")),
        (_failure(code="ASSET_DIRECTIVE_MISMATCH"), ("asset_manifest", "carousel_design_plan", "design_plan_qa_result", "render_manifest", "render_qa_result", "visual_critique", "human_review", "final_policy_attestation")),
        (_failure(code="COMPOSITION_REPEATED"), ("page_brief_set", "visual_direction_plan", "authoring_qa_result", "asset_manifest", "carousel_design_plan", "design_plan_qa_result", "render_manifest", "render_qa_result", "visual_critique", "human_review", "final_policy_attestation")),
        (_failure(code="RENDER_OVERFLOW"), ("page_brief_set", "visual_direction_plan", "authoring_qa_result", "asset_manifest", "carousel_design_plan", "design_plan_qa_result", "render_manifest", "render_qa_result", "visual_critique", "human_review", "final_policy_attestation")),
        (_failure(code="RENDER_FONT"), ("asset_manifest", "carousel_design_plan", "design_plan_qa_result", "render_manifest", "render_qa_result", "visual_critique", "human_review", "final_policy_attestation")),
        (_failure(code="AESTHETIC_REVIEW_FAILED"), ("page_brief_set", "visual_direction_plan", "authoring_qa_result", "asset_manifest", "carousel_design_plan", "design_plan_qa_result", "render_manifest", "render_qa_result", "visual_critique", "human_review", "final_policy_attestation")),
    ],
)
def test_layer_aware_invalidation_matrix(failure: NormalizedFailureV4, contracts: tuple[str, ...]) -> None:
    """Would fail if a repair invalidated too little or used one generic downstream set."""
    request = route_revision(failure, history=(), candidate_id="candidate-a", prior_revision_id=None)

    assert request.invalidation.downstream_contracts == contracts
    assert request.invalidation.rebuild_page_ids == (failure.page_id,)
    assert "content_lock" not in request.invalidation.downstream_contracts
    assert "content_atom_set" not in request.invalidation.downstream_contracts


def test_direct_router_rejects_stale_prior_identity() -> None:
    """Would fail if caller-supplied prior revision could fork durable history."""
    failure = _failure()
    with pytest.raises(ValueError):
        route_revision(
            failure,
            history=(_event(failure, "REFLOW", "revision-1"),),
            candidate_id="candidate-a",
            prior_revision_id="revision-stale",
        )


@pytest.mark.parametrize(
    ("node", "code"),
    [
        ("V4_SEMANTIC_QA", "VISIBLE_TEXT_MUTATED"),
        ("V4_AUTHORING_QA", "PAGE_BRIEF_DUTY_EMPTY"),
        ("V4_DESIGN_QA", "SAFE_MARGIN_NONCOMPLIANT"),
        ("V4_RENDER_QA", "RENDER_FONT"),
        ("V4_VISUAL_CRITIC", "AESTHETIC_REVIEW_FAILED"),
    ],
)
def test_failure_fingerprint_accepts_only_compatible_closed_node_code_pairs(node: str, code: str) -> None:
    """Would fail if a valid closed code could be attributed to the wrong QA boundary."""
    fingerprint = FailureFingerprintV4.create(
        node=node, page_id="page-1", failure_code=code,
        affected_fragment_ids=(), geometry_region=None,
    )
    assert fingerprint.node == node


@pytest.mark.parametrize(
    ("node", "code"),
    [
        ("V4_RENDER_QA", "VISIBLE_TEXT_MUTATED"),
        ("V4_SEMANTIC_QA", "PAGE_BRIEF_DUTY_EMPTY"),
        ("V4_DESIGN_QA", "RENDER_FONT"),
        ("V4_VISUAL_CRITIC", "SAFE_MARGIN_NONCOMPLIANT"),
    ],
)
def test_failure_fingerprint_rejects_incompatible_closed_node_code_pairs(node: str, code: str) -> None:
    with pytest.raises(ValueError):
        FailureFingerprintV4.create(
            node=node, page_id="page-1", failure_code=code,
            affected_fragment_ids=(), geometry_region=None,
        )


def test_change_grammar_event_persists_revalidated_witnesses_across_resume() -> None:
    """Would fail if a durable grammar repair event lost its source-bound authorization."""
    failure = _failure(page_id="page-1")
    page_set, plan = _approved_layout_context()
    request = route_revision(
        failure, history=(_event(failure, "REFLOW", "revision-1"),),
        candidate_id="candidate-a", prior_revision_id="revision-1",
        page_brief_set=page_set, carousel_design_plan=plan,
    )

    event = append_revision_event(
        request, failure, candidate_id="candidate-a", revision_id="revision-2",
        page_brief_set=page_set, carousel_design_plan=plan,
    )
    resumed = deserialize_revision_state(serialize_revision_state({"revision_history_v4": (event,)}))

    assert resumed["revision_history_v4"][0].page_brief_set_sha256 == page_set.canonical_sha256
    assert resumed["revision_history_v4"][0].approved_grammar_alternatives == request.approved_grammar_alternatives


def test_append_change_grammar_rejects_forged_or_stale_context() -> None:
    """Would fail if append trusted a self-hashed grammar witness instead of live contracts."""
    failure = _failure(page_id="page-1")
    page_set, plan = _approved_layout_context()
    request = route_revision(
        failure, history=(_event(failure, "REFLOW", "revision-1"),),
        candidate_id="candidate-a", prior_revision_id="revision-1",
        page_brief_set=page_set, carousel_design_plan=plan,
    )
    forged = request.model_copy(update={"approved_grammar_alternatives": ()})

    with pytest.raises(ValueError):
        append_revision_event(
            forged, failure, candidate_id="candidate-a", revision_id="revision-2",
            page_brief_set=page_set, carousel_design_plan=plan,
        )
    with pytest.raises(ValueError):
        append_revision_event(
            request, failure, candidate_id="candidate-a", revision_id="revision-2",
        )


def test_resume_rejects_grammar_event_missing_durable_witness() -> None:
    """Would fail if serialization permitted a grammar event whose audit witness was stripped."""
    failure = _failure(page_id="page-1")
    page_set, plan = _approved_layout_context()
    request = route_revision(
        failure, history=(_event(failure, "REFLOW", "revision-1"),),
        candidate_id="candidate-a", prior_revision_id="revision-1",
        page_brief_set=page_set, carousel_design_plan=plan,
    )
    event = append_revision_event(
        request, failure, candidate_id="candidate-a", revision_id="revision-2",
        page_brief_set=page_set, carousel_design_plan=plan,
    )

    with pytest.raises(ValueError):
        serialize_revision_state({"revision_history_v4": (event.model_copy(update={"approved_grammar_alternatives": ()}),)})


def test_composition_grammar_change_requires_same_approved_context() -> None:
    """Would fail if a grammar repair bypassed Page Brief approval.

    Q1-reported composition codes now repaginate (run 25/37: no design plan
    exists at the authoring boundary), so the CHANGE_GRAMMAR ladder is
    exercised through the LAYOUT layer's second identical failure."""
    page_set, plan = _approved_layout_context()
    failure = _failure(page_id="page-1", code="RENDER_OVERFLOW")

    first = route_revision(
        failure, history=(), candidate_id="candidate-a", prior_revision_id=None,
        page_brief_set=page_set, carousel_design_plan=plan,
    )
    assert first.permitted_operations == ("REFLOW",)
    event = append_revision_event(first, failure, candidate_id="candidate-a", revision_id="revision-1")
    request = route_revision(
        failure, history=(event,), candidate_id="candidate-a", prior_revision_id="revision-1",
        page_brief_set=page_set, carousel_design_plan=plan,
    )
    assert request.permitted_operations == ("CHANGE_GRAMMAR",)
    assert request.approved_grammar_alternatives[0].grammar_id == "comparison_grid"


def test_page_content_oversized_routes_to_authoring_repaginate() -> None:
    """Regression for run xhs_conversation_20260920T070325 (interrupted at
    V4_VISUAL_AUTHORING): commit 97ec5a7 added PAGE_CONTENT_OVERSIZED to the
    AuthoringIssueCodeV4 vocabulary and Q1 emits it precisely so oversize
    pages become an actionable REPAGINATE revision, but the router's
    _AUTHORING_CODES set was never updated, so the code crashed
    layer_for_failure_code with "unknown v4 revision failure code"."""
    from src.visual_design.v4.revisions import layer_for_failure_code

    assert (
        layer_for_failure_code("PAGE_CONTENT_OVERSIZED", node="V4_AUTHORING_QA")
        == "AUTHORING"
    )

    request = route_revision(
        _failure(page_id="page-04", code="PAGE_CONTENT_OVERSIZED"),
        history=(),
        candidate_id="candidate-a",
        prior_revision_id=None,
    )

    assert request.target_layer == "AUTHORING"
    assert request.permitted_operations == ("REPAGINATE",)


def test_every_schema_failure_code_has_a_revision_layer() -> None:
    """Drift-proof invariant: every (node, code) pair legal in the revision
    schema vocabulary must map to a router layer. The schema validates
    fingerprints against _NODE_FAILURE_CODES_V4, so any code missing from the
    router's layer sets would pass fingerprint validation and then crash the
    run mid-revision (see PAGE_CONTENT_OVERSIZED, run 2026-09-20)."""
    from src.schemas.v4.revision import _NODE_FAILURE_CODES_V4
    from src.visual_design.v4.revisions import _LAYER_ORDER, layer_for_failure_code

    for node, codes in sorted(_NODE_FAILURE_CODES_V4.items()):
        for code in sorted(codes):
            assert layer_for_failure_code(code, node=node) in _LAYER_ORDER, (
                f"{code} (legal at {node}) has no revision layer"
            )
