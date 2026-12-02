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
from src.visual_design.v4.tokens import DENSITY_LEVEL_VALUES_V4, get_family_tokens
from src.schemas.v4.direction import (
    AssetDirectiveV4,
    AssetDirectiveCandidateV4,
    AuthoringIssueV4,
    AuthoringQAResultV4,
    CarouselNarrativeDraftV4,
    CarouselNarrativeV4,
    PageBriefDraftV4,
    PageBriefCandidateV4,
    NarrativeBeatV4,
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
            " these checks; fix them AND re-validate the whole set against"
            " rules 1-10 before responding (fixing only the flagged pages has"
            " repeatedly re-broken other pages and exhausted the revision"
            " budget):\n"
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


def _snap_density_to_family_envelope(
    draft: VisualAuthoringDraftV4,
) -> VisualAuthoringDraftV4:
    """Snap out-of-envelope density levels to the nearest legal level.

    Run 2026-09-20T0111: FAMILY_DENSITY_OUT_OF_ENVELOPE exhausted a
    candidate after the provider re-chose a curve outside the family
    envelope. The envelope is on the wire (``family_constraints``), Q1
    enforces it, and snapping an illegal level to the NEAREST legal one —
    curve and page budgets kept in sync — is deterministic over the
    provider's own choice, not a new design decision.
    """

    envelope = get_family_tokens(draft.narrative.template_family).density_envelope
    allowed = tuple(
        level
        for level, value in DENSITY_LEVEL_VALUES_V4.items()
        if envelope.low <= value <= envelope.high
    )
    if not allowed or len(allowed) == len(DENSITY_LEVEL_VALUES_V4):
        return draft

    def _snap(level: str) -> str:
        value = DENSITY_LEVEL_VALUES_V4[level]
        if envelope.low <= value <= envelope.high:
            return level
        return min(
            allowed,
            key=lambda candidate: (
                abs(DENSITY_LEVEL_VALUES_V4[candidate] - value),
                DENSITY_LEVEL_VALUES_V4[candidate],
            ),
        )

    curve = tuple(_snap(level) for level in draft.narrative.density_curve)
    pages = tuple(
        (
            page.model_copy(update={"density_budget": _snap(page.density_budget)})
            if not (
                envelope.low
                <= DENSITY_LEVEL_VALUES_V4[page.density_budget]
                <= envelope.high
            )
            else page
        )
        for page in draft.page_brief_set.pages
    )
    if curve == draft.narrative.density_curve and pages == draft.page_brief_set.pages:
        return draft
    narrative = draft.narrative.model_copy(update={"density_curve": curve})
    return VisualAuthoringDraftV4(
        narrative=narrative,
        page_brief_set=PageBriefSetDraftV4(pages=pages),
    )


def _normalize_beat_task_kinds(
    draft: VisualAuthoringDraftV4,
    semantic_model: SemanticContentModelV4,
) -> VisualAuthoringDraftV4:
    """Re-type beats whose task_kind does not cover their fragment roles.

    Run 2026-09-20T0111: BEAT_TASK_KIND_MISMATCH (all pages) exhausted a
    candidate. Given a beat's fragment roles, the covering task kinds are
    computable from the supplied ``task_kind_compatible_roles`` table;
    re-typing an incompatible beat to the minimal covering kind is
    deterministic over the provider's own grouping. Uncoverable mixes stay
    for the typed ladder.
    """

    roles_by_fragment = {
        fragment.fragment_id: fragment.semantic_role
        for fragment in semantic_model.fragments
    }
    order = tuple(TASK_KIND_FRAGMENT_ROLES_V4)

    def _covering(fragment_ids: tuple[str, ...]) -> str | None:
        frag_roles = {
            roles_by_fragment[fragment_id]
            for fragment_id in fragment_ids
            if fragment_id in roles_by_fragment
        }
        if not frag_roles:
            return None
        candidates = [
            kind
            for kind in order
            if frag_roles <= set(TASK_KIND_FRAGMENT_ROLES_V4[kind])
        ]
        if not candidates:
            return None
        return min(
            candidates,
            key=lambda kind: (len(TASK_KIND_FRAGMENT_ROLES_V4[kind]), order.index(kind)),
        )

    new_beats = []
    changed = False
    for beat in draft.narrative.beats:
        frag_roles = {
            roles_by_fragment[fragment_id]
            for fragment_id in beat.fragment_refs
            if fragment_id in roles_by_fragment
        }
        if not frag_roles or frag_roles <= set(
            TASK_KIND_FRAGMENT_ROLES_V4[beat.task_kind]
        ):
            new_beats.append(beat)
            continue
        replacement = _covering(beat.fragment_refs)
        if replacement is None or replacement == beat.task_kind:
            new_beats.append(beat)
            continue
        new_beats.append(beat.model_copy(update={"task_kind": replacement}))
        changed = True
    if not changed:
        return draft
    narrative = draft.narrative.model_copy(update={"beats": tuple(new_beats)})
    return VisualAuthoringDraftV4(
        narrative=narrative,
        page_brief_set=draft.page_brief_set,
    )


def _normalize_fragment_ownership(
    draft: VisualAuthoringDraftV4,
    semantic_model: SemanticContentModelV4,
) -> VisualAuthoringDraftV4:
    """Repair the fragment->page partition deterministically.

    Run 2026-09-21T1134: a volume repair introduced
    FRAGMENT_OWNERSHIP_DUPLICATED which recurred and exhausted the candidate.
    Ownership is a set-partition over the provider's own grouping:
    first-claim-wins dedup, unowned fragments appended to the last page,
    empty pages dropped (never below the 5-page floor), note-only visual
    priority swapped to a non-note fragment of the same page, and beats
    re-mirrored. None of this is a new semantic decision.
    """

    roles_by_fragment = {
        fragment.fragment_id: fragment.semantic_role
        for fragment in semantic_model.fragments
    }
    all_fragment_ids = tuple(roles_by_fragment)

    claimed: set[str] = set()
    stage_pages: list[PageBriefDraftV4] = []
    for page in draft.page_brief_set.pages:
        refs = tuple(ref for ref in page.fragment_refs if ref not in claimed)
        claimed.update(refs)
        non_note_refs = tuple(
            ref for ref in refs if roles_by_fragment.get(ref) != "note"
        )
        priority = tuple(ref for ref in page.visual_priority if ref in refs)
        if not priority and refs:
            priority = (non_note_refs or refs)[0:1]
        elif priority and non_note_refs and not any(
            ref in non_note_refs for ref in priority
        ):
            # Note-role fragments cannot be a page's only visual priority.
            priority = (non_note_refs[0],)
        stage_pages.append(
            page.model_copy(
                update={"fragment_refs": refs, "visual_priority": priority}
            )
        )

    if stage_pages:
        unowned = tuple(
            ref for ref in all_fragment_ids if ref not in claimed
        )
        if unowned:
            last = stage_pages[-1]
            merged = tuple(last.fragment_refs) + unowned
            priority = tuple(last.visual_priority) or unowned[:1]
            stage_pages[-1] = last.model_copy(
                update={"fragment_refs": merged, "visual_priority": priority}
            )

    non_empty = [page for page in stage_pages if page.fragment_refs]
    kept_pages = non_empty if len(non_empty) >= 5 else stage_pages
    if any(not page.fragment_refs for page in kept_pages):
        # Below the 5-page floor an empty page cannot be dropped; leave the
        # set untouched for the typed ladder.
        return draft

    changed_any = len(kept_pages) != len(draft.page_brief_set.pages) or any(
        tuple(page.fragment_refs) != tuple(orig.fragment_refs)
        or tuple(page.visual_priority) != tuple(orig.visual_priority)
        for page, orig in zip(stage_pages, draft.page_brief_set.pages, strict=False)
    )
    if not changed_any:
        return draft

    renumbered_pages = tuple(
        page.model_copy(update={"sequence": index + 1})
        for index, page in enumerate(kept_pages)
    )
    # Rebuild beats as exact mirrors of the surviving pages, reusing the
    # provider's beat semantics where the beat_ref survives and deriving
    # minimal-cover task kinds for new or changed groupings.
    old_beats = {beat.beat_id: beat for beat in draft.narrative.beats}
    order = tuple(TASK_KIND_FRAGMENT_ROLES_V4)
    new_beats = []
    for page in renumbered_pages:
        old = old_beats.get(page.beat_ref)
        frag_roles = {
            roles_by_fragment[ref]
            for ref in page.fragment_refs
            if ref in roles_by_fragment
        }
        task_kind = old.task_kind if old is not None else None
        if not frag_roles or task_kind not in TASK_KIND_FRAGMENT_ROLES_V4 or not (
            frag_roles <= set(TASK_KIND_FRAGMENT_ROLES_V4[task_kind])
        ):
            candidates = [
                kind
                for kind in order
                if frag_roles and frag_roles <= set(TASK_KIND_FRAGMENT_ROLES_V4[kind])
            ]
            task_kind = (
                min(
                    candidates,
                    key=lambda kind: (
                        len(TASK_KIND_FRAGMENT_ROLES_V4[kind]),
                        order.index(kind),
                    ),
                )
                if candidates
                else (task_kind or "context")
            )
        new_beats.append(
            NarrativeBeatV4(
                beat_id=page.beat_ref,
                sequence=page.sequence,
                task_kind=task_kind,
                fragment_refs=page.fragment_refs,
                task=old.task if old is not None else f"page {page.sequence}",
            )
        )
    narrative = CarouselNarrativeDraftV4(
        **{
            **draft.narrative.model_dump(mode="python"),
            "beats": tuple(new_beats),
            "page_count": len(renumbered_pages),
            "density_curve": tuple(page.density_budget for page in renumbered_pages),
        }
    )
    return VisualAuthoringDraftV4(
        narrative=narrative,
        page_brief_set=PageBriefSetDraftV4(pages=renumbered_pages),
    )


def _split_oversized_pages(
    draft: VisualAuthoringDraftV4,
    semantic_model: SemanticContentModelV4,
) -> VisualAuthoringDraftV4:
    """Deterministically split pages that exceed their density budget.

    Runs 2026-09-20: PAGE_CONTENT_OVERSIZED whack-a-mole exhausted four
    candidates — the provider keeps moving overflow between pages instead
    of using the page-count lever, despite repair hints. Splitting the
    trailing overflow of an overloaded page into a fresh following page is
    deterministic constraint satisfaction over the provider's own
    pagination: fragments, densities, roles and compositions stay the
    provider's; only their grouping changes. Splits never sever a semantic
    group and never exceed the 5..18 page range; un-splittable overloads
    (single-fragment or group-locked) are left for the typed ladder.
    """

    from src.schemas.v4.direction import CarouselNarrativeDraftV4, VisualAuthoringDraftV4
    from src.visual_design.v4.authoring_qa import (
        _PAGE_CHARACTER_BUDGETS,
        _PAGE_FRAGMENT_BUDGETS,
        effective_fragment_chars_v4,
    )

    max_pages = 18
    fragment_chars = {
        fragment.fragment_id: effective_fragment_chars_v4(fragment)
        for fragment in semantic_model.fragments
    }
    group_members: dict[str, set[str]] = {}
    for group in semantic_model.groups:
        for fragment_id in group.fragment_ids:
            group_members.setdefault(fragment_id, set()).add(group.group_id)

    def _budget_parts(page):
        fragment_budget = _PAGE_FRAGMENT_BUDGETS.get(page.density_budget)
        character_budget = _PAGE_CHARACTER_BUDGETS.get(page.density_budget)
        if fragment_budget is None or character_budget is None:
            return None
        return fragment_budget, character_budget

    def _overflow_of(page, budgets):
        """Fragments to move out, or () when the page cannot be split."""
        fragment_budget, character_budget = budgets
        owned_chars = sum(
            fragment_chars.get(ref, 0) for ref in page.fragment_refs
        )
        over = (
            len(page.fragment_refs) > fragment_budget
            or owned_chars > character_budget
        )
        if not over or len(page.fragment_refs) < 2:
            return ()

        def _chars(count: int) -> int:
            return sum(
                fragment_chars.get(ref, 0)
                for ref in page.fragment_refs[:count]
            )

        def _locked(left_index: int) -> bool:
            # Groups may be noncontiguous and overlap; any group represented
            # on both sides would be severed by this cut.
            left_groups = set().union(
                *(group_members.get(ref, set()) for ref in page.fragment_refs[:left_index + 1])
            )
            right_groups = set().union(
                *(group_members.get(ref, set()) for ref in page.fragment_refs[left_index + 1:])
            )
            if left_groups & right_groups:
                return True
            left_refs = set(page.fragment_refs[:left_index + 1])
            right_refs = set(page.fragment_refs[left_index + 1:])
            return any(
                left_refs.intersection(directive.supports_fragment_refs)
                and right_refs.intersection(directive.supports_fragment_refs)
                for directive in page.asset_directives
            )

        upper = min(fragment_budget, len(page.fragment_refs) - 1)
        for candidate in range(upper, 0, -1):
            if _chars(candidate) > character_budget:
                continue
            if _locked(candidate - 1):
                continue
            return page.fragment_refs[candidate:]
        return ()

    pages = list(draft.page_brief_set.pages)
    beats = {beat.beat_id: beat for beat in draft.narrative.beats}
    new_pages: list = []
    new_beats: list = []
    new_curve: list[str] = []
    suffix_counters: dict[str, int] = {}
    split_counters: dict[str, int] = {}
    for page_index, page in enumerate(pages):
        current = page
        remaining_originals = len(pages) - page_index - 1
        while True:
            budgets = _budget_parts(current)
            overflow = _overflow_of(current, budgets) if budgets is not None else ()
            beat = beats.get(current.beat_ref)
            if not overflow or beat is None or len(new_pages) + 1 + remaining_originals >= max_pages:
                new_pages.append(current)
                if beat is not None:
                    new_beats.append(beat)
                new_curve.append(current.density_budget)
                break

            kept_refs = current.fragment_refs[: len(current.fragment_refs) - len(overflow)]
            base_id = page.page_id
            split_n = split_counters.get(base_id, 0) + 1
            split_counters[base_id] = split_n
            split_page_id = (
                f"{base_id}-x" if split_n == 1 else f"{base_id}-x{split_n}"
            )
            split_beat_id = (
                f"{beat.beat_id}-x" if split_n == 1 else f"{beat.beat_id}-x{split_n}"
            )
            count = suffix_counters.get(current.narrative_role, 0) + 1
            suffix_counters[current.narrative_role] = count
            kept_set = set(kept_refs)
            overflow_set = set(overflow)
            kept_priority = tuple(ref for ref in current.visual_priority if ref in kept_set) or kept_refs[:1]
            overflow_priority = tuple(ref for ref in current.visual_priority if ref in overflow_set) or overflow[:1]
            moved_directives = tuple(
                directive.model_copy(update={"page_id": split_page_id})
                for directive in current.asset_directives
                if set(directive.supports_fragment_refs) <= overflow_set
            )
            kept_directives = tuple(
                directive for directive in current.asset_directives
                if not set(directive.supports_fragment_refs) <= overflow_set
            )
            new_pages.append(current.model_copy(update={
                "fragment_refs": kept_refs, "visual_priority": kept_priority,
                "asset_directives": kept_directives,
            }))
            new_beats.append(beat.model_copy(update={"fragment_refs": kept_refs}))
            new_curve.append(current.density_budget)
            current = current.model_copy(
                update={
                    "page_id": split_page_id,
                    "beat_ref": split_beat_id,
                    "narrative_role": f"{current.narrative_role}·续{count}",
                    "fragment_refs": overflow,
                    "visual_priority": overflow_priority,
                    "asset_directives": moved_directives,
                }
            )
            beats[split_beat_id] = beat.model_copy(
                update={"beat_id": split_beat_id, "fragment_refs": overflow}
            )

    if len(new_pages) == len(pages):
        return draft

    # Renumber sequences and rebuild the mirrored narrative curve/beats.
    renumbered_pages = tuple(
        page.model_copy(update={"sequence": index + 1})
        for index, page in enumerate(new_pages)
    )
    renumbered_beats = tuple(
        beat.model_copy(update={"sequence": index + 1})
        for index, beat in enumerate(new_beats)
    )
    narrative = CarouselNarrativeDraftV4(
        **{
            **draft.narrative.model_dump(mode="python"),
            "beats": renumbered_beats,
            "page_count": len(renumbered_pages),
            "density_curve": tuple(new_curve),
        }
    )
    from src.schemas.v4.direction import PageBriefSetDraftV4

    return VisualAuthoringDraftV4(
        narrative=narrative,
        page_brief_set=PageBriefSetDraftV4(pages=renumbered_pages),
    )


def _normalize_narrative_roles(
    pages: tuple[PageBriefDraftV4, ...],
) -> tuple[PageBriefDraftV4, ...]:
    """Normalize narrative roles deterministically.

    Q1 forbids three consecutive pages repeating one ``narrative_role``.
    Providers keep assigning a task-kind-derived constant label to nearly
    every page (run 2026-09-20T2344: ten NARRATIVE_ROLE_REPEATED findings
    survived a whole-set revalidation round and exhausted the candidate).
    Suffixing the third-and-later members of a run is deterministic
    constraint satisfaction over the provider's own labels, not a new
    semantic decision; roles are planning metadata and never visible copy.
    """

    normalized: list[PageBriefDraftV4] = []
    suffix_counters: dict[str, int] = {}
    for page in pages:
        role = page.narrative_role
        if (
            len(normalized) >= 2
            and normalized[-1].narrative_role == role
            and normalized[-2].narrative_role == role
        ):
            count = suffix_counters.get(role, 0) + 1
            suffix_counters[role] = count
            page = page.model_copy(update={"narrative_role": f"{role}·续{count}"})
        normalized.append(page)
    return tuple(normalized)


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
        for page in _normalize_adjacent_first_compositions(
            _normalize_narrative_roles(draft.pages), narrative
        )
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
        # This node is the re-entry target for revision requests; the
        # normalized failures that produced the request are consumed here and
        # must not linger beside the fresh QA result this node publishes
        # (run 2026-09-20T1705: stale composition failures poisoned the next
        # revision derivation).
        "normalized_failures_v4": None,
        **({"revision_aesthetic_feedback_v4": None} if qa_result.passed else {}),
    }


def _authoring_revision_feedback(state: Mapping[str, Any]) -> dict[str, Any] | None:
    feedback = revision_feedback(state.get("revision_history_v4", ()))
    aesthetic = state.get("revision_aesthetic_feedback_v4")
    if aesthetic is not None:
        if not isinstance(aesthetic, Mapping):
            raise ValueError("invalid aesthetic revision feedback")
        feedback = {**(feedback or {}), "aesthetic": dict(aesthetic)}
    return feedback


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
            feedback=_authoring_revision_feedback(state),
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
        draft = _snap_density_to_family_envelope(draft)
        draft = _normalize_beat_task_kinds(draft, semantic_model)
        draft = _normalize_fragment_ownership(draft, semantic_model)
        draft = _split_oversized_pages(draft, semantic_model)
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
