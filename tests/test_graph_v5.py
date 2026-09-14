"""graph_v5 structure tests — node set and edge wiring (offline)."""

from __future__ import annotations

import os
import tempfile

from src.graph_v5 import create_graph_v5
from src.visual_runtime.checkpointing import _create_checkpointer


def _build():
    with tempfile.TemporaryDirectory() as d:
        checkpointer = _create_checkpointer(os.path.join(d, "cp.sqlite"))
        return create_graph_v5(checkpointer=checkpointer)


def test_v5_graph_registers_generative_chain_nodes():
    graph = _build()
    nodes = set(graph.get_graph().nodes)
    for expected in (
        "content_atomizer",
        "content_lock_builder",
        "semantic_modeling",
        "page_planning",
        "asset_layer",
        "page_generator",
        "post_qa",
        "visual_critic",
        "review_workspace_builder",
        "human_review",
        "final_policy_guard",
        "content_writer",
    ):
        assert expected in nodes, expected
    # v4-only layout nodes must NOT leak into the v5 graph.
    for absent in ("visual_authoring", "asset_resolver", "composition_planning", "layout_compiler", "generic_scene_renderer"):
        assert absent not in nodes, absent


def test_v5_chain_edges_are_linear_after_semantic():
    graph = _build()
    edges = {edge.source: edge.target for edge in graph.get_graph().edges}
    assert edges["semantic_modeling"] == "page_planning"
    assert edges["page_planning"] == "asset_layer"
    assert edges["asset_layer"] == "page_generator"
    assert edges["page_generator"] == "post_qa"
    assert edges["post_qa"] == "visual_critic"
    assert edges["visual_critic"] == "review_workspace_builder"
    assert edges["human_review"] == "final_policy_guard"
    assert edges["final_policy_guard"] == "content_writer"
