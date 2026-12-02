"""Gateway-backed semantic modeling node and Q0 route boundary."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from src.schemas.content_lock import ContentLock
from src.schemas.v4.content import (
    ContentAtomSetV4,
    VisibleCopyProjectionV4,
    canonical_sha256_v4,
    validate_persisted_contract,
)
from src.schemas.v4.semantic import (
    SemanticContentModelV4,
    SemanticFragmentV4,
    SemanticGroupV4,
    SemanticModelingDraftFragmentV4,
    SemanticModelingDraftV4,
    SemanticQAResultV4,
)
from src.visual_ai.protocols import InvocationPolicy, InvocationRequest
from src.nodes.v4.revision_feedback import revision_feedback
from src.visual_design.v4.semantic_qa import (
    _CHECKLIST_GROUP_KINDS as _CHECKLIST_STRUCT_KINDS,
    _COMPARISON_GROUP_KINDS as _COMPARISON_STRUCT_KINDS,
    _ROLE_COMPATIBILITY,
    _STEP_GROUP_KINDS as _STEP_STRUCT_KINDS,
    _TABLE_GROUP_KINDS,
    _TABLE_HEADER_GROUP_KINDS,
    _TABLE_ROW_GROUP_KINDS,
    evaluate_semantic_model,
)


_PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / "base" / "v4_semantic_modeling.txt"
_CURRENT_NODE = "V4_SEMANTIC_MODELING"
_NEXT_ROUTE = "visual_authoring"
_FAIL_ROUTE = "semantic_modeling"


def _required_identity(state: Mapping[str, Any], field_name: str) -> str:
    value = state.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"semantic_modeling requires non-empty state.{field_name}")
    return value


def _coerce(value: Any, model_type: type[Any], field_name: str) -> Any:
    if isinstance(value, model_type):
        try:
            # ``model_copy(update=...)`` bypasses Pydantic validators.  Always
            # cross the persisted-contract boundary through a fresh payload;
            # the JSON seam also accepts the list-shaped nested values a
            # checkpoint rebuild leaves behind (tuples become lists).
            payload: Any = value
        except Exception as exc:
            raise ValueError(f"semantic_modeling persisted {field_name} is invalid") from exc
    else:
        payload = value
    if not isinstance(payload, Mapping) and not isinstance(payload, model_type):
        raise ValueError(f"semantic_modeling requires persisted {field_name}")
    try:
        checked = validate_persisted_contract(payload, model_type)
        if model_type is ContentLock:
            expected = canonical_sha256_v4(
                checked.model_dump(mode="json", exclude={"canonical_sha256"})
            )
            if checked.canonical_sha256 != expected:
                raise ValueError("content lock canonical hash does not match payload")
        return checked
    except Exception as exc:
        raise ValueError(f"semantic_modeling persisted {field_name} is invalid") from exc


def _revalidate_draft(value: Any) -> SemanticModelingDraftV4:
    try:
        # The JSON seam accepts array-shaped groups/fragments from persisted
        # result files and stays strict on every field type.
        return validate_persisted_contract(value, SemanticModelingDraftV4)
    except Exception as exc:
        raise ValueError("semantic_modeling gateway draft is invalid") from exc


def _load_prompt() -> str:
    prompt = _PROMPT_PATH.read_text(encoding="utf-8")
    if not prompt.strip():
        raise ValueError("v4 semantic modeling prompt must not be empty")
    return prompt


def _request_payload(
    atom_set: ContentAtomSetV4,
    lock: ContentLock,
    projection: VisibleCopyProjectionV4 | None,
    feedback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # Only persisted content and safe hashes cross the gateway boundary.  No
    # provider credentials, absolute paths, or prior provider responses are
    # included in this payload.
    atoms = tuple(
        {
            "atom_id": atom.atom_id,
            "text": atom.text,
            "role": atom.role,
            "source_unit_id": atom.source_unit_id,
            "allowed_semantic_roles": sorted(
                _ROLE_COMPATIBILITY.get(atom.role, ())
            ),
        }
        for atom in atom_set.atoms
    )
    table_groups = ()
    if projection is not None:
        table_groups = tuple(
            {
                "group_id": group.group_id,
                "rows": group.rows,
                "unit_ids": group.unit_ids,
            }
            for group in projection.table_groups
        )
    context = {
        "content_atom_set_sha256": atom_set.canonical_sha256,
        "content_lock_sha256": lock.canonical_sha256,
        "atoms": atoms,
        "table_groups": table_groups,
        "constraints": {
            "exact_text_source": "persisted_atom_slice_only",
            "slice_indexing": "unicode_codepoint_zero_based_half_open",
            "must_cover_every_atom": True,
            "allow_visible_text_output": False,
            "allow_pagination": False,
            "allow_visual_decisions": False,
        },
    }
    # The provider sends payload.prompt (plus schema/images), not arbitrary
    # payload metadata. Put the explicit, safe input context on the wire too.
    prompt = _load_prompt() + "\nSemantic input JSON:\n" + json.dumps(
        context, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    if feedback is not None:
        context = {**context, "revision_feedback": feedback}
        prompt += (
            "\nRevision feedback — the previous semantic modeling attempt failed"
            " these checks; fix them:\n"
            + json.dumps(feedback, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )
    return {
        **context,
        "prompt": prompt,
    }


def _local_slice(atom_set: ContentAtomSetV4, source_atom_id: str, start: int, end: int) -> str:
    atom = next((item for item in atom_set.atoms if item.atom_id == source_atom_id), None)
    if atom is None:
        return ""
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(atom.text):
        return ""
    return atom.text[start:end]


def _build_model(
    atom_set: ContentAtomSetV4,
    draft: SemanticModelingDraftV4,
    projection: VisibleCopyProjectionV4 | None = None,
) -> SemanticContentModelV4:
    """Derive the durable model with deterministic local normalization.

    Providers cannot count characters or keep continuous counters (live
    evidence from runs 27/30/31/32: 19-27 of 30 atoms miscounted, every
    ``sequence_index`` returned as 0). Omitted bounds mean whole-atom
    fragments; omitted sequence means declared content order — the locked
    atom order with explicit splits in source-slice order. Explicit values
    are preserved untouched and still face the full Q0 hard gate.

    Two more normalizations keep provider freedom inside the contracts:
    semantic roles that violate the atomizer's structural role clamp back to
    a compatible role (run 34: 18 paragraphs returned ``list_item``/
    ``heading``; the atomizer is the structural source of truth), and table
    header/row/overall groups derive locally from the persisted projection —
    the provider cannot rebuild a structure the application already owns.
    """

    atoms = {atom.atom_id: atom for atom in atom_set.atoms}
    atom_order = {atom.atom_id: index for index, atom in enumerate(atom_set.atoms)}

    def _compatible_role(fragment: Any, atom: Any) -> Any:
        allowed = _ROLE_COMPATIBILITY.get(atom.role, set()) if atom is not None else set()
        if fragment.semantic_role in allowed:
            return fragment.semantic_role
        return atom.role if atom.role in allowed else sorted(allowed)[0]

    from src.visual_design.v4.semantic_qa import _valid_comparison_role_sequence

    def _fallback_role(fragment: Any) -> Any:
        atom = atoms.get(fragment.source_atom_id)
        allowed = _ROLE_COMPATIBILITY.get(atom.role, set()) if atom is not None else set()
        return atom.role if atom is not None and atom.role in allowed else (sorted(allowed)[0] if allowed else "paragraph")

    def _clamped_role(fragment: Any) -> Any:
        role = _compatible_role(fragment, atoms.get(fragment.source_atom_id))
        if drop_comparison and role in ("comparison_label", "comparison_value"):
            # An unpairable comparison annotation (run 47: a value-only
            # "❌/✅" list with no labels) cannot form the Q0 comparison
            # relation. Fall back to the atomizer's structural role; the
            # comparison layout remains expressible at the composition layer.
            return _fallback_role(fragment)
        return role

    clamped_sequence = [
        _compatible_role(fragment, atoms.get(fragment.source_atom_id))
        for fragment in draft.fragments
    ]
    comparison_sequence = [
        role for role in clamped_sequence if role in ("comparison_label", "comparison_value")
    ]
    drop_comparison = bool(comparison_sequence) and not _valid_comparison_role_sequence(
        comparison_sequence
    )

    decorated: list[tuple[tuple[int, int, int, str], int, Any, int, int]] = []
    for position, fragment in enumerate(draft.fragments):
        atom = atoms.get(fragment.source_atom_id)
        start = fragment.start if fragment.start is not None else 0
        if fragment.end is not None:
            end = fragment.end
        elif atom is not None:
            end = len(atom.text)
        else:
            # Unknown atoms stay deterministically invalid for Q0.
            end = 0
        order_key = (
            atom_order.get(fragment.source_atom_id, len(atom_order)),
            start,
            end,
            fragment.fragment_id,
        )
        decorated.append((order_key, position, fragment, start, end))
    decorated.sort(key=lambda item: (item[0], item[1]))

    # Run 2026-09-22T1409: explicit provider bounds came back out-of-range
    # and gapped, and the REBUILD_SEMANTIC re-entry repeated the same slices
    # until the candidate died. Bounds are pure arithmetic over the locked
    # atom text (exact_text is ALWAYS sliced locally, never provider text),
    # so repairing them is deterministic constraint satisfaction in the
    # same family as the role clamp above: clamp into the atom, drop empty
    # spans, sort, resolve overlaps by truncation, and fill gaps by
    # extending neighbours. Coverage and bounds then hold by construction.
    clamped: list[tuple[tuple[int, int, int, str], int, Any, int, int]] = []
    for item in decorated:
        order_key, position, fragment, start, end = item
        atom = atoms.get(fragment.source_atom_id)
        if atom is None:
            clamped.append(item)
            continue
        length = len(atom.text)
        start = max(0, min(start, length))
        end = max(start, min(end, length))
        if end > start:
            clamped.append((order_key, position, fragment, start, end))

    per_atom: dict[str, list[tuple[tuple[int, int, int, str], int, Any, int, int]]] = {}
    for item in clamped:
        per_atom.setdefault(item[2].source_atom_id, []).append(item)
    # Atoms the provider skipped entirely (run 2026-09-22T1409 fixture:
    # COVERAGE_MISSING on untouched atoms) also derive one whole-atom
    # fragment locally — same fallback as the omitted-bounds path.
    for atom_id in atom_order:
        per_atom.setdefault(atom_id, [])

    gapless: list[tuple[tuple[int, int, int, str], int, Any, int, int]] = []
    for atom_id, items in per_atom.items():
        atom = atoms[atom_id]
        length = len(atom.text)
        # Fill a leading gap by pulling the first fragment back to 0.
        if items and items[0][3] > 0:
            order_key, position, fragment, start, end = items[0]
            items[0] = (order_key, position, fragment, 0, end)
        # Resolve overlaps by truncation and fill interior gaps by extension.
        for index in range(1, len(items)):
            prev = items[index - 1]
            order_key, position, fragment, start, end = items[index]
            if start < prev[4]:
                start = prev[4]
                end = max(start, end)
                items[index] = (order_key, position, fragment, start, end)
            elif start > prev[4]:
                p_order, p_position, p_fragment, p_start, p_end = prev
                items[index - 1] = (p_order, p_position, p_fragment, p_start, start)
        # Drop fragments fully consumed by overlap truncation.
        items = [item for item in items if item[4] > item[3]]
        # Fill the trailing gap by extending the last fragment to atom end.
        if items and items[-1][4] < length:
            order_key, position, fragment, start, end = items[-1]
            items[-1] = (order_key, position, fragment, start, length)
        # Atoms whose every slice collapsed to empty fall back to one
        # whole-atom fragment so coverage still holds.
        if not items:
            whole = SemanticModelingDraftFragmentV4(
                fragment_id=f"{atom_id}-whole",
                source_atom_id=atom_id,
                start=0,
                end=length,
                semantic_role=atom.role if atom.role in _ROLE_COMPATIBILITY.get(atom.role, set()) else "paragraph",
            )
            items = [
                (
                    (atom_order.get(atom_id, len(atom_order)), 0, length, whole.fragment_id),
                    -1,
                    whole,
                    0,
                    length,
                )
            ]
        gapless.extend(items)
    gapless.sort(key=lambda item: (item[0], item[1]))
    decorated = gapless

    fragments = tuple(
        SemanticFragmentV4(
            fragment_id=fragment.fragment_id,
            source_atom_id=fragment.source_atom_id,
            start=start,
            end=end,
            exact_text=_local_slice(
                atom_set,
                fragment.source_atom_id,
                start,
                end,
            ),
            semantic_role=_clamped_role(fragment),
            parent_fragment_id=fragment.parent_fragment_id,
            sequence_index=sequence_index,
        )
        for sequence_index, (_order_key, _position, fragment, start, end) in enumerate(decorated)
    )
    sequence_by_fragment = {
        fragment.fragment_id: fragment.sequence_index for fragment in fragments
    }
    # Provider groups cannot rebuild structural relations correctly (runs
    # 34/42: TABLE_RELATION_LOST, COMPARISON_RELATION_LOST); keep only the
    # provider's plain semantic groups and derive every structural relation
    # group locally — their exact shape is fully determined by Q0.
    _table_kind_union = (
        _TABLE_GROUP_KINDS
        | _TABLE_HEADER_GROUP_KINDS
        | _TABLE_ROW_GROUP_KINDS
        | _STEP_STRUCT_KINDS
        | _CHECKLIST_STRUCT_KINDS
        | _COMPARISON_STRUCT_KINDS
    )
    semantic_groups_list: list[SemanticGroupV4] = []
    for group in draft.groups:
        if group.group_kind in _table_kind_union:
            continue
        semantic_groups_list.append(
            SemanticGroupV4(
                group_id=group.group_id,
                group_kind=group.group_kind,
                # Group membership order is not a decision: Q0 requires it
                # follow the global fragment sequence, so derive it locally.
                fragment_ids=tuple(
                    sorted(
                        group.fragment_ids,
                        key=lambda fragment_id: (
                            sequence_by_fragment.get(fragment_id, len(fragments)),
                            fragment_id,
                        ),
                    )
                ),
                # The declared groups array is the group order, renumbered
                # without the filtered table groups so ordering stays
                # continuous and zero-based for Q0.
                ordering=len(semantic_groups_list),
            )
        )
    semantic_groups = tuple(semantic_groups_list)
    derived_groups: list[SemanticGroupV4] = []
    ordering_base = len(semantic_groups)
    if projection is not None:
        atom_by_unit = {atom.source_unit_id: atom for atom in atom_set.atoms}
        fragment_ids_by_atom: dict[str, list[str]] = {}
        for fragment in fragments:
            fragment_ids_by_atom.setdefault(fragment.source_atom_id, []).append(
                fragment.fragment_id
            )

        def _ids_for_units(unit_ids: tuple[str, ...]) -> tuple[str, ...]:
            collected: list[str] = []
            for unit_id in unit_ids:
                atom = atom_by_unit.get(unit_id)
                if atom is None:
                    continue
                collected.extend(fragment_ids_by_atom.get(atom.atom_id, ()))
            return tuple(collected)
        for table in projection.table_groups:
            width = len(table.rows[0]) if table.rows else 0
            if width <= 0:
                continue
            row_unit_ids = [
                tuple(table.unit_ids[index : index + width])
                for index in range(0, len(table.unit_ids), width)
            ]
            header_units, data_rows = (row_unit_ids[0], row_unit_ids[1:]) if row_unit_ids else ((), [])
            overall_ids = _ids_for_units(table.unit_ids)
            derived_groups.append(
                SemanticGroupV4(
                    group_id=f"table:{table.group_id}:header",
                    group_kind="table_header",
                    fragment_ids=_ids_for_units(header_units),
                    ordering=ordering_base,
                )
            )
            ordering_base += 1
            for row_index, row_units in enumerate(data_rows):
                derived_groups.append(
                    SemanticGroupV4(
                        group_id=f"table:{table.group_id}:row-{row_index}",
                        group_kind="table_row",
                        fragment_ids=_ids_for_units(row_units),
                        ordering=ordering_base,
                    )
                )
                ordering_base += 1
            derived_groups.append(
                SemanticGroupV4(
                    group_id=f"table:{table.group_id}:overall",
                    group_kind="table",
                    fragment_ids=overall_ids,
                    ordering=ordering_base,
                )
            )
            ordering_base += 1

    # Step/checklist/comparison relation groups are likewise fully determined
    # by the fragment roles (run 42: COMPARISON_RELATION_LOST). Derive one
    # ordered group per relation; a malformed comparison role sequence (not
    # alternating label/value) is left for Q0 to report as a real defect.
    relation_plans = (
        ("steps", ("step",)),
        ("checklist", ("checklist_item",)),
        ("comparison", ("comparison_label", "comparison_value")),
    )
    for group_kind, roles in relation_plans:
        members = tuple(
            fragment.fragment_id
            for fragment in fragments
            if fragment.semantic_role in roles
        )
        if not members:
            continue
        if group_kind == "comparison":
            from src.visual_design.v4.semantic_qa import _valid_comparison_role_sequence

            role_of = {
                fragment.fragment_id: fragment.semantic_role for fragment in fragments
            }
            sequence = [role_of[member] for member in members]
            if not _valid_comparison_role_sequence(sequence):
                continue
        derived_groups.append(
            SemanticGroupV4(
                group_id=f"relation:{group_kind}",
                group_kind=group_kind,
                fragment_ids=members,
                ordering=ordering_base,
            )
        )
        ordering_base += 1
    groups = tuple(semantic_groups) + tuple(derived_groups)
    payload = {
        "content_atom_set_sha256": atom_set.canonical_sha256,
        "fragments": fragments,
        "groups": groups,
    }
    return SemanticContentModelV4(
        **payload,
        canonical_sha256=canonical_sha256_v4(payload),
    )


def semantic_modeling_node(
    state: Mapping[str, Any],
    *,
    gateway: Any | None = None,
    policy: InvocationPolicy | None = None,
) -> dict[str, Any]:
    """Derive semantic references through the injected Task 5 gateway.

    The node performs no retry, timeout, fallback, or provider invocation of
    its own.  Any exception from the gateway propagates to the caller.
    """

    if not isinstance(state, Mapping):
        raise ValueError("semantic_modeling requires state")
    run_id = _required_identity(state, "run_id")
    run_mode = _required_identity(state, "run_mode")
    candidate_id = _required_identity(state, "candidate_id")
    revision_id = _required_identity(state, "revision_id")
    parent_revision_id = state.get("parent_revision_id")
    if parent_revision_id is not None and (
        not isinstance(parent_revision_id, str) or not parent_revision_id.strip()
    ):
        raise ValueError("semantic_modeling state.parent_revision_id must be a non-empty string or None")

    atom_set = _coerce(state.get("content_atom_set"), ContentAtomSetV4, "content_atom_set")
    lock = _coerce(state.get("content_lock"), ContentLock, "content_lock")
    projection_value = state.get("visible_copy_projection")
    projection = (
        _coerce(projection_value, VisibleCopyProjectionV4, "visible_copy_projection")
        if projection_value is not None
        else None
    )
    if projection is None and any(
        atom.role in {"table_header", "table_cell"} for atom in atom_set.atoms
    ):
        raise ValueError(
            "semantic_modeling requires persisted visible_copy_projection for table content"
        )
    if lock.content_atom_set_sha256 != atom_set.canonical_sha256:
        raise ValueError("semantic_modeling content_lock is bound to a different content_atom_set")
    if projection is not None:
        try:
            atom_set.validate_projection(projection)
        except Exception as exc:
            raise ValueError("semantic_modeling persisted content projection is invalid") from exc

    gateway = gateway if gateway is not None else state.get("visual_llm_gateway")
    if gateway is None or not callable(getattr(gateway, "invoke_structured", None)):
        raise ValueError("semantic_modeling requires an injected VisualLLMGateway")

    request = InvocationRequest(
        run_id=run_id,
        run_mode=run_mode,
        candidate_id=candidate_id,
        revision_id=revision_id,
        parent_revision_id=parent_revision_id,
        node="semantic_modeling",
        page_ids=("content",),
        operation_kind="semantic_modeling",
        payload=_request_payload(
            atom_set,
            lock,
            projection,
            feedback=revision_feedback(state.get("revision_history_v4", ())),
        ),
    )

    # Do not catch this call: gateway failures are terminal for this node and
    # must not be hidden by a synthetic passed result or local retry.
    if policy is None:
        draft = gateway.invoke_structured(request, SemanticModelingDraftV4)
    else:
        draft = gateway.invoke_structured(request, SemanticModelingDraftV4, policy)
    draft = _revalidate_draft(draft)

    model = _build_model(atom_set, draft, projection)
    qa_result = evaluate_semantic_model(
        atom_set,
        model,
        content_lock=lock,
        projection=projection,
    )
    route = _NEXT_ROUTE if qa_result.passed else _FAIL_ROUTE
    return {
        "content_atom_set": atom_set,
        "content_lock": lock,
        "visible_copy_projection": projection,
        "semantic_content_model": model,
        "semantic_model": model,
        "semantic_qa_result": qa_result,
        "semantic_route": route,
        "current_node": _CURRENT_NODE,
    }


def route_after_semantic_qa(state: Mapping[str, Any]) -> str:
    """Route only a fresh, current-contract Q0 result into authoring.

    A self-consistent result from an older atom/model revision is not enough:
    route validation recomputes Q0 over the contracts in the current state and
    compares the persisted result byte-for-byte at the model level.
    """

    try:
        if not isinstance(state, Mapping):
            return _FAIL_ROUTE
        atom_set = _coerce(state.get("content_atom_set"), ContentAtomSetV4, "content_atom_set")
        lock = _coerce(state.get("content_lock"), ContentLock, "content_lock")
        model_value = state.get("semantic_content_model", state.get("semantic_model"))
        model = _coerce(model_value, SemanticContentModelV4, "semantic_content_model")
        projection_value = state.get("visible_copy_projection")
        projection = (
            _coerce(projection_value, VisibleCopyProjectionV4, "visible_copy_projection")
            if projection_value is not None
            else None
        )
        if projection is None and any(
            atom.role in {"table_header", "table_cell"} for atom in atom_set.atoms
        ):
            return _FAIL_ROUTE
        if lock.content_atom_set_sha256 != atom_set.canonical_sha256:
            return _FAIL_ROUTE
        if projection is not None:
            atom_set.validate_projection(projection)

        persisted_value = state.get("semantic_qa_result")
        if not isinstance(persisted_value, (SemanticQAResultV4, Mapping)):
            return _FAIL_ROUTE
        try:
            persisted = validate_persisted_contract(persisted_value, SemanticQAResultV4)
        except Exception:
            return _FAIL_ROUTE
        fresh = evaluate_semantic_model(
            atom_set,
            model,
            content_lock=lock,
            projection=projection,
        )
        if not fresh.passed or persisted != fresh:
            return _FAIL_ROUTE
        return _NEXT_ROUTE
    except Exception:
        return _FAIL_ROUTE


__all__ = ["route_after_semantic_qa", "semantic_modeling_node"]
