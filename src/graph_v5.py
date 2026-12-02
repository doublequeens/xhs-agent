"""llm_scene_v5 workflow: full-page generative visual production.

Spec: docs/superpowers/specs/2026-09-14-llm-scene-v5-full-page-generative-design.md
Plan: docs/superpowers/plans/2026-09-14-llm-scene-v5-full-page-generative.md

Chain after the shared content stage::

  content_atomizer -> content_lock_builder -> semantic_modeling (Q0, shared)
    -> page_planning (Q1', deterministic pagination) -> asset_layer
    (English retrieval + multimodal relevance gate, photo pages)
    -> page_generator (per-page generative render with rolling coherence)
    -> post_qa (Q2': verbatim readback gate + repaint ladder)
    -> visual_critic (Q4) -> review_workspace_builder -> human_review
    -> final_policy_guard -> content_writer

v4 stays untouched as the production path until the v5 shadow comparison
is accepted; both run side by side under separate workflow versions.
"""

from __future__ import annotations

import os
from typing import Any, Literal

from langgraph.graph import END, StateGraph

from src.editorial_carousel.graph_common import add_content_chain
from src.schemas.v4.agent_state import AgentStateV4
from src.visual_runtime.checkpointing import DEFAULT_CHECKPOINT_PATH, _create_checkpointer

from src.nodes.v4 import content as v4content
from src.nodes.v4 import semantic as v4semantic
from src.nodes.v4 import critic as v4critic
from src.nodes.v4 import human_review as v4human_review
from src.nodes.v4 import final_guard as v4final_guard
from src.graph_v4 import _review_workspace_builder_node
from src.nodes.v5 import page_planning as v5planning
from src.nodes.v5 import asset_layer as v5assets
from src.nodes.v5 import page_generator as v5generator
from src.nodes.v5 import post_qa as v5postqa


def _gateway_node(node_fn, *, gateway: Any | None = None):
    def wrapped(state):
        effective = gateway
        if effective is None:
            effective = state.get("visual_llm_gateway")
        if effective is None:
            from src.graph_v4 import _get_v4_gateway

            effective = _get_v4_gateway()
        from src.visual_ai.protocols import InvocationPolicy

        v5_policy = InvocationPolicy(
            deadline_seconds=300.0,
            candidate_attempt_ceiling=100,
        )
        if hasattr(node_fn, '__code__') and 'policy' in node_fn.__code__.co_varnames:
            return node_fn(state, gateway=effective, policy=v5_policy)
        return node_fn(state, gateway=effective)

    wrapped.__name__ = getattr(node_fn, "__name__", "v5_gateway_node")
    return wrapped


def _asset_layer_node_with_providers(node_fn):
    """Bind the production search provider lazily, as the v4 graph does."""

    cached: dict[str, Any] = {}

    def _action(state):
        if "provider" not in cached:
            from src.asset_resolver.providers import PexelsProvider

            pexels_key = os.environ.get("PEXELS_API_KEY")
            cached["provider"] = PexelsProvider(pexels_key) if pexels_key else None
        if cached["provider"] is None:
            # No provider configured: every photo need downgrades locally,
            # the chain stays runnable (illustration-only carousel).
            cached["provider"] = _NoSearchProvider()
        from src.nodes.v5.asset_layer import RelevanceGate, asset_layer_node

        return asset_layer_node(
            state,
            search_provider=cached["provider"],
            relevance_gate=cached.get("gate") or _GatewayRelevanceGate(),
        )

    return _action


class _NoSearchProvider:
    def search(self, directive):
        return []

    def record_download(self, candidate):
        return None

    def download(self, candidate):
        raise RuntimeError("no search provider configured")


