"""RED tests for the strict v4 revision node boundary."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.nodes.v4.revision import revision_node
from src.schemas.v4.content import canonical_sha256_v4
from src.schemas.v4.revision import FailureFingerprintV4, NormalizedFailureV4


def test_revision_node_rejects_duck_typed_failed_result() -> None:
    """Would fail if a caller could bypass exact Q0-Q3 model validation."""
    with pytest.raises(ValueError):
        revision_node(
            {
                "render_qa_result_v4": SimpleNamespace(
                    passed=False,
                    issues=(SimpleNamespace(code="RENDER_OVERFLOW"),),
                ),
                "candidate_id": "candidate-a", "revision_id": "revision-1", "revision": 1,
                "revision_history_v4": (),
            }
        )


def test_revision_node_rejects_caller_forged_operations() -> None:
    """Would fail if node routing accepted an externally supplied request."""
    with pytest.raises(ValueError):
        revision_node(
            {
                "revision_request_v4": {"permitted_operations": ("REPAGINATE",)},
                "candidate_id": "candidate-a", "revision_id": "revision-1", "revision": 1,
                "revision_history_v4": (),
            }
        )


def test_revision_node_aggregates_exact_normalized_same_layer_failures() -> None:
    """Would fail if multi-page hard-QA failures were discarded or routed one at a time."""
    failures = tuple(
        NormalizedFailureV4.from_fingerprint(
            FailureFingerprintV4.create(
                node="V4_RENDER_QA",
                page_id=page_id,
                failure_code="RENDER_OVERFLOW",
                affected_fragment_ids=(),
                geometry_region=None,
            )
        )
        for page_id in ("page-2", "page-1")
    )

    result = revision_node(
        {
            "normalized_failures_v4": failures,
            "candidate_id": "candidate-a", "revision_id": "revision-1", "revision": 1,
            "revision_history_v4": (),
        }
    )

    assert result["revision_request_v4"].target_layer == "LAYOUT"
    assert result["revision_request_v4"].affected_pages == ("page-1", "page-2")
    assert len(result["revision_history_v4"][0].failure_fingerprints) == 2


def test_revision_node_selects_earliest_layer_and_drops_downstream_failures() -> None:
    """Would fail if a mixed hard-QA set spent budget on downstream symptoms."""
    semantic = NormalizedFailureV4.from_fingerprint(
        FailureFingerprintV4.create(
            node="V4_SEMANTIC_QA", page_id="all", failure_code="VISIBLE_TEXT_MUTATED",
            affected_fragment_ids=(), geometry_region=None,
        )
    )
    render = NormalizedFailureV4.from_fingerprint(
        FailureFingerprintV4.create(
            node="V4_RENDER_QA", page_id="page-1", failure_code="RENDER_OVERFLOW",
            affected_fragment_ids=(), geometry_region=None,
        )
    )

    result = revision_node(
        {"normalized_failures_v4": (render, semantic), "candidate_id": "candidate-a", "revision_id": "revision-1", "revision": 1, "revision_history_v4": ()}
    )

    assert result["revision_request_v4"].target_layer == "SEMANTIC"
    assert result["revision_request_v4"].failure_codes == ("VISIBLE_TEXT_MUTATED",)


def test_revision_node_deduplicates_exact_normalized_failures_before_budgeting() -> None:
    """Would fail if duplicate QA evidence formed two event fingerprints or spent two slots."""
    failure = NormalizedFailureV4.from_fingerprint(
        FailureFingerprintV4.create(
            node="V4_RENDER_QA", page_id="page-1", failure_code="RENDER_OVERFLOW",
            affected_fragment_ids=(), geometry_region=None,
        )
    )

    result = revision_node(
        {"normalized_failures_v4": (failure, failure), "candidate_id": "candidate-a", "revision_id": "revision-1", "revision": 1, "revision_history_v4": ()}
    )

    assert len(result["revision_request_v4"].failure_fingerprints) == 1
    assert len(result["revision_history_v4"][0].failure_fingerprints) == 1


def test_revision_node_rejects_same_fingerprint_with_tampered_payload() -> None:
    """Would fail if hash-key dedup hid a non-canonical duplicate payload attack."""
    failure = NormalizedFailureV4.from_fingerprint(
        FailureFingerprintV4.create(
            node="V4_RENDER_QA", page_id="page-1", failure_code="RENDER_OVERFLOW",
            affected_fragment_ids=(), geometry_region=None,
        )
    )
    forged = failure.model_copy(update={"page_id": "page-2"})

    with pytest.raises(ValueError):
        revision_node(
            {"normalized_failures_v4": (failure, forged), "candidate_id": "candidate-a", "revision_id": "revision-1", "revision": 1, "revision_history_v4": ()}
        )


def test_revision_node_accepts_only_critic_failure_with_retained_passed_hard_gates(tmp_path) -> None:
    from tests.visual_design.v4.test_v4_render_qa import _world
    from tests.nodes.v4.test_design_qa import _fixture
    from src.visual_design.v4.render_qa import evaluate_v4_render
    from src.nodes.v4.design_qa import aggregate_design_qa

    values = _world(tmp_path)
    fixture = _fixture()
    q2 = aggregate_design_qa(
        semantic_qa=fixture["q0"], authoring_qa=fixture["q1"], carousel_design_plan=values["design_plan"],
        content_atom_set=values["content_atom_set"], content_lock=values["content_lock"],
        semantic_content_model=values["semantic_content_model"], page_brief_set=values["page_brief_set"],
        visual_direction_plan=values["visual_direction_plan"], asset_manifest=values["asset_manifest"],
    )
    assert q2.passed
    q3 = evaluate_v4_render(**values)
    failure = NormalizedFailureV4.from_fingerprint(FailureFingerprintV4.create(
        node="V4_VISUAL_CRITIC", page_id="page-1", failure_code="AESTHETIC_REVIEW_FAILED",
        affected_fragment_ids=(), geometry_region=None,
    ))
    from src.schemas.v4.critique import CarouselAestheticEvaluationV4, AestheticPageEvaluationV4, SetAestheticEvaluationV4, AestheticIssueV4
    issue = AestheticIssueV4.create(severity="major", dimension="rhythm", page_ids=(values["render_manifest"].page_ids[0],), evidence="page rhythm repeats without sufficient variation")
    critique = CarouselAestheticEvaluationV4.create(
        render_manifest_sha256=values["render_manifest"].canonical_sha256,
        render_qa_result_sha256=q3.canonical_sha256,
        page_brief_set_sha256=values["page_brief_set"].canonical_sha256,
        semantic_content_model_sha256=values["semantic_content_model"].canonical_sha256,
        authoring_model_identity="authoring", evaluator_model_identity="critic",
        pages=tuple(AestheticPageEvaluationV4.create(page_id=page_id, hierarchy=90, readability=90, composition=90, whitespace=90, visual_focus=90, asset_integration=90) for page_id in values["render_manifest"].page_ids),
        set_evaluation=SetAestheticEvaluationV4.create(rhythm=60, repetition=90, family_consistency=90, cover_body_consistency=90, issues=(issue,)),
    )
    result = revision_node({
        **values, "visual_critique": critique,
        "normalized_failures_v4": (failure,), "candidate_id": values["render_manifest"].candidate_id, "revision_id": values["render_manifest"].revision_id, "revision": 1,
        "revision_history_v4": (), "semantic_qa_result": fixture["q0"],
        "authoring_qa_result": fixture["q1"], "design_plan_qa_result_v4": None,
        "design_plan_qa_result": q2, "render_qa_result_v4": None, "render_qa_result": q3,
    })
    assert result["revision_request_v4"].target_layer == "AESTHETIC"


@pytest.mark.parametrize("retained_key, changed_field", (
    ("semantic_qa_result", "semantic_content_model_sha256"),
    ("authoring_qa_result", "narrative_sha256"),
))
def test_revision_node_rejects_self_consistent_unrelated_retained_q0_or_q1(
    tmp_path, retained_key, changed_field,
) -> None:
    """A standalone valid, rehashed gate cannot be substituted for Q2's exact input."""
    from tests.visual_design.v4.test_v4_render_qa import _world
    from tests.nodes.v4.test_design_qa import _fixture
    from src.visual_design.v4.render_qa import evaluate_v4_render
    from src.nodes.v4.design_qa import aggregate_design_qa

    values = _world(tmp_path)
    fixture = _fixture()
    q2 = aggregate_design_qa(
        semantic_qa=fixture["q0"], authoring_qa=fixture["q1"], carousel_design_plan=values["design_plan"],
        content_atom_set=values["content_atom_set"], content_lock=values["content_lock"],
        semantic_content_model=values["semantic_content_model"], page_brief_set=values["page_brief_set"],
        visual_direction_plan=values["visual_direction_plan"], asset_manifest=values["asset_manifest"],
    )
    q3 = evaluate_v4_render(**values)
    failure = NormalizedFailureV4.from_fingerprint(FailureFingerprintV4.create(
        node="V4_VISUAL_CRITIC", page_id="page-1", failure_code="AESTHETIC_REVIEW_FAILED",
        affected_fragment_ids=(), geometry_region=None,
    ))
    original = fixture["q0"] if retained_key == "semantic_qa_result" else fixture["q1"]
    payload = original.model_dump(mode="python", exclude={"canonical_sha256"})
    payload[changed_field] = "e" * 64
    payload["canonical_sha256"] = canonical_sha256_v4(payload)
    unrelated = type(original).model_validate(payload)
    unrelated.validate_integrity()

    state = {
        **values, "normalized_failures_v4": (failure,),
        "candidate_id": values["render_manifest"].candidate_id, "revision_id": values["render_manifest"].revision_id, "revision": 1, "revision_history_v4": (),
        "semantic_qa_result": unrelated if retained_key == "semantic_qa_result" else fixture["q0"],
        "authoring_qa_result": unrelated if retained_key == "authoring_qa_result" else fixture["q1"],
        "design_plan_qa_result_v4": q2, "render_qa_result_v4": q3,
    }
    with pytest.raises(ValueError, match="fresh passed Q0-Q3"):
        revision_node(state)


