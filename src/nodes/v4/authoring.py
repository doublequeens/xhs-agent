"""Gateway-backed v4 authoring node and the Q1 route boundary."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from src.schemas.content_lock import ContentLock
from src.schemas.v4.content import (
    ContentAtomSetV4,
    VisibleCopyProjectionV4,
    canonical_sha256_v4,
    validate_persisted_contract,
)
from src.schemas.v4.direction import (
    AssetDirectiveV4,
    AssetDirectiveCandidateV4,
    AuthoringIssueV4,
    AuthoringQAResultV4,
    CarouselNarrativeDraftV4,
    CarouselNarrativeV4,
    PageBriefDraftV4,
    PageBriefCandidateV4,
    PageBriefSetDraftV4,
    PageBriefSetCandidateV4,
    PageBriefSetV4,
    PageBriefV4,
    TASK_KIND_FRAGMENT_ROLES_V4,
    VisualAuthoringDraftV4,
    VisualDirectionPlanV4,
    canonical_direction_sha256_v4,
)
from src.schemas.v4.semantic import SemanticContentModelV4, SemanticQAResultV4
from src.visual_ai.protocols import InvocationPolicy, InvocationRequest
from src.nodes.v4.revision_feedback import revision_feedback
from src.visual_design.v4.authoring_qa import (
    AuthoringCandidatePreflightV4,
    evaluate_authoring,
)
from src.visual_design.v4.grammars import GRAMMARS
from src.visual_design.v4.tokens import FAMILY_TOKENS
from src.nodes.v4.semantic import route_after_semantic_qa


_PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / "base" / "v4_visual_authoring.txt"
_CURRENT_NODE = "V4_VISUAL_AUTHORING"
_NEXT_ROUTE = "asset_resolver"
_FAIL_ROUTE = "visual_authoring"


def _required_identity(state: Mapping[str, Any], field_name: str) -> str:
    value = state.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"visual_authoring requires non-empty state.{field_name}")
    return value


def _coerce(value: Any, model_type: type[Any], field_name: str) -> Any:
    # Checkpoint rebuilds leave nested tuples as lists; strict contracts only
    # accept them through the JSON seam (same boundary as the revision node).
    if isinstance(value, model_type) or isinstance(value, Mapping):
        try:
            return validate_persisted_contract(value, model_type)
        except Exception as exc:
            raise ValueError(f"visual_authoring persisted {field_name} is invalid") from exc
    raise ValueError(f"visual_authoring requires persisted {field_name}")


def _load_prompt() -> str:
    prompt = _PROMPT_PATH.read_text(encoding="utf-8")
    if not prompt.strip():
        raise ValueError("v4 visual authoring prompt must not be empty")
    return prompt


def _revalidate_draft(value: Any) -> VisualAuthoringDraftV4:
    raw = value.model_dump(mode="python") if isinstance(value, VisualAuthoringDraftV4) else value
    return VisualAuthoringDraftV4.model_validate(raw)


def _revalidate_q0(state: Mapping[str, Any]) -> tuple[
    ContentAtomSetV4,
    ContentLock,
    VisibleCopyProjectionV4 | None,
    SemanticContentModelV4,
    SemanticQAResultV4,
]:
    """Revalidate all persisted Q0 inputs and reject stale passed results."""

    atom_set = _coerce(state.get("content_atom_set"), ContentAtomSetV4, "content_atom_set")
    lock = _coerce(state.get("content_lock"), ContentLock, "content_lock")
    projection_value = state.get("visible_copy_projection")
    projection = (
        _coerce(projection_value, VisibleCopyProjectionV4, "visible_copy_projection")
        if projection_value is not None
        else None
    )
    try:
        atom_set.validate_integrity()
        if projection is not None:
            atom_set.validate_projection(projection)
    except Exception as exc:
        raise ValueError("visual_authoring persisted content projection is invalid") from exc
    if lock.content_atom_set_sha256 != atom_set.canonical_sha256:
        raise ValueError("visual_authoring content_lock is bound to a different atom set")
    if projection is None and any(
        atom.role in {"table_header", "table_cell"} for atom in atom_set.atoms
    ):
        raise ValueError("visual_authoring requires visible_copy_projection for table content")

    model_value = state.get("semantic_content_model", state.get("semantic_model"))
    model = _coerce(model_value, SemanticContentModelV4, "semantic_content_model")
    persisted_value = state.get("semantic_qa_result")
    if isinstance(persisted_value, SemanticQAResultV4) or isinstance(persisted_value, Mapping):
        try:
            persisted = validate_persisted_contract(persisted_value, SemanticQAResultV4)
        except Exception as exc:
            raise ValueError("visual_authoring requires a valid semantic_qa_result") from exc
    else:
        raise ValueError("visual_authoring requires persisted semantic_qa_result")

    # Task 7's route helper recomputes Q0 from the current persisted contracts.
    # A stale passed result therefore cannot unlock the gateway.
    q0_state = dict(state)
    q0_state["semantic_content_model"] = model
    q0_state["semantic_qa_result"] = persisted
    if route_after_semantic_qa(q0_state) != "visual_authoring":
        raise ValueError("visual_authoring requires a fresh passed semantic QA result")
    return atom_set, lock, projection, model, persisted


def _family_constraints() -> dict[str, Any]:
    """Static per-family composition envelope for the authoring provider.

    The deterministic composition planner rejects a page whose density falls
    outside the selected family envelope or whose composition is
    task/role/density incompatible (runs 26/39). The provider can only avoid
    those violations if the envelopes are on the wire.
    """

    _level_values = {"low": 0.25, "medium": 0.5, "high": 0.75}

    def _levels(envelope: Any) -> list[str]:
        return [
            level
            for level, value in _level_values.items()
            if envelope.low <= value <= envelope.high
        ]

    return {
        family: {
            "density_envelope_levels": _levels(tokens.density_envelope),
            "minimum_whitespace_ratio": round(tokens.whitespace_envelope.low, 3),
            "compositions": {
                grammar_id: {
                    "density_levels": _levels(grammar.density_range),
                    "allowed_task_kinds": list(grammar.allowed_narrative_roles),
                    "allowed_page_roles": list(grammar.allowed_page_roles),
                }
                for grammar_id, grammar in GRAMMARS.items()
            },
        }
        for family, tokens in FAMILY_TOKENS.items()
    }


def _request_payload(
    atom_set: ContentAtomSetV4,
    lock: ContentLock,
    model: SemanticContentModelV4,
    feedback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # Fragment metadata is enough to choose page tasks.  Exact visible text is
    # intentionally not sent as an output field and is reconstructed locally
    # only by the earlier semantic boundary.
    fragments = tuple(
        {
            "fragment_id": fragment.fragment_id,
            "source_atom_id": fragment.source_atom_id,
            "semantic_role": fragment.semantic_role,
            "sequence_index": fragment.sequence_index,
            "parent_fragment_id": fragment.parent_fragment_id,
        }
        for fragment in model.fragments
    )
    groups = tuple(
        {
            "group_id": group.group_id,
            "group_kind": group.group_kind,
            "fragment_ids": group.fragment_ids,
            "ordering": group.ordering,
        }
        for group in model.groups
    )
    context = {
        "content_atom_set_sha256": atom_set.canonical_sha256,
        "content_lock_sha256": lock.canonical_sha256,
        "semantic_content_model_sha256": model.canonical_sha256,
        "fragments": fragments,
        "groups": groups,
        "task_kind_compatible_roles": {
            kind: list(roles) for kind, roles in TASK_KIND_FRAGMENT_ROLES_V4.items()
        },
        "family_constraints": _family_constraints(),
        "constraints": {
            "allow_visible_text_output": False,
            "allow_fragment_text_output": False,
            "allow_coordinates": False,
            "allow_pixel_boxes": False,
            "allow_html_css_dom": False,
            "fragment_reference_mode": "opaque_ids_only",
            "page_count_range": "5..18",
            "one_template_family": True,
        },
    }
    # As in semantic modeling, metadata alone never reaches the SDK prompt.
    # Only this explicit contract context is sent, never the whole state.
    prompt = _load_prompt() + "\nAuthoring input JSON:\n" + json.dumps(
        context, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    if feedback is not None:
        context = {**context, "revision_feedback": feedback}
        prompt += (
            "\nRevision feedback — the previous visual authoring attempt failed"
            " these checks; fix them:\n"
            + json.dumps(feedback, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )
    return {
        **context,
        "prompt": prompt,
    }


def _asset_candidate_from_draft(value: Any) -> AssetDirectiveCandidateV4:
    draft = value if isinstance(value, dict) else value.model_dump(mode="python")
    return AssetDirectiveCandidateV4.model_validate(draft)


def _asset_from_candidate(value: AssetDirectiveCandidateV4) -> AssetDirectiveV4:
    payload = value.model_dump(mode="python")
    # Resolution is an asset safety contract, not provider-controlled layout.
    payload.update(min_width=1080, min_height=1440, resolution=(1080, 1440))
    return AssetDirectiveV4.model_validate(payload)


def _derive_narrative(
    draft: CarouselNarrativeDraftV4,
    *,
    atom_set: ContentAtomSetV4,
) -> CarouselNarrativeV4:
    payload = draft.model_dump(mode="python")
    payload["content_atom_set_sha256"] = atom_set.canonical_sha256
    canonical_payload = dict(payload)
    return CarouselNarrativeV4(
        **payload,
        canonical_sha256=canonical_sha256_v4(canonical_payload),
    )


def _derive_page_candidate(value: PageBriefDraftV4) -> PageBriefCandidateV4:
    payload = value.model_dump(mode="python")
    payload["asset_directives"] = tuple(
        _asset_candidate_from_draft(item) for item in value.asset_directives
    )
    return PageBriefCandidateV4.model_validate(payload)


def _derive_page_brief(value: PageBriefCandidateV4) -> PageBriefV4:
    payload = value.model_dump(mode="python")
    payload["asset_directives"] = tuple(
        _asset_from_candidate(item) for item in value.asset_directives
    )
    return PageBriefV4(
        **payload,
        canonical_sha256=canonical_sha256_v4(payload),
    )


def _normalize_density_curve(draft: VisualAuthoringDraftV4) -> VisualAuthoringDraftV4:
    """Break any run of three or more consecutive high-density pages.

    Q1 forbids three consecutive ``high`` densities (run 45:
    DENSITY_CURVE_UNBALANCED), but the provider legitimately wants dense
    middles. Clamping every third ``high`` in such a run down to ``medium``
    — in both the narrative curve and the page budgets so they stay equal —
    is deterministic constraint satisfaction, not a content decision.
    """

    curve = list(draft.narrative.density_curve)
    pages = list(draft.page_brief_set.pages)
    if len(curve) != len(pages) or not curve:
        return draft
    changed = False
    for index in range(2, len(curve)):
        if curve[index - 2] == curve[index - 1] == curve[index] == "high":
            curve[index] = "medium"
            changed = True
    if not changed:
        return draft
    updated_pages = tuple(
        page.model_copy(update={"density_budget": curve[index]})
        if page.density_budget != curve[index]
        else page
        for index, page in enumerate(pages)
    )
    narrative = draft.narrative.model_copy(update={"density_curve": tuple(curve)})
    return VisualAuthoringDraftV4(
        narrative=narrative,
        page_brief_set=PageBriefSetDraftV4(pages=updated_pages),
    )


def _normalize_adjacent_first_compositions(
    pages: tuple[PageBriefDraftV4, ...],
    narrative: CarouselNarrativeV4 | None = None,
) -> tuple[PageBriefDraftV4, ...]:
    """Normalize per-page composition preferences deterministically.

    Q1 forbids adjacent pages repeating the same first preferred composition
    (run 41: a single COMPOSITION_REPEATED exhausted the whole candidate).
    Every page declares a candidate list; choosing the first entry that
    differs from the previous page's choice is deterministic constraint
    satisfaction over the provider's own candidates, not a new decision. A
    page with no alternative keeps its declared order and faces Q1 as-is.

    Single-candidate pages also gain one task-kind-compatible backup
    (run 47 restart: Q2's CHANGE_GRAMMAR repair aborted because no page had a
    second grammar to switch to). The backup never becomes the first choice
    here; it only keeps the deterministic repair ladder usable.
    """

    task_kind_by_beat = {
        beat.beat_id: beat.task_kind
        for beat in (narrative.beats if narrative is not None else ())
    }
    from src.schemas.v4.direction import ALLOWED_COMPOSITIONS_V4
    from src.visual_design.v4.grammars import GRAMMARS

    def _backup_grammar(page: PageBriefDraftV4, forbidden: set[str]) -> str | None:
        task_kind = task_kind_by_beat.get(page.beat_ref)
        if task_kind is None:
            return None
        for grammar_id in ALLOWED_COMPOSITIONS_V4:
            if grammar_id in forbidden:
                continue
            if task_kind in GRAMMARS[grammar_id].allowed_narrative_roles:
                return grammar_id
        return None

    # Pass 1: ensure at least two candidates per page.
    backed: list[PageBriefDraftV4] = []
    for page in pages:
        existing = tuple(page.preferred_compositions)
        if len(existing) < 2:
            backup = _backup_grammar(page, set(existing))
            if backup is not None:
                existing = (*existing, backup)
        if existing != tuple(page.preferred_compositions):
            page = page.model_copy(update={"preferred_compositions": existing})
        backed.append(page)

    # Pass 2: adjacent first-choice deduplication.
    normalized: list[PageBriefDraftV4] = []
    previous_first: str | None = None
    for page in backed:
        compositions = list(page.preferred_compositions)
        if previous_first is not None and compositions and compositions[0] == previous_first:
            for index in range(1, len(compositions)):
                if compositions[index] != previous_first:
                    compositions[0], compositions[index] = compositions[index], compositions[0]
                    break
        if compositions:
            page = page.model_copy(
                update={"preferred_compositions": tuple(compositions)}
            )
        normalized.append(page)
        previous_first = (
            normalized[-1].preferred_compositions[0]
            if normalized[-1].preferred_compositions
            else None
        )
    return tuple(normalized)


def _derive_page_brief_set_candidate(
    draft: PageBriefSetDraftV4,
    *,
    narrative: CarouselNarrativeV4,
    semantic_model: SemanticContentModelV4,
    atom_set: ContentAtomSetV4,
) -> PageBriefSetCandidateV4:
    pages = tuple(
        _derive_page_candidate(page)
        for page in _normalize_adjacent_first_compositions(draft.pages, narrative)
    )
    return PageBriefSetCandidateV4(
        page_count=narrative.page_count,
        pages=pages,
        template_family=narrative.template_family,
        content_atom_set_sha256=atom_set.canonical_sha256,
        semantic_content_model_sha256=semantic_model.canonical_sha256,
    )


def _derive_page_brief_set(
    candidate: PageBriefSetCandidateV4,
    *,
    narrative: CarouselNarrativeV4,
    semantic_model: SemanticContentModelV4,
    atom_set: ContentAtomSetV4,
) -> PageBriefSetV4:
    pages = tuple(_derive_page_brief(page) for page in candidate.pages)
    payload = {
        "page_count": narrative.page_count,
        "pages": pages,
        "template_family": narrative.template_family,
        "content_atom_set_sha256": atom_set.canonical_sha256,
        "semantic_content_model_sha256": semantic_model.canonical_sha256,
    }
    # PageBriefSetV4's validator hashes with ``exclude_none=True``; compute
    # the construction hash through the exact same function (run 47 restart:
    # a directive without ``query_or_prompt`` made the null field flip the
    # hand-rolled payload hash).
    staged = PageBriefSetV4.model_construct(**payload, canonical_sha256="0" * 64)
    return PageBriefSetV4(
        **payload,
        canonical_sha256=canonical_direction_sha256_v4(staged, exclude_none=True),
    )


def _derive_plan(
    *,
    semantic_model: SemanticContentModelV4,
    atom_set: ContentAtomSetV4,
    narrative: CarouselNarrativeV4,
    page_brief_set: PageBriefSetV4,
) -> VisualDirectionPlanV4:
    payload = {
        "semantic_content_model": semantic_model,
        "narrative": narrative,
        "page_brief_set": page_brief_set,
        "template_family": narrative.template_family,
        "page_count": narrative.page_count,
        "content_atom_set_sha256": atom_set.canonical_sha256,
        "semantic_content_model_sha256": semantic_model.canonical_sha256,
        "narrative_sha256": narrative.canonical_sha256,
        "page_brief_set_sha256": page_brief_set.canonical_sha256,
    }
    return VisualDirectionPlanV4(
        **payload,
        canonical_sha256=canonical_sha256_v4(payload),
    )


def _failed_qa(
    *,
    candidate_sha256: str | None = None,
    location: str = "provider_draft",
    issues: tuple[AuthoringIssueV4, ...] | None = None,
) -> AuthoringQAResultV4:
    issue_set = issues or (
        AuthoringIssueV4(
            code="SCHEMA_INVALID",
            location=location,
            message="visual authoring candidate failed local contract preflight",
            evidence="sanitized local schema diagnostic",
        ),
    )
    payload = {
        "passed": False,
        "issues": issue_set,
        "content_atom_set_sha256": None,
        "content_lock_sha256": None,
        "semantic_content_model_sha256": None,
        "narrative_sha256": None,
        "page_brief_set_sha256": None,
        "visual_direction_plan_sha256": None,
        "candidate_sha256": candidate_sha256,
    }
    return AuthoringQAResultV4(
        **payload,
        canonical_sha256=canonical_sha256_v4(payload),
    )


def _node_result(
    *,
    atom_set: ContentAtomSetV4,
    lock: ContentLock,
    semantic_model: SemanticContentModelV4,
    q0: SemanticQAResultV4,
    narrative: CarouselNarrativeV4 | None,
    page_brief_set: PageBriefSetV4 | None,
    plan: VisualDirectionPlanV4 | None,
    qa_result: AuthoringQAResultV4,
) -> dict[str, Any]:
    route = _NEXT_ROUTE if qa_result.passed else _FAIL_ROUTE
    return {
        "content_atom_set": atom_set,
        "content_lock": lock,
        "semantic_content_model": semantic_model,
        "semantic_model": semantic_model,
        "semantic_qa_result": q0,
        "narrative": narrative,
        "carousel_narrative": narrative,
        "page_brief_set": page_brief_set,
        "page_briefs": page_brief_set,
        "visual_direction_plan": plan,
        "authoring_qa_result": qa_result,
        "authoring_route": route,
        "visual_route": route,
        "route": route,
        "current_node": _CURRENT_NODE,
    }


def visual_authoring_node(
    state: Mapping[str, Any],
    *,
    gateway: Any | None = None,
    policy: InvocationPolicy | None = None,
) -> dict[str, Any]:
    """Produce semantic narrative/page briefs through one injected gateway call."""

    if not isinstance(state, Mapping):
        raise ValueError("visual_authoring requires state")
    run_id = _required_identity(state, "run_id")
    run_mode = _required_identity(state, "run_mode")
    candidate_id = _required_identity(state, "candidate_id")
    revision_id = _required_identity(state, "revision_id")
    parent_revision_id = state.get("parent_revision_id")
    if parent_revision_id is not None and (
        not isinstance(parent_revision_id, str) or not parent_revision_id.strip()
    ):
        raise ValueError("visual_authoring state.parent_revision_id must be non-empty or None")

    atom_set, lock, _projection, semantic_model, _q0 = _revalidate_q0(state)
    gateway = gateway if gateway is not None else state.get("visual_llm_gateway")
    if gateway is None or not callable(getattr(gateway, "invoke_structured", None)):
        raise ValueError("visual_authoring requires an injected VisualLLMGateway")

    request = InvocationRequest(
        run_id=run_id,
        run_mode=run_mode,
        candidate_id=candidate_id,
        revision_id=revision_id,
        parent_revision_id=parent_revision_id,
        node="visual_authoring",
        # Before any page exists, this stable sentinel keeps request identity
        # non-empty and independent of untrusted provider output.
        page_ids=("carousel",),
        operation_kind="visual_authoring",
        payload=_request_payload(
            atom_set,
            lock,
            semantic_model,
            feedback=revision_feedback(state.get("revision_history_v4", ())),
        ),
    )

    # Gateway failures intentionally propagate.  This node owns no retry,
    # timeout, provider selection or fallback policy of its own.
    if policy is None:
        draft_value = gateway.invoke_structured(request, VisualAuthoringDraftV4)
    else:
        draft_value = gateway.invoke_structured(request, VisualAuthoringDraftV4, policy)
    try:
        draft = _revalidate_draft(draft_value)
        draft = _normalize_density_curve(draft)
        narrative = _derive_narrative(draft.narrative, atom_set=atom_set)
        candidate = _derive_page_brief_set_candidate(
            draft.page_brief_set,
            narrative=narrative,
            semantic_model=semantic_model,
            atom_set=atom_set,
        )
    except ValidationError:
        # A successfully invoked provider can still return a malformed
        # semantic candidate.  Return a sanitized hard-gate result instead of
        # allowing a durable-construction ValidationError to escape.
        qa_result = _failed_qa(
            location="provider_draft",
        )
        return _node_result(
            atom_set=atom_set,
            lock=lock,
            semantic_model=semantic_model,
            q0=_q0,
            narrative=None,
            page_brief_set=None,
            plan=None,
            qa_result=qa_result,
        )

    # Q1 evaluates the relaxed candidate first.  Only a passing candidate is
    # converted into the strict durable page-brief and plan contracts.
    candidate_qa = evaluate_authoring(
        candidate,
        semantic_model,
        narrative,
        content_lock=lock,
        content_atom_set=atom_set,
    )
    if not isinstance(candidate_qa, AuthoringCandidatePreflightV4):
        raise RuntimeError("candidate preflight returned a durable Q1 result")
    if not candidate_qa.passed:
        qa_result = _failed_qa(
            candidate_sha256=candidate_qa.candidate_sha256,
            issues=candidate_qa.issues,
        )
        return _node_result(
            atom_set=atom_set,
            lock=lock,
            semantic_model=semantic_model,
            q0=_q0,
            narrative=narrative,
            page_brief_set=None,
            plan=None,
            qa_result=qa_result,
        )

    page_brief_set = _derive_page_brief_set(
        candidate,
        narrative=narrative,
        semantic_model=semantic_model,
        atom_set=atom_set,
    )
    plan = _derive_plan(
        semantic_model=semantic_model,
        atom_set=atom_set,
        narrative=narrative,
        page_brief_set=page_brief_set,
    )

    qa_result = evaluate_authoring(
        page_brief_set,
        semantic_model,
        narrative,
        plan,
        content_lock=lock,
        content_atom_set=atom_set,
    )
    return _node_result(
        atom_set=atom_set,
        lock=lock,
        semantic_model=semantic_model,
        q0=_q0,
        narrative=narrative,
        page_brief_set=page_brief_set,
        plan=plan,
        qa_result=qa_result,
    )


def route_after_authoring_qa(state: Mapping[str, Any]) -> str:
    """Recompute Q0/Q1 and route only a fresh, hash-equal passed result."""

    try:
        if not isinstance(state, Mapping):
            return _FAIL_ROUTE
        atom_set, lock, _projection, model, _q0 = _revalidate_q0(state)
        narrative_value = state.get("narrative", state.get("carousel_narrative"))
        narrative = _coerce(narrative_value, CarouselNarrativeV4, "narrative")
        page_set = _coerce(
            state.get("page_brief_set", state.get("page_briefs")),
            PageBriefSetV4,
            "page_brief_set",
        )
        plan = _coerce(
            state.get("visual_direction_plan"), VisualDirectionPlanV4, "visual_direction_plan"
        )
        fresh = evaluate_authoring(
            page_set,
            model,
            narrative,
            plan,
            content_lock=lock,
            content_atom_set=atom_set,
        )
        persisted_value = state.get("authoring_qa_result")
        if not isinstance(persisted_value, (AuthoringQAResultV4, Mapping)):
            return _FAIL_ROUTE
        try:
            persisted = validate_persisted_contract(persisted_value, AuthoringQAResultV4)
        except Exception:
            return _FAIL_ROUTE
        if not fresh.passed or persisted != fresh:
            return _FAIL_ROUTE
        return _NEXT_ROUTE
    except Exception:
        return _FAIL_ROUTE


# Explicit aliases keep the v4 node discoverable to graph wiring and tests.
authoring_node = visual_authoring_node
v4_visual_authoring_node = visual_authoring_node
route_after_visual_authoring_qa = route_after_authoring_qa


__all__ = [
    "authoring_node",
    "route_after_authoring_qa",
    "route_after_visual_authoring_qa",
    "v4_visual_authoring_node",
    "visual_authoring_node",
]