class _GatewayRelevanceGate(v5assets.RelevanceGate):
    """Multimodal relevance scoring through the shared gateway (text seam)."""

    def __init__(self, gateway: Any | None = None) -> None:
        self._gateway = gateway

    def score(self, query, fragment_text: str, image_bytes: bytes) -> float:
        gateway = self._gateway
        if gateway is None:
            from src.graph_v4 import _get_v4_gateway

            gateway = _get_v4_gateway()
        from src.visual_ai.protocols import InvocationRequest

        request = InvocationRequest(
            run_id=f"relevance-{query.need_id}",
            run_mode="shadow",
            candidate_id="relevance",
            revision_id="relevance",
            node="asset_layer",
            page_ids=("carousel",),
            operation_kind="v5_relevance_gate",
            payload={
                "prompt": (
                    "Rate how relevant the attached photo is to this page's text"
                    " for the query below. Reply with JSON {\"score\": 0.0-1.0}.\n"
                    f"Query: {query.english_query}\nPage text: {fragment_text[:400]}"
                ),
                "response_schema": {
                    "type": "object",
                    "properties": {"score": {"type": "number"}},
                    "required": ["score"],
                    "additionalProperties": False,
                },
            },
            image_inputs=(image_bytes,),
        )
        result = gateway.invoke_structured(request)
        try:
            value = float(result.score)  # type: ignore[attr-defined]
        except AttributeError:
            payload = result.model_dump() if hasattr(result, "model_dump") else dict(result)
            value = float(payload.get("score", 0.0))
        return max(0.0, min(1.0, value))


def create_graph_v5(
    checkpointer=None,
    checkpoint_path=DEFAULT_CHECKPOINT_PATH,
    *,
    entry_point: Literal["domain_router", "content_atomizer"] = "domain_router",
    gateway: Any | None = None,
    readback_fn: Any | None = None,
    repainter: Any | None = None,
):
    """Build the ``llm_scene_v5`` workflow.

    ``readback_fn``/``repainter`` are seams for tests and the future
    Chromium paint-only repainter; production defaults wire the gateway
    readback and a no-op repainter until the painter lands.
    """

    if entry_point not in {"domain_router", "content_atomizer"}:
        raise ValueError(f"unsupported v5 graph entry point: {entry_point}")
    builder = StateGraph(AgentStateV4)
    add_content_chain(builder, set_entry_point=entry_point == "domain_router")

    builder.add_node("content_atomizer", v4content.content_atomizer_node)
    builder.add_node("content_lock_builder", v4content.content_lock_builder_node)
    builder.add_node(
        "semantic_modeling",
        _gateway_node(v4semantic.semantic_modeling_node, gateway=gateway),
    )
    builder.add_node("page_planning", _gateway_node(v5planning.page_planning_node, gateway=gateway))
    builder.add_node("asset_layer", _asset_layer_node_with_providers(v5assets.asset_layer_node))
    builder.add_node("page_generator", _gateway_node(v5generator.page_generator_node, gateway=gateway))

    from src.nodes.v5.text_correction import correct_page_text

    class _GeminiCorrector:
        """Adapter: the post_qa repainter seam backed by Gemini text editing."""

        def repaint(self, png_bytes, regions, texts):
            from src.graph_v4 import _get_v4_gateway

            effective = gateway or _post_qa_state.get("visual_llm_gateway")
            if effective is None:
                effective = _get_v4_gateway()
            identity = {
                "run_id": _post_qa_state.get("run_id", "run"),
                "run_mode": _post_qa_state.get("run_mode", "shadow"),
                "candidate_id": _post_qa_state.get("candidate_id", "c"),
                "revision_id": _post_qa_state.get("revision_id", "r"),
            }
            return correct_page_text(
                gateway=effective,
                request_identity=identity,
                page_id=_post_qa_state.get("_current_page_id", "page"),
                png_bytes=png_bytes,
                regions=regions,
                texts=texts,
            )

    _post_qa_state: dict = {}

    def _post_qa_action(state):
        _post_qa_state.clear()
        _post_qa_state.update(state)
        readback = readback_fn or _gateway_readback(gateway)
        corrector = repainter if repainter is not None else _GeminiCorrector()

        # v5 needs more attempts: 5-18 pages × (1 generate + 1 readback +
        # 1 correction) + planning retries. The default 14 is too tight.
        from src.visual_ai.protocols import InvocationPolicy

        v5_policy = InvocationPolicy(
            deadline_seconds=300.0,
            max_attempts=3,
            max_schema_repairs=2,
            candidate_attempt_ceiling=100,
        )
        return v5postqa.post_qa_node(state, readback_fn=readback, repainter=corrector)

    _post_qa_action.__name__ = "v5_post_qa"
    builder.add_node("post_qa", _post_qa_action)

    builder.add_edge("assembler", "content_atomizer")
    builder.add_edge("content_atomizer", "content_lock_builder")
    builder.add_edge("content_lock_builder", "semantic_modeling")
    builder.add_edge("semantic_modeling", "page_planning")

    def route_after_page_planning(state):
        failures = state.get("page_planning_failures") or 0
        if failures > 3:
            raise ValueError(f"v5 page planning exceeded 3 failures (actual: {failures})")
        route = state.get("page_planning_route") or state.get("route")
        return route if route in ("asset_layer", "page_planning") else "page_planning"

    builder.add_conditional_edges("page_planning", route_after_page_planning, {"asset_layer": "asset_layer", "page_planning": "page_planning"})
    builder.add_edge("asset_layer", "page_generator")

    def route_after_generator(state):
        route = state.get("page_generator_route") or state.get("route")
        return route if route in ("post_qa", "page_generator") else "page_generator"

    builder.add_conditional_edges("page_generator", route_after_generator, {"post_qa": "post_qa", "page_generator": "page_generator"})
    # TODO(v5): implement v5 review workspace that works with generative
    # outputs. The v4 workspace needs v4 contracts (ArtifactPaths etc.).
    from src.nodes.v5 import critic as v5critic

    builder.add_node("visual_critic", _gateway_node(v5critic.aesthetic_critic_node_v5, gateway=gateway))
    builder.add_edge("post_qa", "visual_critic")

    from src.nodes.v5 import review as v5review

    builder.add_node("review_workspace", v5review.review_workspace_and_attestation_node)
    builder.add_edge("visual_critic", "review_workspace")
    builder.add_edge("review_workspace", END)
    # TODO(v5): implement a v5 aesthetic critic that works with generative
    # outputs (GenerationEvidenceV5 + PostGenerationQAResultV5) instead of
    # the v4 render_manifest chain. The v4 critic is incompatible.
    # builder.add_node("visual_critic", _gateway_node(v4critic.aesthetic_critic_node, gateway=gateway))
    # builder.add_edge("post_qa", "visual_critic")
    # builder.add_edge("visual_critic", "review_workspace_builder")
    builder.set_entry_point("domain_router" if entry_point == "domain_router" else "content_atomizer")

    if checkpointer is None:
        checkpointer = _create_checkpointer(checkpoint_path)
    return builder.compile(checkpointer=checkpointer)