def test_revision_node_routes_failed_q1_with_retained_passed_q0() -> None:
    """Run 33 (2026-09-11): Q1 failed after Q0 passed, and the revision node
    raised ``requires exactly one failed Q0-Q3 state result`` because the
    retained passed Q0 result was counted as a competing failure source.
    visual_authoring deliberately keeps the passed Q0 (its re-entry needs it),
    so a downstream failure must be selected from the FAILED results only."""

    from tests.nodes.v4.test_authoring import RecordingGateway, _draft, _state
    from src.nodes.v4.authoring import visual_authoring_node
    from src.schemas.v4.direction import PageBriefDraftV4, PageBriefSetDraftV4, VisualAuthoringDraftV4

    draft = _draft()
    pages = list(draft.page_brief_set.pages)
    for index in range(1, 5):
        raw = pages[index].model_dump(mode="python")
        raw["fragment_refs"] = ()
        raw["visual_priority"] = ()
        raw["preferred_compositions"] = ()
        pages[index] = PageBriefDraftV4(**raw)
    invalid = VisualAuthoringDraftV4(
        narrative=draft.narrative,
        page_brief_set=PageBriefSetDraftV4(pages=tuple(pages)),
    )
    authoring_state = visual_authoring_node(
        _state(),
        gateway=RecordingGateway(invalid, []),
    )
    assert authoring_state["authoring_qa_result"].passed is False
    assert authoring_state["semantic_qa_result"].passed is True

    result = revision_node(
        {
            **authoring_state,
            "run_id": "run-1",
            "candidate_id": "candidate-1", "revision_id": "revision-1", "revision": 1,
            "revision_history_v4": (),
        }
    )

    request = result["revision_request_v4"]
    assert request.target_layer == "AUTHORING"
    assert request.permitted_operations == ("REPAGINATE",)
    assert result["revision_route"] == "authoring_reviser"


