"""v5 aesthetic critic: Q4 for the generative chain.

Evaluates the post-QA' verified pages through the same multimodal
aesthetic evaluator the v4 chain uses, but sources the page images from
the v5 generation output (state-held PNGs) instead of the v4 render
manifest. Routes to review on pass, revision on failure — same contract
semantics as v4's route_after_aesthetic_critic.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from src.schemas.v5 import PageBriefSetV5, PostGenerationQAResultV5, validate_persisted_contract_v5

_CURRENT_NODE = "V5_VISUAL_CRITIC"
_NEXT_ROUTE = "review_workspace_builder"
_FAIL_ROUTE = "revision"


def aesthetic_critic_node_v5(
    state: Mapping[str, Any],
    *,
    gateway: Any | None = None,
    policy: Any | None = None,
) -> dict[str, Any]:
    """Evaluate verified v5 pages, then choose review/revision."""

    if not isinstance(state, Mapping):
        raise ValueError("v5 aesthetic critic requires state mapping")
    gateway = gateway if gateway is not None else state.get("visual_llm_gateway")
    if gateway is None or not callable(getattr(gateway, "evaluate_images", None)):
        raise ValueError("v5 aesthetic critic requires an injected VisualLLMGateway")

    page_set = validate_persisted_contract_v5(state.get("v5_page_brief_set"), PageBriefSetV5)
    qa = validate_persisted_contract_v5(state.get("v5_post_qa_result"), PostGenerationQAResultV5)
    if not qa.passed:
        raise ValueError("v5 aesthetic critic requires a passed post-generation QA result")
    pages_png: Mapping[str, bytes] = state.get("v5_page_pngs") or {}
    if set(pages_png.keys()) != {p.page_id for p in page_set.pages}:
        raise ValueError("v5 aesthetic critic page PNGs do not match the page brief set")

    from src.visual_ai.aesthetic_evaluator import evaluate_aesthetics

    run_id = state["run_id"]
    run_mode = state["run_mode"]
    candidate_id = state["candidate_id"]
    revision_id = state["revision_id"]

    images = tuple(pages_png[page.page_id] for page in page_set.pages)
    critique = evaluate_aesthetics(
        gateway=gateway,
        run_id=run_id,
        run_mode=run_mode,
        candidate_id=candidate_id,
        revision_id=revision_id,
        parent_revision_id=state.get("parent_revision_id"),
        page_ids=tuple(page.page_id for page in page_set.pages),
        page_roles=tuple(page.narrative_role for page in page_set.pages),
        page_duties=tuple(page.page_kind for page in page_set.pages),
        image_bytes=images,
        image_mime_types=("image/png",) * len(images),
        render_manifest_sha256=qa.canonical_sha256,
        render_qa_result_sha256=qa.canonical_sha256,
        page_brief_set_sha256=page_set.canonical_sha256,
        semantic_content_model_sha256=page_set.semantic_content_model_sha256,
        author_model_identity=None,
        evaluator_model_identity=None,
        policy=policy,
    )
    route = _NEXT_ROUTE if critique.passed else _FAIL_ROUTE
    return {
        "visual_critique": critique,
        "visual_critique_v4": critique,
        "v5_critic_route": route,
        "route": route,
        "visual_route": route,
        "current_node": _CURRENT_NODE,
    }


def route_after_aesthetic_critic_v5(state: Mapping[str, Any]) -> str:
    """Route on the exact critique contract."""

    critique = state.get("visual_critique_v4", state.get("visual_critique")) if isinstance(state, Mapping) else None
    if critique is None:
        return _FAIL_ROUTE
    try:
        critique.validate_integrity()
    except Exception:
        return _FAIL_ROUTE
    return _NEXT_ROUTE if critique.passed else _FAIL_ROUTE


__all__ = ["aesthetic_critic_node_v5", "route_after_aesthetic_critic_v5"]