def _gateway_readback(gateway: Any | None):
    def readback(page, png_bytes: bytes):
        effective = gateway
        if effective is None:
            from src.graph_v4 import _get_v4_gateway

            effective = _get_v4_gateway()
        from src.nodes.v5.post_qa import ReadbackReportV5
        from src.visual_ai.protocols import InvocationRequest

        request = InvocationRequest(
            run_id=f"readback-{page.page_id}",
            run_mode="shadow",
            candidate_id="readback",
            revision_id="readback",
            node="post_qa",
            page_ids=(page.page_id,),
            operation_kind="v5_post_qa_readback",
            payload={
                "prompt": (
                    "Read back every text block in this page image. For each block"
                    " reply with its fragment_ref, the exact text you see, and its"
                    " pixel region {x, y, width, height}.\n"
                    "Expected fragment_refs: " + ", ".join(page.fragment_refs)
                ),
            },
            image_inputs=(png_bytes,),
        )
        from pydantic import BaseModel

        class _ReadbackBlock(BaseModel):
            fragment_ref: str
            text: str
            region: dict

        class _ReadbackResponse(BaseModel):
            blocks: list[_ReadbackBlock]

        result = effective.invoke_structured(request, _ReadbackResponse)
        payload = result.model_dump() if hasattr(result, "model_dump") else dict(result)
        blocks = payload.get("blocks") or payload.get("read_blocks") or ()
        return ReadbackReportV5(page_id=page.page_id, read_blocks=tuple(blocks))

    return readback


__all__ = ["create_graph_v5"]