def test_revision_node_applies_invalidation_contract_to_state_channels() -> None:
    """Run 2026-09-20T150029: Q2 failed (REGIONAL_INFORMATION_DENSITY ->
    AUTHORING/REPAGINATE), the re-entered visual_authoring's Q1 failed again,
    and the revision node crashed with ``requires exactly one failed Q0-Q3
    state result`` because the stale failed design_plan_qa_result was never
    cleared. The request's invalidation contract names the downstream
    contracts to drop; the revision node must actually clear those state
    channels so at most one failed hard-gate result ever remains."""

    from tests.nodes.v4.test_authoring import RecordingGateway, _draft, _state
    from src.nodes.v4.authoring import visual_authoring_node
    from src.schemas.v4.direction import PageBriefDraftV4, PageBriefSetDraftV4, VisualAuthoringDraftV4

    draft = _draft()
    pages = list(draft.page_brief_set.pages)
    for index in range(1, 5):
        raw = pages[index].model_dump(mode="python")
        raw["fragment_refs"] = ()
        raw["visual_priority"] = ()
        raw["preferred_compositions"] = ()
        pages[index] = PageBriefDraftV4(**raw)
    invalid = VisualAuthoringDraftV4(
        narrative=draft.narrative,
        page_brief_set=PageBriefSetDraftV4(pages=tuple(pages)),
    )
    authoring_state = visual_authoring_node(
        _state(),
        gateway=RecordingGateway(invalid, []),
    )

    result = revision_node(
        {
            **authoring_state,
            "run_id": "run-1",
            "candidate_id": "candidate-1", "revision_id": "revision-1", "revision": 1,
            "revision_history_v4": (),
        }
    )

    request = result["revision_request_v4"]
    assert request.target_layer == "AUTHORING"
    # Every downstream contract the request invalidates must be cleared...
    for channel in (
        "design_plan_qa_result",
        "design_plan_qa_result_v4",
        "carousel_design_plan",
        "carousel_design_plan_v4",
        "render_manifest",
        "render_manifest_v4",
        "render_qa_result",
        "render_qa_result_v4",
        "visual_critique",
        "visual_critique_v4",
        "asset_manifest",
        "authoring_qa_result",
        "page_brief_set",
    ):
        assert result[channel] is None, channel
    # ...while contracts outside the invalidation (the passed Q0) stay
    # untouched — the patch must not even mention them.
    assert "semantic_qa_result" not in result
    assert "semantic_qa" not in result
    # Consumed normalized failures must not linger: after this revision the
    # producing node re-runs and its own (failed or passed) QA result becomes
    # the single failure source (run 2026-09-20T1705: stale composition
    # failures mixed with a fresh failed Q1 and tripped the guard).
    assert result["normalized_failures_v4"] is None
    # And the cleared state would leave exactly one failed result even if a
    # deeper gate's failed result had been present before the revision.
    assert "design_plan_qa_result" in request.invalidation.downstream_contracts


