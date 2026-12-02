"""End-to-end v4 workflow integration: terminals, budget, review flow."""

from __future__ import annotations

from pathlib import Path

import pytest
from langgraph.types import Command

from src.nodes.v4 import content_writer as v4content_writer

from tests.integration.v4_harness import (
    HarnessStopped,
    V4Harness,
    resume_with_intent,
)


def test_shadow_terminal_never_reaches_content_writer(monkeypatch, tmp_path):
    def forbidden_writer(_state, **_kwargs):
        raise AssertionError("shadow terminal invoked the production writer")

    monkeypatch.setattr(v4content_writer, "content_writer_v4_node", forbidden_writer)
    harness = V4Harness(monkeypatch, tmp_path)
    graph, config = harness.run_until_review_interrupt(
        run_mode="shadow", critic_passes=True
    )
    state = graph.get_state(config)
    assert state.next == ("human_review",)

    values = resume_with_intent(graph, config, {"action": "APPROVE"})

    assert values["current_node"] == "SHADOW_ARTIFACT_WRITER"
    assert values["review_status"] == "approved"
    assert values["final_policy_guard_passed_v4"] is True
    bundle = Path(values["shadow_bundle_path"])
    assert bundle.parent == harness.shadow_root
    assert (bundle / "shadow-manifest.json").is_file()
    assert not harness.publish_root_sentinel.exists()


def test_v4_graph_uses_v4_content_writer(monkeypatch, tmp_path):
    calls = []

    def writer(state):
        calls.append(state)
        return {"current_node": "CONTENT_WRITER", "data_writed": True}

    monkeypatch.setattr(v4content_writer, "content_writer_v4_node", writer)
    harness = V4Harness(monkeypatch, tmp_path)
    values = harness.run_approved_production_with_writer(writer)

    assert len(calls) == 1
    assert values["current_node"] == "CONTENT_WRITER"
    assert values["final_policy_attestation_v4"].passed is True
    assert values["final_policy_attestation_v4"].action == "APPROVE"


def test_shadow_terminal_never_invokes_a_database_factory(
    monkeypatch, tmp_path
):
    def forbidden_database_factory(*_args, **_kwargs):
        raise AssertionError("shadow terminal invoked the production database factory")

    # Keep the real v4 production writer installed. If shadow accidentally
    # routes to it, its default manager construction fails immediately.
    monkeypatch.setattr(
        v4content_writer,
        "XHSMemoryManager",
        forbidden_database_factory,
    )
    harness = V4Harness(monkeypatch, tmp_path)
    graph, config = harness.run_until_review_interrupt(
        run_mode="shadow", critic_passes=True
    )

    values = resume_with_intent(graph, config, {"action": "APPROVE"})

    assert values["current_node"] == "SHADOW_ARTIFACT_WRITER"
    assert values["review_status"] == "approved"


def test_failed_q4_routes_to_revision_and_exhausts_budget_durable_across_resume(
    monkeypatch, tmp_path
):
    harness = V4Harness(monkeypatch, tmp_path)

    # Stop after the first repair before the critic re-evaluates.
    harness._stop_after_failures = 1
    harness._install_stubs(critic_passes=False)
    graph = harness.build()
    config = harness.config()
    with pytest.raises(HarnessStopped):
        graph.invoke(harness.initial_state("shadow"), config)
    state = graph.get_state(config)
    assert len(state.values.get("revision_history_v4") or ()) == 1
    # The budget lives in checkpointed state: resuming must NOT reset it.
    assert state.next == ("visual_critic",)

    # Two effective repairs are permitted; the third failure enters review
    # with visual attention rather than resetting the checkpointed budget.
    harness._stop_after_failures = None
    graph.invoke(None, config)
    final = graph.get_state(config)
    assert harness.critic_calls == 4  # includes the interrupted second call
    assert len(final.values["revision_history_v4"]) == 2
    assert final.values["review_status"] == "visual_needs_attention"
    assert final.next == ("human_review",)


def test_request_revision_action_loops_through_typed_revision(monkeypatch, tmp_path):
    harness = V4Harness(monkeypatch, tmp_path)
    graph, config = harness.run_until_review_interrupt(
        run_mode="shadow", critic_passes=True
    )
    # The passed-Q4 world can still receive a human revision request: the
    # typed revision boundary derives the AESTHETIC failure, appends one
    # durable event and re-routes to the critic.  The harness halts at the
    # critic's second evaluation — a real repair would re-render a new
    # revision before re-review.
    harness._stop_after_failures = 1
    with pytest.raises(HarnessStopped):
        resume_with_intent(
            graph,
            config,
            {"action": "REQUEST_REVISION", "feedback": "第二页节奏重复，需要重排。"},
        )
    state = graph.get_state(config)
    values = dict(state.values)
    assert state.next == ("visual_critic",)
    history = values["revision_history_v4"]
    assert len(history) == 1
    assert history[0].target_layer == "AESTHETIC"
    assert values["review_status"] is None
    assert values["revision_id"] == "revision-2"


def test_visible_copy_edit_routes_to_r2_compliance(monkeypatch, tmp_path):
    harness = V4Harness(monkeypatch, tmp_path)
    graph, config = harness.run_until_review_interrupt(
        run_mode="shadow", critic_passes=True
    )
    original_title = harness.inputs.content_lock.title
    with pytest.raises(HarnessStopped):
        resume_with_intent(
            graph,
            config,
            {
                "action": "VISIBLE_COPY_EDIT",
                "visible_copy_payload": '{"title": "全新标题"}',
            },
        )
    values = dict(graph.get_state(config).values)
    assert values["route"] == "r2_compliance"
    assert values["review_status"] == "needs_r2_recheck"
    assert values["publish_package"]["title"] == "全新标题"
    assert values["publish_package"]["title"] != original_title
