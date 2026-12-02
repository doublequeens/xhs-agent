"""Topology and frozen-signature tests for the v4 LangGraph wiring."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from src.graph import create_graph

SIGNATURE_PATH = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "graph" / "v3-signature.json"


def graph_signature(graph) -> dict:
    model = graph.get_graph()
    return {
        "nodes": sorted(model.nodes),
        "edges": sorted(
            f"{edge.source}->{edge.target}{'?' if edge.conditional else ''}"
            for edge in model.edges
        ),
    }


def test_v4_graph_import_isolated_from_v3_graph_in_a_fresh_process():
    """A campaign graph module must load even when the v3 graph is forbidden."""

    source = """
import builtins
import sys

real_import = builtins.__import__

def guarded_import(name, *args, **kwargs):
    if name == 'src.graph' or name.startswith('src.graph.'):
        raise AssertionError('src.graph must not be imported by graph_v4')
    return real_import(name, *args, **kwargs)

builtins.__import__ = guarded_import
import src.graph_v4
assert 'src.graph' not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-c", source],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_extracting_common_graph_keeps_v3_node_and_edge_snapshot():
    """graph_common extraction must not deform the frozen v3 topology."""

    signature = graph_signature(create_graph(checkpointer=InMemorySaver()))
    frozen = json.loads(SIGNATURE_PATH.read_text(encoding="utf-8"))
    assert signature == frozen


def test_v4_visual_topology_has_no_page_designer_or_design_reviser():
    from src.graph_v4 import create_graph_v4

    graph = create_graph_v4(checkpointer=InMemorySaver())
    nodes = set(graph.get_graph().nodes)
    assert {
        "semantic_modeling",
        "visual_authoring",
        "composition_planning",
        "layout_compiler",
        "asset_resolver",
        "design_plan_qa",
        "render_qa",
        "visual_critic",
        "human_review",
        "final_policy_guard",
        "revision",
        "review_workspace_builder",
    } <= nodes
    # The retired v3 repair nodes must not exist in the v4 graph; typed v4
    # revision routing owns repair re-entry.
    assert {"page_designer", "design_reviser", "visual_director"} .isdisjoint(nodes)
    # Both terminal writers exist; routing selects by run mode.
    assert {"content_writer", "shadow_artifact_writer"} <= nodes


def test_v4_graph_resolves_the_v4_writer_module_attribute_at_build_time(monkeypatch):
    from src.nodes.v4 import content_writer as v4content_writer
    from src.graph_v4 import create_graph_v4

    def sentinel(_state):
        return {"data_writed": True}

    monkeypatch.setattr(v4content_writer, "content_writer_v4_node", sentinel)
    graph = create_graph_v4(checkpointer=InMemorySaver())

    node = graph.get_graph().nodes["content_writer"].data
    assert node.func is sentinel


def test_v4_graph_keeps_every_shared_content_chain_node():
    from src.graph_v4 import create_graph_v4

    v3_nodes = set(
        json.loads(SIGNATURE_PATH.read_text(encoding="utf-8"))["nodes"]
    )
    # Everything before assembler in v3 is shared verbatim by v4.
    shared = v3_nodes - {
        "content_atomizer", "visual_director", "asset_resolver", "page_designer",
        "design_plan_qa", "design_reviser", "generic_scene_renderer",
        "render_qa", "visual_critic", "human_review", "final_policy_guard",
        "content_writer", "__end__",
    }
    v4_nodes = set(create_graph_v4(checkpointer=InMemorySaver()).get_graph().nodes)
    assert shared <= v4_nodes
    # The shared chain terminates into the v4 visual entry, not v3's.
    v4_edges = {
        f"{edge.source}->{edge.target}"
        for edge in create_graph_v4(checkpointer=InMemorySaver()).get_graph().edges
    }
    assert "assembler->content_atomizer" in v4_edges


