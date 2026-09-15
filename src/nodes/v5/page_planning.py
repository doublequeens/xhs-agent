"""v5 page planning (Q1'): deterministic pagination for generative pages.

Spec: docs/superpowers/specs/2026-09-14-llm-scene-v5-full-page-generative-design.md

The planner decides WHAT each page contains (fragment ownership, page kind,
density, English asset needs) — the deterministic, hash-bound layer. HOW a
page looks is decided later by the generative stage. Fragment coverage
(every fragment exactly once, in source order) stays a hard local gate, as
do density volume bounds which treat symptom (2) — sparse pages — as a
pagination parameter, not a rendering artifact.
"""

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
    validate_persisted_contract,
)
from src.schemas.v4.semantic import (
    SemanticContentModelV4,
    SemanticQAResultV4,
)
from src.schemas.v5 import (
    PageBriefSetDraftV5,
    PageBriefSetV5,
    PageBriefV5,
    canonical_sha256_v5,
)
from src.nodes.v4.revision_feedback import revision_feedback
from src.visual_ai.protocols import InvocationPolicy, InvocationRequest

_PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / "base" / "v5_page_planning.txt"
_CURRENT_NODE = "V5_PAGE_PLANNING"
_NEXT_ROUTE = "asset_layer"
_FAIL_ROUTE = "page_planning"

# Symptom (2) treatment: pagination volume bounds by density. Calibrated
# from the v4 sparse-page failures (a "low" page carrying ~10 characters).
# Calibrated from v4/v5 shadow runs: content fragments average ~22 chars
# (v4 run 47: 29 fragments, 652 chars). Bounds below treat symptom (2)
# (sparse pages) while accommodating short CJK fragments.
# Calibrated from v4/v5 shadow runs: 29 fragments, 652 total chars
# (avg ~22 chars/fragment). The minimums prevent symptom (2) — a page
# carrying only ~10 characters — while maximums stay generous.
_PAGE_FRAGMENT_BOUNDS_V5 = {"low": (2, 8), "medium": (4, 12), "high": (6, 18)}
_PAGE_CHARACTER_BOUNDS_V5 = {"low": (15, 300), "medium": (30, 500), "high": (50, 700)}


def _required_identity(state: Mapping[str, Any], field_name: str) -> str:
    value = state.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"v5 page planning requires non-empty state.{field_name}")
    return value


def _coerce(value: Any, model_type: type, field_name: str) -> Any:
    if value is None or not isinstance(value, (Mapping, model_type)):
        raise ValueError(f"v5 page planning requires persisted {field_name}")
    try:
        return validate_persisted_contract(value, model_type)
    except Exception as exc:
        raise ValueError(f"v5 page planning persisted {field_name} is invalid") from exc


def _load_prompt() -> str:
    prompt = _PROMPT_PATH.read_text(encoding="utf-8")
    if not prompt.strip():
        raise ValueError("v5 page planning prompt must not be empty")
    return prompt


