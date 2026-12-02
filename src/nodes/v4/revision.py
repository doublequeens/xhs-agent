"""Strict graph boundary for deterministic v4 visual repair routing."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from src.schemas.v4.direction import AuthoringQAResultV4
from src.schemas.v4.layout import CarouselDesignPlanV4
from src.schemas.v4.quality import DesignPlanQAResultV4
from src.schemas.v4.rendering import RenderManifestV4, RenderQAResultV4
from src.schemas.v4.direction import PageBriefSetV4
from src.schemas.v4.semantic import SemanticContentModelV4
from src.schemas.v4.revision import (
    FailureFingerprintV4,
    NormalizedFailureV4,
    RevisionEventV4,
    RevisionRequestV4,
)
from src.schemas.v4.semantic import SemanticQAResultV4
from src.visual_design.v4.revisions import append_revision_event, layer_for_failure_code, route_revision


_ROUTE_FOR_LAYER = {
    "SEMANTIC": "semantic_reviser", "AUTHORING": "authoring_reviser", "ASSET": "asset_resolver",
    "COMPOSITION": "composition_reviser", "LAYOUT": "layout_reviser", "RENDER": "render", "AESTHETIC": "visual_critic",
}

# Logical invalidation contracts (revisions._INVALIDATION) mapped to the
# concrete graph state channels they must clear. Run 2026-09-20T150029: the
# stale failed design_plan_qa_result survived an AUTHORING revision, so the
# next revision found two failed hard-gate results and crashed with
# "requires exactly one failed Q0-Q3 state result".
_INVALIDATION_CHANNELS = {
    "semantic_content_model": ("semantic_content_model", "semantic_content_model_v4", "semantic_model"),
    "semantic_qa_result": ("semantic_qa_result", "semantic_qa"),
    "page_brief_set": ("page_brief_set", "page_brief_set_v4", "page_briefs", "narrative", "carousel_narrative"),
    "visual_direction_plan": ("visual_direction_plan",),
    "authoring_qa_result": ("authoring_qa_result", "authoring_qa"),
    "asset_manifest": ("asset_manifest", "asset_manifest_v4", "assets", "asset_resolution_result", "asset_resolution_result_v4", "asset_resolution_result_sha256_v4", "asset_transaction_evidence", "unresolved_optional_assets", "artifact_paths", "asset_transaction_paths"),
    "carousel_design_plan": ("carousel_design_plan", "carousel_design_plan_v4", "layout_programs", "layout_program", "compiled_pages"),
    "design_plan_qa_result": ("design_plan_qa_result", "design_plan_qa_result_v4", "design_metrics_qa_result"),
    "render_manifest": ("render_manifest", "render_manifest_v4"),
    "render_qa_result": ("render_qa_result", "render_qa_result_v4"),
    "visual_critique": ("visual_critique", "visual_critique_v4"),
    "human_review": (
        "review_workspace", "review_workspace_v4", "review_workspace_reference", "review_workspace_reference_v4",
        "human_review_decision",
        "human_review_decision_v4",
        "human_review_decision_reference",
        "human_review_decision_reference_v4",
    ),
    "final_policy_attestation": ("final_policy_attestation", "final_policy_attestation_v4", "final_policy_guard_passed_v4"),
}


def _invalidation_clears(invalidation: Any) -> dict[str, None]:
    clears: dict[str, None] = {}
    for contract in invalidation.downstream_contracts:
        for channel in _INVALIDATION_CHANNELS.get(contract, ()):
            clears[channel] = None
    return clears


def _canonical(value: Any, model_type: type, label: str) -> Any:
    """Revalidate one contract through its strict canonical-JSON boundary.

    LangGraph checkpoints rebuild pydantic contracts with ``model_construct``
    (nested models left as dicts, tuples as lists), so exact-class identity is
    not enough after any checkpoint hop.
    """

    from src.schemas.v4.content import canonical_json_v4
    import warnings

    if isinstance(value, Mapping):
        payload = dict(value)
    elif isinstance(value, model_type):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            payload = value.model_dump(mode="json")
    else:
        raise ValueError(f"v4 revision {label} must be an exact {model_type.__name__}")
    try:
        restored = model_type.model_validate_json(
            canonical_json_v4(payload).encode("utf-8")
        )
    except Exception:
        raise ValueError(f"v4 revision {label} is stale or invalid") from None
    return restored


_CANONICAL_CHANNELS: tuple[tuple[tuple[str, ...], type], ...] = (
    (("render_qa_result_v4", "render_qa_result"), RenderQAResultV4),
    (("design_plan_qa_result_v4", "design_plan_qa_result"), DesignPlanQAResultV4),
    (("authoring_qa_result", "authoring_qa"), AuthoringQAResultV4),
    (("semantic_qa_result", "semantic_qa"), SemanticQAResultV4),
    (("page_brief_set", "page_briefs"), PageBriefSetV4),
    (("carousel_design_plan_v4", "carousel_design_plan"), CarouselDesignPlanV4),
    (("render_manifest_v4", "render_manifest"), RenderManifestV4),
    (("semantic_content_model", "semantic_model"), SemanticContentModelV4),
)


def _canonical_state(state: Mapping[str, Any]) -> dict[str, Any]:
    """Rebuild every checkpoint-carried contract the revision node checks."""

    mapping = dict(state)
    for aliases, model_type in _CANONICAL_CHANNELS:
        for alias in aliases:
            value = mapping.get(alias)
            if value is not None:
                mapping[alias] = _canonical(value, model_type, alias)
    history = mapping.get("revision_history_v4")
    if history:
        mapping["revision_history_v4"] = tuple(
            _canonical(event, RevisionEventV4, "revision event")
            for event in history
        )
    existing_request = mapping.get("revision_request_v4")
    if existing_request is not None:
        mapping["revision_request_v4"] = _canonical(
            existing_request, RevisionRequestV4, "revision request"
        )
    failures = mapping.get("normalized_failures_v4")
    if failures:
        mapping["normalized_failures_v4"] = tuple(
            _canonical(item, NormalizedFailureV4, "normalized failure")
            for item in failures
        )
    return mapping


def _first_value(state: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in state and state[key] is not None:
            return state[key]
    return None


def _issue_failure(*, node: str, code: str, page_id: str | None, fragment_id: str | None, region: str | None) -> NormalizedFailureV4:
    # Empty identity strings are absent identities (run 2026-09-20T1705:
    # a Q1 issue carried fragment_id="" and the fingerprint boundary
    # correctly rejected the ("",) tuple); normalize them to the absent forms
    # instead of crashing the revision derivation.
    page_id = page_id or None
    fragment_id = fragment_id or None
    region = region or None
    fingerprint = FailureFingerprintV4.create(
        node=node, page_id=page_id or "all", failure_code=code,
        affected_fragment_ids=() if fragment_id is None else (fragment_id,), geometry_region=region,
    )
    return NormalizedFailureV4.from_fingerprint(fingerprint)


def _failures_from_result(result: object) -> tuple[NormalizedFailureV4, ...]:
    """Accept only exact current Q0-Q3 contracts, never structural lookalikes."""
    if type(result) is SemanticQAResultV4:
        result.validate_integrity()
        if result.passed:
            raise ValueError("Q0 passed result cannot request revision")
        return tuple(_issue_failure(node="V4_SEMANTIC_QA", code=issue.code, page_id=None, fragment_id=issue.fragment_id or issue.atom_id, region=issue.group_id) for issue in result.issues)
    if type(result) is AuthoringQAResultV4:
        result.validate_integrity()
        if result.passed:
            raise ValueError("Q1 passed result cannot request revision")
        return tuple(_issue_failure(node="V4_AUTHORING_QA", code=issue.code, page_id=issue.page_id, fragment_id=issue.fragment_id, region=issue.directive_id) for issue in result.issues)
    if type(result) is DesignPlanQAResultV4:
        result.validate_integrity()
        if result.passed:
            raise ValueError("Q2 passed result cannot request revision")
        return tuple(_issue_failure(node="V4_DESIGN_QA", code=issue.code, page_id=issue.page_id, fragment_id=issue.fragment_ref, region=issue.region_id or issue.element_id) for page in result.page_metrics for issue in page.issues)
    if type(result) is RenderQAResultV4:
        result.validate_integrity()
        if result.passed:
            raise ValueError("Q3 passed result cannot request revision")
        return tuple(_issue_failure(node="V4_RENDER_QA", code=issue.code, page_id=issue.page_id, fragment_id=issue.fragment_ref, region=issue.element_id) for issue in result.issues)
    raise ValueError("v4 revision node requires an exact failed Q0-Q3 result")


def _result_from_state(state: Mapping[str, Any]) -> object:
    """Select the one FAILED hard-gate result from current state.

    Upstream layers legitimately retain their PASSED results while a later
    gate fails (visual_authoring keeps the passed Q0 it revalidated, and its
    revision re-entry requires that result). Retained passed results are
    therefore ignored here; exactly one failed result must remain.
    """

    candidates = tuple(
        (value, channel)
        for channel, value in (
            ("render_qa_result", _first_value(state, "render_qa_result_v4", "render_qa_result")),
            ("design_plan_qa_result", _first_value(state, "design_plan_qa_result_v4", "design_plan_qa_result")),
            ("authoring_qa_result", _first_value(state, "authoring_qa_result")),
            ("semantic_qa_result", _first_value(state, "semantic_qa_result")),
        )
        if value is not None
    )
    failed = tuple(value for value, _channel in candidates if not getattr(value, "passed", True))
    if len(failed) != 1:
        if not failed and len(candidates) == 1 and getattr(candidates[0][0], "passed", False):
            # A single PASSED result cannot request revision either; report it
            # through the same exact-contract check as before.
            return candidates[0][0]
        raise ValueError("v4 revision node requires exactly one failed Q0-Q3 state result")
    return failed[0]


def _normalized_failures_from_state(state: Mapping[str, Any]) -> tuple[NormalizedFailureV4, ...]:
    # A freshly failed Q0-Q3 result always takes precedence over any
    # normalized tuple: the tuple was consumed by the prior revision
    # derivation, and a producing node's re-entry publishes newer evidence.
    # Without this precedence a checkpointed tuple beside a fresh failed
    # result traps every resume in the mix guard (run 2026-09-20T1705).
    try:
        fresh = _result_from_state(state)
    except ValueError:
        fresh = None
    if fresh is not None:
        return _failures_from_result(fresh)
    if state.get("normalized_failures_v4") is None:
        return _failures_from_result(_result_from_state(state))
    values = state["normalized_failures_v4"]
    if type(values) is not tuple or not values or any(type(item) is not NormalizedFailureV4 for item in values):
        raise ValueError("v4 revision node requires exact normalized failure tuple")
    for value in values:
        value.validate_contract()
    if any(item.failure_code == "HUMAN_REVIEW_ASSET_REJECTED" for item in values):
        from src.review.v4_decisions import route_after_human_review_v4, _restore_route_context_inputs
        from src.schemas.v4.review import HumanReviewRouteContextV4, HumanReviewRouteEvidenceV4
        try:
            context = _canonical(state.get("human_review_route_context_v4"), HumanReviewRouteContextV4, "human review route context")
            evidence = _canonical(state.get("human_review_route_evidence_v4"), HumanReviewRouteEvidenceV4, "human review route evidence")
            if route_after_human_review_v4({"human_review_route_context_v4": context, "human_review_route_evidence_v4": evidence}) != "asset_resolver":
                raise ValueError
            _, inputs = _restore_route_context_inputs(context)
            if (inputs.artifact_paths.identity.run_id != state.get("run_id")
                or inputs.artifact_paths.identity.candidate_id != state.get("candidate_id")
                or inputs.artifact_paths.identity.revision_id != state.get("revision_id")):
                raise ValueError
            by_id = {item.asset_id: item for item in inputs.asset_manifest.items}
            rejected = tuple(item for item in context.decision.asset_decisions if item.decision == "rejected")
            expected = tuple(_issue_failure(node="V4_HUMAN_REVIEW", code="HUMAN_REVIEW_ASSET_REJECTED", page_id=by_id[item.asset_id].page_id, fragment_id=None, region=item.asset_id) for item in rejected)
            if not expected or {item.fingerprint.canonical_sha256 for item in expected} != {item.fingerprint.canonical_sha256 for item in values}:
                raise ValueError
            return values
        except Exception:
            raise ValueError("human asset revision requires verified matching rejection") from None
    retained = (
        _first_value(state, "render_qa_result_v4", "render_qa_result"),
        _first_value(state, "design_plan_qa_result_v4", "design_plan_qa_result"),
        _first_value(state, "authoring_qa_result"), _first_value(state, "semantic_qa_result"),
    )
    if all(item is None for item in retained) and all(item.fingerprint.node == "V4_VISUAL_CRITIC" for item in values):
        raise ValueError("v4 aesthetic revision requires retained passed Q0-Q3 evidence")
    if any(item is not None for item in retained):
        # Q4 is the one valid normalized consumer that follows passed Q0-Q3.
        # It must carry only the exact closed critic failure and every retained
        # hard gate must still be exact, validated and passed.
        if any(item.fingerprint.node != "V4_VISUAL_CRITIC" or item.failure_code != "AESTHETIC_REVIEW_FAILED" for item in values):
            # Composition-originated authoring revision (run 2026-09-20T1637):
            # placement surfaced an unplaceable page AFTER the authoring gate;
            # exactly Q0/Q1 are retained (passed), Q2/Q3 never ran. Every
            # failure must be AUTHORING-origin and the retained evidence
            # exact, validated and passed.
            if (
                all(
                    item.fingerprint.node == "V4_AUTHORING_QA"
                    and item.failure_code == "PAGE_CONTENT_OVERSIZED"
                    for item in values
                )
                and retained[0] is None
                and retained[1] is None
                and type(retained[2]) is AuthoringQAResultV4
                and type(retained[3]) is SemanticQAResultV4
            ):
                try:
                    retained[2].validate_integrity()
                    retained[3].validate_integrity()
                    if not retained[2].passed or not retained[3].passed:
                        raise ValueError
                except Exception:
                    raise ValueError(
                        "v4 composition-originated revision requires passed Q0/Q1 evidence"
                    ) from None
                return values
            raise ValueError("v4 revision node cannot mix non-aesthetic normalized failures with hard-QA evidence")
        expected = (RenderQAResultV4, DesignPlanQAResultV4, AuthoringQAResultV4, SemanticQAResultV4)
        if any(type(item) is not model for item, model in zip(retained, expected, strict=True)):
            raise ValueError("v4 aesthetic revision requires all exact retained Q0-Q3 evidence")
        try:
            for item in retained:
                item.validate_integrity()
                if not item.passed:
                    raise ValueError
            manifest = _first_value(state, "render_manifest_v4", "render_manifest")
            page_set = _first_value(state, "page_brief_set", "page_briefs")
            semantic = _first_value(state, "semantic_content_model", "semantic_model")
            if type(manifest) is not RenderManifestV4 or type(page_set) is not PageBriefSetV4 or type(semantic) is not SemanticContentModelV4:
                raise ValueError
            manifest.validate_integrity(); page_set.validate_integrity(); semantic.validate_integrity()
            q3, q2 = retained[0], retained[1]
            if q2.semantic_qa != retained[3] or q2.authoring_qa != retained[2]:
                raise ValueError
            if (q3.render_manifest_sha256 != manifest.canonical_sha256 or q3.design_plan_qa_sha256 != q2.canonical_sha256 or q3.page_brief_set_sha256 != page_set.canonical_sha256 or q3.semantic_content_model_sha256 != semantic.canonical_sha256):
                raise ValueError
        except Exception:
            raise ValueError("v4 aesthetic revision requires fresh passed Q0-Q3 evidence") from None
    return values


def _select_upstream_failures(failures: tuple[NormalizedFailureV4, ...]) -> tuple[NormalizedFailureV4, ...]:
    """Repair the earliest layer; its exact failures invalidate later symptoms."""
    ordered_layers = ("SEMANTIC", "AUTHORING", "ASSET", "COMPOSITION", "LAYOUT", "RENDER", "AESTHETIC")
    unique: dict[str, NormalizedFailureV4] = {}
    for item in failures:
        key = item.fingerprint.canonical_sha256
        previous = unique.get(key)
        if previous is not None and previous.model_dump(mode="json") != item.model_dump(mode="json"):
            raise ValueError("same v4 revision fingerprint has inconsistent normalized payload")
        unique[key] = item
    deduplicated = tuple(unique[key] for key in sorted(unique))
    layer_by_failure = {
        item.fingerprint.canonical_sha256: layer_for_failure_code(item.failure_code, node=item.fingerprint.node)
        for item in deduplicated
    }
    target = next(layer for layer in ordered_layers if layer in layer_by_failure.values())
    selected = tuple(item for item in deduplicated if layer_by_failure[item.fingerprint.canonical_sha256] == target)
    return selected


def revision_node(
    state: Mapping[str, Any], *, gateway: Any | None = None
) -> dict[str, Any]:
    """Derive one repair request, append one event, and publish no human route."""
    if not isinstance(state, Mapping):
        raise TypeError("v4 revision node requires a state mapping")
    state = _canonical_state(state)
    existing_request = state.get("revision_request_v4")
    if existing_request is not None:
        # The boundary derives requests and never accepts caller-supplied
        # ones — but its own previous derivation legitimately persists in
        # graph state when a repair loop re-enters this node.  Its own prior
        # request is identifiable: it binds exactly the fingerprints of the
        # last durable history event.
        history_for_check = tuple(state.get("revision_history_v4", ()))
        last_event = history_for_check[-1] if history_for_check else None
        last_fingerprints = (
            {fp.canonical_sha256 for fp in last_event.fingerprints}
            if last_event is not None
            else set()
        )
        if set(existing_request.failure_fingerprints) != last_fingerprints:
            raise ValueError(
                "v4 revision node derives requests and rejects caller-supplied requests"
            )
    candidate_id = state.get("candidate_id")
    if type(candidate_id) is not str:
        raise ValueError("v4 revision node requires a candidate_id")
    raw_history = state.get("revision_history_v4") or ()
    if type(raw_history) is not tuple or any(type(event) is not RevisionEventV4 for event in raw_history):
        raise ValueError("v4 revision history must contain exact revision events")
    history = tuple(raw_history)
    inferred_prior = history[-1].revision_id if history else None
    prior = state.get("prior_revision_id")
    if prior is None:
        prior = inferred_prior
    if prior != inferred_prior:
        raise ValueError("v4 revision prior identity does not match durable history")
    failures = _select_upstream_failures(_normalized_failures_from_state(state))
    request = route_revision(
        failures, history, candidate_id=candidate_id, prior_revision_id=prior,
        page_brief_set=_first_value(state, "page_brief_set", "page_briefs"),
        carousel_design_plan=_first_value(state, "carousel_design_plan_v4", "carousel_design_plan"),
    )
    current_id = state.get("revision_id")
    if not isinstance(current_id, str) or not current_id.startswith("revision-") or not current_id[9:].isdigit():
        raise ValueError("v4 revision requires a numeric working revision_id")
    current_number = state.get("revision", int(current_id[9:]))
    if type(current_number) is not int or current_number < 1:
        raise ValueError("v4 revision requires a positive numeric revision")
    last_number = int(history[-1].revision_id[9:]) if history and history[-1].revision_id.startswith("revision-") and history[-1].revision_id[9:].isdigit() else 0
    next_number = max(current_number, int(current_id[9:]), last_number) + 1
    next_id = f"revision-{next_number}"
    event = append_revision_event(
        request, failures, candidate_id=candidate_id, revision_id=next_id,
        page_brief_set=_first_value(state, "page_brief_set", "page_briefs"),
        carousel_design_plan=_first_value(state, "carousel_design_plan_v4", "carousel_design_plan"),
    )
    route = _ROUTE_FOR_LAYER[request.target_layer]
    if request.permitted_operations in (("REFLOW",), ("REVIEW_AESTHETIC",)):
        route = "authoring_reviser"
    elif request.permitted_operations in (("CHANGE_GRAMMAR",), ("RERENDER",)):
        route = "asset_resolver"
    patch = {
        "revision": next_number, "revision_id": next_id, "parent_revision_id": current_id,
        "prior_revision_id": event.revision_id,
        "revision_request_v4": request, "revision_history_v4": (*history, event),
        "revision_invalidation_v4": request.invalidation, "route": route, "visual_route": route,
        "revision_route": route, "current_node": "V4_REVISION",
        # Normalized failures are consumed by this derivation; leaving them in
        # state would mix stale failures with the producing node's next QA
        # result (run 2026-09-20T1705).
        "normalized_failures_v4": None,
    }
    if request.target_layer == "ASSET":
        patch["revision_asset_source_v4"] = None
    if request.permitted_operations == ("CHANGE_GRAMMAR",):
        patch["revision_grammar_source_v4"] = {
            "page_brief_set": _first_value(state, "page_brief_set", "page_briefs"),
            "carousel_design_plan": _first_value(state, "carousel_design_plan_v4", "carousel_design_plan"),
        }
    if request.target_layer == "AESTHETIC":
        from src.schemas.v4.critique import CarouselAestheticEvaluationV4
        critique = _canonical(_first_value(state, "visual_critique_v4", "visual_critique"), CarouselAestheticEvaluationV4, "visual critique")
        critique.validate_integrity()
        manifest = _first_value(state, "render_manifest_v4", "render_manifest")
        q3 = _first_value(state, "render_qa_result_v4", "render_qa_result")
        pages = _first_value(state, "page_brief_set", "page_briefs")
        semantic = _first_value(state, "semantic_content_model", "semantic_model")
        if (critique.render_manifest_sha256 != manifest.canonical_sha256
            or critique.render_qa_result_sha256 != q3.canonical_sha256
            or critique.page_brief_set_sha256 != pages.canonical_sha256
            or critique.semantic_content_model_sha256 != semantic.canonical_sha256):
            raise ValueError("aesthetic revision critique is stale")
        issues = [issue.model_dump(mode="json", exclude={"canonical_sha256"}) for page in critique.pages for issue in page.issues]
        issues.extend(issue.model_dump(mode="json", exclude={"canonical_sha256"}) for issue in critique.set_evaluation.issues)
        patch["revision_aesthetic_feedback_v4"] = {
            "issues": issues[:32],
            "pages": [page.model_dump(mode="json", exclude={"issues", "canonical_sha256"}) for page in critique.pages],
            "set_evaluation": critique.set_evaluation.model_dump(mode="json", exclude={"issues", "canonical_sha256"}),
            "review_feedback": state.get("review_feedback"),
        }
    # Capture the independently pinned transaction before clearing the current identity.
    if "asset_manifest" in request.invalidation.downstream_contracts and request.target_layer != "ASSET":
        source_result = state.get("asset_resolution_result")
        source_digest = state.get("asset_resolution_result_sha256_v4")
        source_paths = state.get("artifact_paths")
        source_direction = state.get("visual_direction_plan")
        if all(value is not None for value in (source_result, source_digest, source_paths, source_direction)):
            from src.nodes.v4.assets import _coerce_plan
            source_direction = _coerce_plan(source_direction)
            patch["revision_asset_source_v4"] = {
                "source_result": source_result, "source_result_sha256": source_digest,
                "source_paths": source_paths, "source_directives": source_direction.asset_directives,
            }
    if state.get("human_review_route_context_v4") is not None:
        from src.review.v4_decisions import clear_human_review_route_context_v4
        patch.update(clear_human_review_route_context_v4())
        patch["review_status"] = None
    # Apply the invalidation contract to state so no downstream contract
    # (or its failed QA result) outlives the producing node that will rebuild
    # it; exactly one failed hard-gate result may ever request a revision.
    patch.update(_invalidation_clears(request.invalidation))
    if gateway is not None:
        run_id = state.get("run_id")
        if type(run_id) is not str or not run_id:
            raise ValueError("v4 revision ledger persistence requires run_id")
        recorder = getattr(gateway, "record_revision_event", None)
        if not callable(recorder):
            raise ValueError("v4 revision gateway cannot persist durable events")
        recorder(run_id, event)
    return patch


v4_revision_node = revision_node

__all__ = ["revision_node", "v4_revision_node"]
