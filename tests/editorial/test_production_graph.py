from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from src.editorial import production_graph as graph
from src.editorial import production_review as review


def test_three_approvals_restore_and_invalidate_downstream(tmp_path, monkeypatch):
    calls = []

    def copy(s, feedback=None):
        calls.append(("copy", bool(feedback)))
        return {
            "source": {"s1": "正文"},
            "draft": {
                "publish_title": "约会妆",
                "pages": [{"id": "cover", "items": [{"id": "t", "text": "约会妆"}]}],
            },
        }

    def layout(bundle, out, feedback=None):
        calls.append(("layout", bool(feedback)))
        (out / "index.html").write_text("排版")
        return {"status": "ready", "spec": {}, "qa": {"issues": []}}

    def final(bundle, plan, out, feedback=None):
        calls.append(("final", bool(feedback)))
        (out / "index.html").write_text("成图")
        return {"status": "ready", "qa": {"issues": []}}

    monkeypatch.setattr(graph, "prepare_copy", copy)
    monkeypatch.setattr(graph, "copy_preview", lambda s, b: "正文")
    monkeypatch.setattr(graph, "prepare_layout", layout)
    monkeypatch.setattr(graph, "render_final", final)
    monkeypatch.setattr(graph, "write_editorial_node", lambda s: {"data_writed": True})
    runner = graph.create_editorial_graph(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "user-task"}}
    state = {
        "publish_package": {"title": "原题", "content": "正文"},
        "run_id": "user-task",
        "run_output_dir": str(tmp_path),
        "workflow_version": "editorial_carousel_v1",
        "run_mode": "production",
    }
    runner.update_state(config, state, as_node="assembler")
    runner.invoke(None, config)

    def decide(stage, answer, feedback=""):
        snap = runner.get_state(config)
        payload = snap.tasks[0].interrupts[0].value
        assert payload["stage"] == stage
        cmd = Command(
            resume={
                "answer": answer,
                "feedback": feedback,
                "binding": payload["binding"],
            }
        )
        runner.invoke(cmd, config)

    decide("copy", "YES")
    assert calls == [("copy", False), ("layout", False)]
    decide("layout", "YES")
    decide("final", "NO", "文案：请重写标题")
    assert runner.get_state(config).values["editorial_approvals"] == {}
    decide("copy", "YES")
    decide("layout", "YES")
    snap = runner.get_state(config)
    info = review.verified_artifacts(snap.values, "final", approved=False)
    (info["root"] / "index.html").write_text("changed")
    with pytest.raises(ValueError):
        decide("final", "YES")
    (info["root"] / "index.html").write_text("成图")
    decide("final", "YES")
    assert runner.get_state(config).values["data_writed"]
    assert len(runner.get_state(config).values["editorial_history"]) == 6


def test_default_production_graph_checkpoints_failed_copy_and_requests_feedback(
    tmp_path, monkeypatch
):
    import main
    from src.run_registry import RunRegistry
    from src.visual_runtime.checkpointing import close_checkpointers

    registry = RunRegistry(tmp_path / "runs.sqlite")
    thread, is_new = main.select_run(registry, main.parse_cli_args(["--new"]))
    assert (
        is_new
        and registry.get_by_thread_id(thread).workflow_version
        == "editorial_carousel_v1"
    )
    assert registry.list_resumable()[0].thread_id == thread

    def draft(state, feedback=None):
        return {
            "source": {"s1": "一种底妆"},
            "draft": {
                "publish_title": "通勤底妆",
                "pages": [
                    {"id": "cover", "items": [{"id": "title", "text": "保证立即见效"}]}
                ],
            },
        }

    monkeypatch.setattr(graph, "prepare_copy", draft)
    monkeypatch.setattr(graph, "copy_preview", lambda state, bundle: "本轮文案")
    checkpoint = tmp_path / "checkpoint.sqlite"
    cfg = main.build_run_config(thread)
    try:
        g = graph.create_editorial_graph(checkpoint_path=checkpoint)
        assert any(
            edge.source == "assembler" and edge.target == "copy"
            for edge in g.get_graph().edges
        )
        # Re-enter the actual production graph at a completed article, without spending model calls.
        g.update_state(
            cfg,
            {
                "run_id": thread,
                "workflow_version": "editorial_carousel_v1",
                "run_mode": "production",
                "run_output_dir": str(tmp_path / thread),
                "publish_package": {"title": "底妆", "content": "一种底妆"},
            },
            as_node="assembler",
        )
        lines = []
        assert (
            main.stream_graph_until_stop(
                g,
                None,
                cfg,
                registry=registry,
                thread_id=thread,
                interactive=False,
                output_fn=lines.append,
            )
            is None
        )
        assert registry.get_by_thread_id(thread).execution_state == "WAITING_HUMAN"
        assert any("file:" in line for line in lines)
        assert g.get_state(cfg).values["editorial_attempts"] == 2
        close_checkpointers(checkpoint)
        restored = graph.create_editorial_graph(checkpoint_path=checkpoint)
        snapshot = restored.get_state(cfg)
        assert snapshot.next == ("copy_approval",)
        assert snapshot.values["editorial_attempts"] == 2
        payload = snapshot.tasks[0].interrupts[0].value
        replies = iter(["YES", "NO", "文案：删去承诺"])
        decision = review.terminal_decision(
            snapshot.values, payload, lambda _: next(replies), lines.append, True, None
        )
        assert decision["answer"] == "NO"
        assert any("有效的审核决定" in line for line in lines)
        assert snapshot.values["editorial_approvals"] == {}
    finally:
        close_checkpointers(checkpoint)
        registry.close()