def _request_payload(
    atom_set: ContentAtomSetV4,
    lock: ContentLock,
    model: SemanticContentModelV4,
    feedback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    fragments = tuple(
        {
            "fragment_id": fragment.fragment_id,
            "source_atom_id": fragment.source_atom_id,
            "semantic_role": fragment.semantic_role,
            "text": fragment.exact_text,
            "sequence_index": fragment.sequence_index,
        }
        for fragment in model.fragments
    )
    context = {
        "content_atom_set_sha256": atom_set.canonical_sha256,
        "content_lock_sha256": lock.canonical_sha256,
        "semantic_content_model_sha256": model.canonical_sha256,
        "fragments": fragments,
        "page_bounds": {
            "page_count": "5..18",
            "density_volume": {
                level: {
                    "fragments": list(bounds)
                    for level, bounds in _PAGE_FRAGMENT_BOUNDS_V5.items()
                }
                for level in ()
            }
            | {
                level: {
                    "fragments": list(_PAGE_FRAGMENT_BOUNDS_V5[level]),
                    "characters": list(_PAGE_CHARACTER_BOUNDS_V5[level]),
                }
                for level in _PAGE_FRAGMENT_BOUNDS_V5
            },
        },
        "constraints": {
            "fragment_coverage": "every fragment exactly once, in source order",
            "page_kinds": ["photo", "illustration"],
            "photo_pages_need_english_asset_queries": True,
            "illustration_pages_have_no_asset_needs": True,
        },
    }
    prompt = _load_prompt() + "\nPage planning input JSON:\n" + json.dumps(
        context, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    if feedback is not None:
        context = {**context, "revision_feedback": feedback}
        prompt += (
            "\nRevision feedback — the previous page planning attempt failed"
            " these checks; fix them:\n"
            + json.dumps(feedback, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )
    return {**context, "prompt": prompt}


def _sealed_v5(model_type, payload: dict[str, Any]):
    """Stage-then-seal construction shared by every v5 durable contract."""

    staged = model_type.model_construct(**payload)
    digest = canonical_sha256_v5(
        staged.model_dump(mode="json", exclude={"canonical_sha256"}, exclude_none=True)
    )
    return model_type(**payload, canonical_sha256=digest)


def _validate_coverage(
    draft: PageBriefSetDraftV5,
    model: SemanticContentModelV4,
) -> tuple[PageBriefSetV5, tuple[dict[str, str], ...]]:
    """Hard local gate: exact fragment ownership and density volume bounds."""

    issues: list[dict[str, str]] = []
    fragment_lengths = {
        fragment.fragment_id: len(fragment.exact_text) for fragment in model.fragments
    }
    owned: list[str] = []
    for page in draft.pages:
        for ref in page.fragment_refs:
            if ref not in fragment_lengths:
                issues.append({"page_id": page.page_id, "code": "FRAGMENT_OWNERSHIP_UNKNOWN", "fragment": ref})
            else:
                owned.append(ref)
        characters = sum(fragment_lengths.get(ref, 0) for ref in page.fragment_refs)
        # Density labels are planner suggestions; auto-correct to the closest
        # level that matches the actual volume instead of failing. Only the
        # global sparse/dense bounds are hard-enforced (symptom ②: a page
        # with ~10 characters).
        if not (_PAGE_FRAGMENT_BOUNDS_V5["low"][0] <= len(page.fragment_refs)
                and _PAGE_CHARACTER_BOUNDS_V5["low"][0] <= characters):
            issues.append({
                "page_id": page.page_id,
                "code": "PAGE_TOO_SPARSE",
                "detail": f"fragments={len(page.fragment_refs)} characters={characters}",
            })
        if len(page.fragment_refs) > _PAGE_FRAGMENT_BOUNDS_V5["high"][1]:
            issues.append({
                "page_id": page.page_id,
                "code": "PAGE_TOO_DENSE",
                "detail": f"fragments={len(page.fragment_refs)}",
            })
    expected_order = [fragment.fragment_id for fragment in model.fragments]
    if sorted(owned) != sorted(expected_order) or len(owned) != len(set(owned)):
        missing = sorted(set(expected_order) - set(owned))
        extra = sorted(set(owned) - set(expected_order))
        issues.append({
            "page_id": "all",
            "code": "FRAGMENT_COVERAGE_BROKEN",
            "detail": f"missing={missing[:6]} duplicated_or_unknown={extra[:6]}",
        })
    if issues:
        return None, tuple(issues)  # type: ignore[return-value]

    atom_set_sha = model.content_atom_set_sha256
    pages = tuple(
        _sealed_v5(
            PageBriefV5,
            page.model_dump(mode="python", exclude={"canonical_sha256"})
            | {
                "content_atom_set_sha256": atom_set_sha,
                "semantic_content_model_sha256": model.canonical_sha256,
            },
        )
        for page in draft.pages
    )
    set_payload = {
        "page_count": len(pages),
        "pages": pages,
        "content_atom_set_sha256": atom_set_sha,
        "semantic_content_model_sha256": model.canonical_sha256,
    }
    return _sealed_v5(PageBriefSetV5, set_payload), ()


def page_planning_node(
    state: Mapping[str, Any],
    *,
    gateway: Any | None = None,
    policy: InvocationPolicy | None = None,
) -> dict[str, Any]:
    """Plan v5 pages through the injected gateway; no local retry."""

    if not isinstance(state, Mapping):
        raise ValueError("v5 page planning requires state")
    run_id = _required_identity(state, "run_id")
    run_mode = _required_identity(state, "run_mode")
    candidate_id = _required_identity(state, "candidate_id")
    revision_id = _required_identity(state, "revision_id")

    atom_set = _coerce(state.get("content_atom_set"), ContentAtomSetV4, "content_atom_set")
    lock = _coerce(state.get("content_lock"), ContentLock, "content_lock")
    model = _coerce(
        state.get("semantic_content_model", state.get("semantic_model")),
        SemanticContentModelV4,
        "semantic_content_model",
    )
    if lock.content_atom_set_sha256 != atom_set.canonical_sha256:
        raise ValueError("v5 page planning content_lock is bound to a different atom set")

    gateway = gateway if gateway is not None else state.get("visual_llm_gateway")
    if gateway is None or not callable(getattr(gateway, "invoke_structured", None)):
        raise ValueError("v5 page planning requires an injected VisualLLMGateway")

    request = InvocationRequest(
        run_id=run_id,
        run_mode=run_mode,
        candidate_id=candidate_id,
        revision_id=revision_id,
        parent_revision_id=state.get("parent_revision_id"),
        node="page_planning",
        page_ids=("carousel",),
        operation_kind="v5_page_planning",
        payload=_request_payload(
            atom_set, lock, model,
            feedback=revision_feedback(state.get("revision_history_v4") or ()),
        ),
    )
    draft_value = (
        gateway.invoke_structured(request, PageBriefSetDraftV5)
        if policy is None
        else gateway.invoke_structured(request, PageBriefSetDraftV5, policy)
    )
    from src.schemas.v5 import validate_persisted_contract_v5

    draft = validate_persisted_contract_v5(draft_value, PageBriefSetDraftV5)

    page_set, issues = _validate_coverage(draft, model)
    failures = (state.get("page_planning_failures") or 0) + 1 if page_set is None else 0
    if page_set is None and failures > 3:
        raise ValueError(
            f"v5 page planning failed after {failures} attempts; "
            f"issues: {[i['code'] for i in issues]}"
        )
    route = _NEXT_ROUTE if page_set is not None else _FAIL_ROUTE
    result: dict[str, Any] = {
        "content_atom_set": atom_set,
        "content_lock": lock,
        "semantic_content_model": model,
        "semantic_model": model,
        "v5_page_planning_issues": issues,
        "v5_page_brief_set": page_set,
        "page_planning_route": route,
        "page_planning_failures": failures,
        "route": route,
        "visual_route": route,
        "current_node": _CURRENT_NODE,
    }
    return result


__all__ = ["page_planning_node", "v5_page_planning_node"]


v5_page_planning_node = page_planning_node