def test_revision_node_accepts_composition_originated_authoring_failure(tmp_path) -> None:
    """Run 2026-09-20T1637: composition surfaced an unplaceable page as an
    authoring-layer normalized failure while passed Q0/Q1 remain retained and
    Q2/Q3 never ran. The revision boundary must accept exactly that shape:
    every failure AUTHORING-origin, Q0/Q1 exact and passed, Q2/Q3 absent."""

    from tests.nodes.v4.test_design_qa import _fixture
    from tests.visual_design.v4.test_v4_render_qa import _world

    values = _world(tmp_path)
    fixture = _fixture()
    failure = NormalizedFailureV4.from_fingerprint(FailureFingerprintV4.create(
        node="V4_AUTHORING_QA", page_id="page_2", failure_code="PAGE_CONTENT_OVERSIZED",
        affected_fragment_ids=(), geometry_region=None,
    ))
    result = revision_node({
        **values,
        "normalized_failures_v4": (failure,),
        "candidate_id": "candidate-1", "revision_id": "revision-1", "revision": 1,
        "revision_history_v4": (),
        "semantic_qa_result": fixture["q0"],
        "authoring_qa_result": fixture["q1"],
        "design_plan_qa_result_v4": None, "design_plan_qa_result": None,
        "render_qa_result_v4": None, "render_qa_result": None,
    })
    assert result["revision_request_v4"].target_layer == "AUTHORING"
    assert result["revision_request_v4"].permitted_operations == ("REPAGINATE",)


