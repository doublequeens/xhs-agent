"""The isolated ``llm_scene_v4`` LangGraph workflow.

Content production is shared verbatim with the frozen v3 graph through
``graph_common``; the visual chain is v4-only:

    assembler -> content_atomizer -> content_lock_builder
      -> semantic_modeling --Q0--> visual_authoring --Q1--> asset_resolver
      -> composition_planning -> layout_compiler -> design_plan_qa --Q2-->
      generic_scene_renderer -> render_qa --Q3--> visual_critic --Q4-->
      review_workspace_builder -> human_review --verified decision-->
      final_policy_guard --run mode--> content_writer | shadow_artifact_writer

Typed revision routing (Task 14) owns every repair re-entry: hard-QA and
aesthetic failures route to ``revision``, which derives the target layer and
re-enters the producing node.  Every layer gets TWO repair rounds per
fingerprint; the third occurrence of one fingerprint raises
``VisualExecutionInterrupted`` (candidate exhaustion) — budgets are durable in
checkpointed state and are never reset on resume for v4.

Node functions are resolved through package attributes at build time so
integration tests may monkeypatch any node before ``create_graph_v4``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any, Literal

from langgraph.graph import END, StateGraph

from src.editorial_carousel.graph_common import add_content_chain
from src.evaluation.v4_campaign import (
    CampaignCaseV4,
    _regular_file_below,
    _sha256_bytes,
    _validate_source_contract,
)
from src.schemas.v4.agent_state import AgentStateV4
from src.schemas.v4.revision import VisualExecutionInterrupted
from src.visual_runtime.checkpointing import DEFAULT_CHECKPOINT_PATH, _create_checkpointer

from src.nodes.v4 import assets as v4assets
from src.nodes.v4 import authoring as v4authoring
from src.nodes.v4 import composition as v4composition
from src.nodes.v4 import content as v4content
from src.nodes.v4 import content_writer as v4content_writer
from src.nodes.v4 import critic as v4critic
from src.nodes.v4 import design_qa as v4design_qa
from src.nodes.v4 import final_guard as v4final_guard
from src.nodes.v4 import human_review as v4human_review
from src.nodes.v4 import copy_review as v4copy_review
from src.nodes.v4 import copy_reviser as v4copy_reviser
from src.nodes.v4 import manual_candidate as v4manual_candidate
from src.nodes.v4 import layout as v4layout
from src.nodes.v4 import render as v4render
from src.nodes.v4 import revision as v4revision
from src.nodes.v4 import shadow_writer as v4shadow_writer
from src.nodes.v4 import semantic as v4semantic
from src.nodes.v4 import shadow_writer as v4shadow

_V4_GATEWAY: Any = None


def _get_v4_gateway() -> Any:
    """Build the process-wide v4 gateway lazily (first visual node only)."""

    global _V4_GATEWAY
    if _V4_GATEWAY is None:
        from src.visual_ai.factory import get_v4_gateway

        _V4_GATEWAY = get_v4_gateway()
    return _V4_GATEWAY


def _asset_resolver_node_with_providers(node_fn):
    """Bind the production asset providers lazily, as the v3 graph does.

    Pexels supplies licensed search when ``PEXELS_API_KEY`` is set; the
    Gemini image provider supplies generation. Unconfigured providers stay
    ``None`` and the resolver fails loudly only when a directive actually
    needs them (run 47 restart: required directives aborted because the v4
    graph wired no providers at all).
    """

    cached: dict[str, object] = {}

    def _action(state):
        if not cached:
            from src.asset_resolver.providers import PexelsProvider
            from src.visual_ai import get_image_generation_provider

            pexels_key = os.environ.get("PEXELS_API_KEY")
            cached["search"] = PexelsProvider(pexels_key) if pexels_key else None
            cached["generation"] = get_image_generation_provider()
        return node_fn(
            state,
            search_provider=cached["search"],
            generation_provider=cached["generation"],
        )

    return _action


def _gateway_node(node_fn, *, gateway: Any | None = None):
    """Bind a visual node to one injected gateway or the lazy default factory."""

    def wrapped(state):
        return node_fn(state, gateway=_get_v4_gateway() if gateway is None else gateway)

    wrapped.__name__ = getattr(node_fn, "__name__", "v4_gateway_node")
    return wrapped


def _review_workspace_builder_node(state: Mapping[str, Any]) -> dict[str, Any]:
    """Build the Task 16A review workspace at the review boundary.

    LangGraph persists every channel value through its msgpack serializer,
    which rebuilds pydantic contracts with ``model_construct`` (validators
    skipped, nested models left as raw dicts).  The review boundary requires
    exact, fully validated contracts, so every source contract is first
    revalidated through the same canonical-JSON seam the 16B checkpoint
    loader uses, the canonical instances are written back to state, and only
    then is the workspace built and its external reference persisted —
    before the Human Review interrupt, so interrupt state, checkpoint and
    the local review CLI all agree on the authorization material.
    """

    from src.review.v4_checkpoint import (
        _CONTRACT_CHANNELS,
        _channel,
        _rehydrate_paths,
        _rehydrate_previous_workspace,
        _revalidated,
    )
    from src.review.v4_workspace import (
        ReviewWorkspaceInputsV4,
        build_review_workspace,
    )

    fields: dict[str, Any] = {
        "artifact_paths": _rehydrate_paths(
            _channel(state, "artifact_paths", "asset_transaction_paths")
        )
    }
    patch: dict[str, Any] = {}
    for name, aliases, contract_type, required in _CONTRACT_CHANNELS:
        raw = _channel(state, *aliases)
        if raw is None:
            if required:
                raise ValueError(
                    f"v4 review workspace builder lacks the {aliases[0]} contract"
                )
            fields[name] = None
            continue
        fields[name] = _revalidated(raw, contract_type, aliases[0])
        patch[aliases[0]] = fields[name]
    previous = _channel(
        state, "previous_review_workspace_v4", "previous_review_workspace"
    )
    fields["previous_review_workspace"] = (
        None if previous is None else _rehydrate_previous_workspace(previous)
    )
    patch["artifact_paths"] = fields["artifact_paths"]
    inputs = ReviewWorkspaceInputsV4(**fields)
    workspace = build_review_workspace(inputs)
    patch.update(
        {
            "review_workspace": workspace,
            "review_workspace_v4": workspace,
            "review_workspace_reference": workspace.reference,
            "review_workspace_reference_v4": workspace.reference,
            "current_node": "V4_REVIEW_WORKSPACE_BUILDER",
        }
    )
    return patch


def route_after_asset_resolver_v4(state: Mapping[str, Any]) -> str:
    route = state.get("asset_resolver_route") if isinstance(state, Mapping) else None
    if route not in {"composition_planning", "visual_authoring"}:
        raise ValueError("v4 asset resolver route is missing or invalid")
    return route


def route_after_composition_v4(state: Mapping[str, Any]) -> str:
    route = state.get("route") if isinstance(state, Mapping) else None
    if route == "revision":
        return "revision"
    if route == "layout_compiler":
        return "layout_compiler"
    raise ValueError("v4 composition route is missing or invalid")


def route_after_design_qa_v4(state: Mapping[str, Any]) -> str:
    route = state.get("route") if isinstance(state, Mapping) else None
    if route == "render":
        return "generic_scene_renderer"
    if route == "design_reviser":
        return "revision"
    raise ValueError("v4 design QA route is missing or invalid")


_REVISION_REENTRY = {
    "semantic_reviser": "semantic_modeling",
    "authoring_reviser": "visual_authoring",
    "asset_resolver": "asset_resolver",
    "composition_reviser": "composition_planning",
    "layout_reviser": "layout_compiler",
    "render": "generic_scene_renderer",
    "visual_critic": "visual_critic",
    "review_workspace_builder": "review_workspace_builder",
}


def _route_after_terminal_review_v4(state: Mapping[str, Any]) -> str:
    route = v4human_review.route_after_human_review_v4(state)
    if state.get("manual_candidate_requested_v4") is True and route == "revision":
        return "manual_candidate"
    return route


def route_after_revision_v4(state: Mapping[str, Any]) -> str:
    route = state.get("revision_route") if isinstance(state, Mapping) else None
    if route not in _REVISION_REENTRY:
        raise ValueError("v4 revision route is missing or invalid")
    return route


def _revision_node_with_aesthetic_exhaustion(node_fn, *, gateway):
    """Q4 exhaustion routes to Human Review instead of aborting the run.

    The typed revision ladder is a hard gate for Q0-Q3 failures, but per the
    v4 contract an exhausted Q4 budget carries ``visual_needs_attention``
    into the (already mandatory) Human Review instead of interrupting: a
    human may then explicitly override the aesthetic verdict.
    """

    def _action(state, gateway=None):
        try:
            return node_fn(state, gateway=gateway) if gateway is not None else node_fn(state)
        except VisualExecutionInterrupted as exc:
            if state.get("review_status") in {"revision_requested", "asset_replacement_requested"} and state.get("human_review_route_context_v4") is not None:
                raise
            if exc.failure_node != "V4_VISUAL_CRITIC":
                raise
            critique = state.get("visual_critique_v4") or state.get("visual_critique")
            if critique is None:
                raise
            return {
                "review_status": "visual_needs_attention",
                "review_feedback": (
                    "Q4 审美评估预算耗尽（visual_needs_attention），需人工复核"
                ),
                "current_node": "V4_REVISION",
                "route": "review_workspace_builder",
                "visual_route": "review_workspace_builder",
                "revision_route": "review_workspace_builder",
            }

    wrapped = _action
    wrapped.__name__ = "v4_revision_node"
    return wrapped


def route_after_final_guard_v4(state: Mapping[str, Any]) -> str:
    run_mode = state.get("run_mode") if isinstance(state, Mapping) else None
    if run_mode == "shadow":
        return "shadow_artifact_writer"
    if run_mode == "production":
        return "content_writer"
    raise ValueError("v4 final guard route requires an exact run mode")


def _read_verified_source_contract(case: CampaignCaseV4) -> dict[str, Any]:
    """Load one path-safe, hash-bound campaign source at the v4 boundary."""

    case.validate_integrity()
    _, source_bytes = _regular_file_below(
        case.source_contract_path,
        root=case.baseline_bundle_path,
        label="source contract",
    )
    if _sha256_bytes(source_bytes) != case.source_contract_sha256:
        raise ValueError("source contract sha256 does not match campaign case")
    _validate_source_contract(case, source_bytes)
    return json.loads(source_bytes.decode("utf-8"))


def build_campaign_initial_state(
    case: CampaignCaseV4, *, thread_id: str
) -> dict[str, Any]:
    """Seed a v4-only shadow run from a verified, frozen campaign source."""

    package = _read_verified_source_contract(case)
    return {
        "run_id": thread_id,
        "workflow_version": "llm_scene_v4",
        "run_mode": "shadow",
        "source_run_id": case.case_id,
        "candidate_id": "candidate-1",
        "revision_id": "revision-1",
        "revision": 1,
        "publish_package": package,
        "current_node": None,
    }


def create_graph_v4(
    checkpointer=None,
    checkpoint_path=DEFAULT_CHECKPOINT_PATH,
    *,
    entry_point: Literal["domain_router", "content_atomizer"] = "domain_router",
    gateway: Any | None = None,
    shadow_root=None,
):
    """Build the ``llm_scene_v4`` workflow with v4-only visual routing."""

    if entry_point not in {"domain_router", "content_atomizer"}:
        raise ValueError(f"unsupported v4 graph entry point: {entry_point}")
    builder = StateGraph(AgentStateV4)
    # Shared content chain (domain routing through assembler), identical to v3.
    add_content_chain(builder, set_entry_point=entry_point == "domain_router", input_schema=AgentStateV4)

    # --- v4 visual production nodes ---
    builder.add_node("content_atomizer", v4content.content_atomizer_node)
    builder.add_node("copy_review", v4copy_review.copy_review_node)
    builder.add_node("copy_reviser", v4copy_reviser.copy_reviser_node)
    builder.add_node("manual_candidate", v4manual_candidate.manual_candidate_node)
    builder.add_node("content_lock_builder", v4content.content_lock_builder_node)
    builder.add_node(
        "semantic_modeling",
        _gateway_node(v4semantic.semantic_modeling_node, gateway=gateway),
    )
    builder.add_node(
        "visual_authoring",
        _gateway_node(v4authoring.visual_authoring_node, gateway=gateway),
    )
    builder.add_node(
        "asset_resolver", _asset_resolver_node_with_providers(v4assets.asset_resolver_node)
    )
    builder.add_node(
        "composition_planning", v4composition.composition_planning_node
    )
    builder.add_node("layout_compiler", v4layout.layout_node)
    builder.add_node("design_plan_qa", v4design_qa.design_qa_node)
    builder.add_node("generic_scene_renderer", v4render.render_node)
    builder.add_node("render_qa", v4render.render_qa_node)
    builder.add_node(
        "visual_critic", _gateway_node(v4critic.aesthetic_critic_node, gateway=gateway)
    )
    builder.add_node("review_workspace_builder", _review_workspace_builder_node)
    builder.add_node("human_review", v4human_review.human_review_node)
    builder.add_node("final_policy_guard", v4final_guard.final_policy_guard_v4_node)
    builder.add_node(
        "revision",
        _gateway_node(
            _revision_node_with_aesthetic_exhaustion(v4revision.revision_node, gateway=gateway),
            gateway=gateway,
        ),
    )
    # Terminal writers: production persists through the v4 memory adapter;
    # shadow writes an isolated evaluation bundle and never reaches it.
    # Resolve the module attribute at graph-build time so callers can inject a
    # bounded writer in tests without changing production routing.
    builder.add_node("content_writer", v4content_writer.content_writer_v4_node)
    if shadow_root is None:
        builder.add_node("shadow_artifact_writer", v4shadow_writer.shadow_writer_node)
    else:
        def shadow_writer(state):
            return v4shadow_writer.shadow_writer_node(state, shadow_root=shadow_root)

        builder.add_node("shadow_artifact_writer", shadow_writer)

    if entry_point == "content_atomizer":
        builder.set_entry_point("content_atomizer")

    # --- v4 visual production chain ---
    builder.add_conditional_edges(
        "assembler", lambda state: "content_atomizer" if state.get("run_mode") == "shadow" else "copy_review",
        {"copy_review": "copy_review", "content_atomizer": "content_atomizer"},
    )
    builder.add_conditional_edges(
        "copy_review", lambda state: state["copy_review_route_v4"],
        {"content_atomizer": "content_atomizer", "copy_reviser": "copy_reviser"},
    )
    builder.add_edge("copy_reviser", "r2_compliance")
    builder.add_edge("content_atomizer", "content_lock_builder")
    builder.add_edge("content_lock_builder", "semantic_modeling")
    builder.add_conditional_edges(
        "semantic_modeling",
        v4semantic.route_after_semantic_qa,
        {"visual_authoring": "visual_authoring", "semantic_modeling": "revision"},
    )
    builder.add_conditional_edges(
        "visual_authoring",
        v4authoring.route_after_authoring_qa,
        {"asset_resolver": "asset_resolver", "visual_authoring": "revision"},
    )
    builder.add_conditional_edges(
        "asset_resolver",
        route_after_asset_resolver_v4,
        {
            "composition_planning": "composition_planning",
            "visual_authoring": "visual_authoring",
        },
    )
    builder.add_conditional_edges(
        "composition_planning",
        route_after_composition_v4,
        {"layout_compiler": "layout_compiler", "revision": "revision"},
    )
    builder.add_edge("layout_compiler", "design_plan_qa")
    builder.add_conditional_edges(
        "design_plan_qa",
        route_after_design_qa_v4,
        {
            "generic_scene_renderer": "generic_scene_renderer",
            "revision": "revision",
        },
    )
    builder.add_edge("generic_scene_renderer", "render_qa")
    builder.add_conditional_edges(
        "render_qa",
        v4render.route_after_render_qa,
        {"visual_critic": "visual_critic", "design_reviser": "revision"},
    )
    builder.add_conditional_edges(
        "visual_critic",
        v4critic.route_after_aesthetic_critic,
        {"human_review": "review_workspace_builder", "revision": "revision"},
    )
    builder.add_edge("review_workspace_builder", "human_review")
    builder.add_conditional_edges(
        "human_review",
        _route_after_terminal_review_v4,
        {
            "manual_candidate": "manual_candidate",
            "final_policy_guard": "final_policy_guard",
            "revision": "revision",
            "asset_resolver": "revision",
            "r2_compliance": "r2_compliance",
        },
    )
    builder.add_edge("manual_candidate", "visual_authoring")
    builder.add_conditional_edges(
        "revision",
        route_after_revision_v4,
        {route: node for route, node in _REVISION_REENTRY.items()},
    )
    builder.add_conditional_edges(
        "final_policy_guard",
        route_after_final_guard_v4,
        {
            "content_writer": "content_writer",
            "shadow_artifact_writer": "shadow_artifact_writer",
        },
    )
    builder.add_edge("content_writer", END)
    builder.add_edge("shadow_artifact_writer", END)

    if checkpointer is None:
        checkpointer = _create_checkpointer(checkpoint_path)
    return builder.compile(checkpointer=checkpointer)


__all__ = [
    "VisualExecutionInterrupted",
    "build_campaign_initial_state",
    "create_graph_v4",
    "route_after_asset_resolver_v4",
    "route_after_design_qa_v4",
    "route_after_final_guard_v4",
    "route_after_revision_v4",
]