def test_v4_graph_defaults_to_domain_router(monkeypatch):
    """Production v4 keeps the frozen shared-content entry unless explicitly changed."""

    import src.nodes as nodes
    from src.graph_v4 import create_graph_v4

    class EntryReached(RuntimeError):
        pass

    calls: list[str] = []

    def domain_router(_state):
        calls.append("domain_router")
        raise EntryReached("domain_router")

    monkeypatch.setattr(nodes, "domain_router_node", domain_router)
    graph = create_graph_v4(checkpointer=InMemorySaver())
    with pytest.raises(EntryReached, match="domain_router"):
        graph.invoke({}, {"configurable": {"thread_id": "default-entry"}})
    assert calls == ["domain_router"]


def test_v4_graph_rejects_an_unknown_entry_point():
    """A misspelled campaign mode cannot silently start the production graph."""

    from src.graph_v4 import create_graph_v4

    with pytest.raises(ValueError, match="unsupported v4 graph entry point"):
        create_graph_v4(checkpointer=InMemorySaver(), entry_point="assembler")


def test_v4_visual_routing_is_not_shared_with_v3():
    """No v3 visual-route function may steer the v4 graph."""

    import inspect

    import src.graph_v4 as graph_v4

    source = inspect.getsource(graph_v4)
    for banned in (
        "route_after_design_plan_qa",
        "_route_after_visual_critic",
        "route_after_design_reviser",
        "route_after_human_review,",  # v3 human-review router import
    ):
        assert banned not in source, banned


def test_composition_planning_node_selects_programs_and_fails_closed(tmp_path):
    from src.nodes.v4.composition import composition_planning_node
    from tests.review.test_v4_workspace import _inputs

    inputs = _inputs(tmp_path, run_id="thread-1")
    state = {
        "visual_direction_plan": inputs.visual_direction_plan,
        "page_brief_set": inputs.page_brief_set,
    }
    patch = composition_planning_node(state)
    assert len(patch["layout_programs"]) == len(inputs.page_brief_set.pages)
    assert patch["family_tokens"].family == inputs.visual_direction_plan.template_family
    assert patch["route"] == "layout_compiler"
    import pytest as _pytest

    with _pytest.raises(ValueError):
        composition_planning_node({"page_brief_set": inputs.page_brief_set})


def test_composition_planning_routes_unplaceable_page_to_revision(tmp_path, monkeypatch):
    """Run 2026-09-20T1637: page_2 fit no grammar (long paragraph over the
    heading font floor + task_kind/grammar conflicts) and composition crashed
    the run. An unplaceable page is an authoring-layer pagination defect; it
    must surface as a typed revision (REPAGINATE) instead of a hard error."""
    from src.nodes.v4 import composition as v4composition
    from src.schemas.v4.revision import NormalizedFailureV4
    from tests.review.test_v4_workspace import _inputs

    inputs = _inputs(tmp_path, run_id="thread-1")
    state = {
        "visual_direction_plan": inputs.visual_direction_plan,
        "page_brief_set": inputs.page_brief_set,
        "content_atom_set": object(),
        "semantic_content_model": object(),
        "candidate_id": "candidate-1",
        "run_id": "thread-1",
    }

    def no_fit(*args, **kwargs):
        raise ValueError("DENSITY_EXCEEDED: cannot fit above the minimum font floor")

    monkeypatch.setattr(v4composition, "build_layout_program", no_fit)

    patch = v4composition.composition_planning_node(state)

    assert patch["route"] == "revision"
    assert patch["visual_route"] == "revision"
    failures = patch["normalized_failures_v4"]
    assert failures and all(
        type(item) is NormalizedFailureV4
        and item.fingerprint.node == "V4_AUTHORING_QA"
        and item.fingerprint.failure_code == "PAGE_CONTENT_OVERSIZED"
        for item in failures
    )
    assert len(failures) == len(inputs.page_brief_set.pages)


def test_route_after_composition_v4_is_fail_closed():
    from src.graph_v4 import route_after_composition_v4

    assert route_after_composition_v4({"route": "layout_compiler"}) == "layout_compiler"
    assert route_after_composition_v4({"route": "revision"}) == "revision"
    import pytest as _pytest

    with _pytest.raises(ValueError):
        route_after_composition_v4({"route": "asset_resolver"})
    with _pytest.raises(ValueError):
        route_after_composition_v4({})