def test_revision_node_rejects_authoring_normalized_failure_with_stale_q2(tmp_path) -> None:
    """The composition-originated path must stay narrow: a retained failed or
    present Q2/Q3 evidence with non-critic normalized failures still mixes."""
    from tests.nodes.v4.test_design_qa import _fixture
    from tests.visual_design.v4.test_v4_render_qa import _world

    values = _world(tmp_path)
    fixture = _fixture()
    failure = NormalizedFailureV4.from_fingerprint(FailureFingerprintV4.create(
        node="V4_AUTHORING_QA", page_id="page_2", failure_code="PAGE_CONTENT_OVERSIZED",
        affected_fragment_ids=(), geometry_region=None,
    ))
    import pytest as _pytest

    with _pytest.raises(ValueError):
        revision_node({
            **values,
            "normalized_failures_v4": (failure,),
            "candidate_id": "candidate-1", "revision_id": "revision-1", "revision": 1,
            "revision_history_v4": (),
            "semantic_qa_result": fixture["q0"],
            "authoring_qa_result": fixture["q1"],
            "design_plan_qa_result_v4": None,
            "design_plan_qa_result": fixture["q1"],  # stale present Q2-class evidence
            "render_qa_result_v4": None, "render_qa_result": None,
        })


def test_revision_node_prefers_fresh_failed_result_over_stale_normalized_tuple() -> None:
    """Run 2026-09-20T1705 (stuck resume): a composition-originated normalized
    tuple was consumed by revision-1, the authoring re-entry then published a
    fresh FAILED Q1, and the checkpoint still carried the old tuple. Resumes
    re-enter the revision node directly, so a freshly failed Q0-Q3 result must
    take precedence over the already-consumed tuple instead of tripping the
    mix guard forever."""
    from tests.nodes.v4.test_authoring import RecordingGateway, _draft, _state
    from src.nodes.v4.authoring import visual_authoring_node
    from src.schemas.v4.direction import PageBriefDraftV4, PageBriefSetDraftV4, VisualAuthoringDraftV4

    draft = _draft()
    pages = list(draft.page_brief_set.pages)
    for index in range(1, 5):
        raw = pages[index].model_dump(mode="python")
        raw["fragment_refs"] = ()
        raw["visual_priority"] = ()
        raw["preferred_compositions"] = ()
        pages[index] = PageBriefDraftV4(**raw)
    invalid = VisualAuthoringDraftV4(
        narrative=draft.narrative,
        page_brief_set=PageBriefSetDraftV4(pages=tuple(pages)),
    )
    authoring_state = visual_authoring_node(
        _state(), gateway=RecordingGateway(invalid, [])
    )
    assert authoring_state["authoring_qa_result"].passed is False

    stale_tuple = NormalizedFailureV4.from_fingerprint(FailureFingerprintV4.create(
        node="V4_AUTHORING_QA", page_id="page-002", failure_code="PAGE_CONTENT_OVERSIZED",
        affected_fragment_ids=(), geometry_region=None,
    ))

    result = revision_node(
        {
            **authoring_state,
            "run_id": "run-1",
            "candidate_id": "candidate-1", "revision_id": "revision-1", "revision": 1,
            "revision_history_v4": (),
            "normalized_failures_v4": (stale_tuple,),
        }
    )

    # Derived from the FRESH failed Q1 issues (page duty empties), not from
    # the stale page-002 tuple.
    request = result["revision_request_v4"]
    assert request.target_layer == "AUTHORING"
    assert "page_002" not in request.affected_pages
    assert result["normalized_failures_v4"] is None


def test_issue_failure_treats_empty_identity_strings_as_absent() -> None:
    """Run 2026-09-20T1705 (resume 3): a Q1 issue carried fragment_id="" and
    the fingerprint boundary correctly rejected ("",) as an unsanitized
    reference — crashing the revision derivation. Empty identity strings are
    absent identities and must normalize to the "all"/empty forms."""
    from src.nodes.v4.revision import _issue_failure

    failure = _issue_failure(
        node="V4_AUTHORING_QA",
        code="PAGE_BRIEF_DUPLICATE_SIGNATURE",
        page_id="",
        fragment_id="",
        region="",
    )
    assert failure.fingerprint.page_id == "all"
    assert failure.fingerprint.affected_fragment_ids == ()
    assert failure.fingerprint.geometry_region is None
