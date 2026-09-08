"""Clean-room v4 production orchestration evidence.

This test owns every state root under ``tmp_path``.  Model, asset, renderer and
vector dependencies are deterministic in-process doubles; the graph, review
CLI loader/decision verifier, memory writer and v4 publisher remain real.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

import main
import src.graph_v4 as graph_v4_module
from memory.memory_manager import XHSMemoryManager
from src.nodes.v4 import content_writer as v4content_writer
from src.nodes.v4 import critic as v4critic
from src.checkpoint_serde import checkpoint_serializer
import src.publishing.v4_artifacts as v4_artifacts_module
from src.review.v4_workspace import read_review_intent
from src.run_registry import RunRegistry
from src.schemas.v4.critique import (
    AestheticIssueV4,
    CarouselAestheticEvaluationV4,
    SetAestheticEvaluationV4,
)
from tests.integration.v4_harness import V4Harness, approved_terminal_state


class _CleanRoomVectorMemory:
    """Small Chroma-shaped store that records exactly one upsert."""

    def __init__(self) -> None:
        self.collection = self
        self.rows: dict[str, dict] = {}

    def upsert_content(self, *, content_id: str, embedding_text: str, metadata: dict) -> None:
        self.rows[content_id] = {
            "content_id": content_id,
            "embedding_text": embedding_text,
            "metadata": dict(metadata),
        }

    def get(self, *, ids: list[str]) -> dict[str, list[str]]:
        return {"ids": [content_id for content_id in ids if content_id in self.rows]}


def test_clean_room_new_review_resume_export_and_memory(monkeypatch, tmp_path: Path):
    """Prove a fresh v4 identity can review, resume, publish and persist."""

    checkpoint_path = tmp_path / "checkpoints.sqlite"
    registry = RunRegistry(tmp_path / "agent_runs.sqlite")
    thread_id = "clean-room-v4-001"
    run = main.create_new_v4_run(
        registry,
        thread_id=thread_id,
        focus_keyword="夏季防晒",
    )
    registry.update_run(
        thread_id,
        domain="beauty",
        subdomain="skincare",
    )
    assert run.workflow_version == "llm_scene_v4"

    vector = _CleanRoomVectorMemory()
    memory = XHSMemoryManager(tmp_path / "xhs_memory.db")
    memory._create_vector_memory = lambda: vector
    real_writer = v4content_writer.content_writer_v4_node

    def writer(state):
        return real_writer(
            state,
            database_factory=lambda: memory,
        )

    monkeypatch.setattr(
        graph_v4_module.v4content_writer,
        "content_writer_v4_node",
        writer,
    )

    harness = V4Harness(monkeypatch, tmp_path / "graph", thread_id=thread_id)
    harness._install_stubs(critic_passes=True)
    current_critique = harness.inputs.visual_critique
    issue = AestheticIssueV4.create(
        severity="major",
        dimension="rhythm",
        page_ids=(current_critique.pages[0].page_id,),
        evidence="页面之间的节奏重复，缺少有效变化",
    )
    failed_set = SetAestheticEvaluationV4.create(
        rhythm=60,
        repetition=90,
        family_consistency=90,
        cover_body_consistency=90,
        issues=(issue,),
    )
    failed_critique = CarouselAestheticEvaluationV4.create(
        render_manifest_sha256=current_critique.render_manifest_sha256,
        render_qa_result_sha256=current_critique.render_qa_result_sha256,
        page_brief_set_sha256=current_critique.page_brief_set_sha256,
        semantic_content_model_sha256=current_critique.semantic_content_model_sha256,
        authoring_model_identity=current_critique.authoring_model_identity,
        evaluator_model_identity=current_critique.evaluator_model_identity,
        pages=current_critique.pages,
        set_evaluation=failed_set,
    )

    def failed_critic(_state, **_kwargs):
        return {
            "visual_critique_v4": failed_critique,
            "visual_critique": failed_critique,
            "normalized_failures_v4": (),
            "route": "human_review",
            "visual_route": "human_review",
            "critic_route": "human_review",
        }

    monkeypatch.setattr(v4critic, "aesthetic_critic_node", failed_critic)
    # The v4 production graph normally sends a failed Q4 back through its
    # typed revision budget before Human Review.  This clean-room harness
    # supplies the deterministic terminal-attention seam so the real review
    # and Final Guard boundaries can exercise AESTHETIC_OVERRIDE offline.
    monkeypatch.setattr(v4critic, "route_after_aesthetic_critic", lambda _state: "human_review")
    seed = approved_terminal_state(tmp_path / "seed")
    initial_state = harness.initial_state("production")
    initial_state.update(
        {
            "workflow_version": "llm_scene_v4",
            "domain": "beauty",
            "subdomain": "skincare",
            "focus_keyword": "夏季防晒",
            "publish_package": seed["publish_package"],
            "trends": seed["trends"],
            "domain_context": seed["domain_context"],
            "r2_output": seed["r2_output"],
        }
    )
    config = harness.config()
    # LangGraph may checkpoint from its worker thread; mirror the production
    # SQLite factory while keeping this database entirely under tmp_path.
    connection = sqlite3.connect(checkpoint_path, check_same_thread=False)
    try:
        checkpointer = SqliteSaver(
            connection,
            serde=checkpoint_serializer(),
        )
        checkpointer.setup()
        # The harness replaces every model-backed node with deterministic
        # stubs.  Still pass an inert gateway explicitly so graph construction
        # cannot fall through to the production Gemini factory.
        graph = graph_v4_module.create_graph_v4(
            checkpointer=checkpointer,
            gateway=object(),
        )

        # Use the production stream loop so the registry records the real
        # WAITING_HUMAN lifecycle rather than a test-only status mutation.
        assert main.stream_graph_until_stop(
            graph,
            initial_state,
            config,
            registry=registry,
            thread_id=thread_id,
        ) is None
        waiting = registry.get_by_thread_id(thread_id)
        assert waiting is not None
        assert waiting.workflow_version == "llm_scene_v4"
        assert waiting.execution_state == "WAITING_HUMAN"
        assert graph.get_state(config).next == ("human_review",)

        materialized_out: list[str] = []
        workspace = main.run_v4_review_cli(
            main.parse_cli_args(["--review-materialize", thread_id]),
            registry,
            checkpoint_path=checkpoint_path,
            output_fn=materialized_out.append,
        )
        assert workspace.root.joinpath("index.html").is_file()
        assert materialized_out == [workspace.root.joinpath("index.html").as_uri()]

        shown_out: list[str] = []
        shown = main.run_v4_review_cli(
            main.parse_cli_args(["--review-show", thread_id]),
            registry,
            checkpoint_path=checkpoint_path,
            output_fn=shown_out.append,
        )
        assert shown.root == workspace.root
        assert shown_out == [workspace.root.joinpath("index.html").as_uri()]

        intent_path = tmp_path / "review-intent.json"
        intent_path.write_text(
            json.dumps(
                {
                    "action": "AESTHETIC_OVERRIDE",
                    "rationale": "明确接受当前审美问题并继续发布。",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        submit_out: list[str] = []
        submitted = main.run_v4_review_cli(
            main.parse_cli_args(
                [
                    "--review-submit",
                    thread_id,
                    "--review-intent",
                    str(intent_path),
                ]
            ),
            registry,
            checkpoint_path=checkpoint_path,
            output_fn=submit_out.append,
        )
        reference_path = tmp_path / "review-reference.json"
        reference_path.write_text(submit_out[0], encoding="utf-8")
        verified_out: list[str] = []
        verified = main.run_v4_review_cli(
            main.parse_cli_args(
                [
                    "--review-verify",
                    thread_id,
                    "--review-reference",
                    str(reference_path),
                ]
            ),
            registry,
            checkpoint_path=checkpoint_path,
            output_fn=verified_out.append,
        )
        assert verified.run_id == thread_id
        verified_summary = json.loads(verified_out[0])
        assert verified_summary["workflow_version"] == "llm_scene_v4"
        assert verified_summary["action"] == "AESTHETIC_OVERRIDE"
        assert verified_summary["decision_canonical_sha256"] == verified.canonical_sha256
        assert read_review_intent(workspace).action == "AESTHETIC_OVERRIDE"
        assert submitted.reference.decision_id == verified.decision_id
        decision_record = workspace.artifact_paths.revision_root / "human-review-decision.json"
        decision_record_bytes = decision_record.read_bytes()

        # Resume through the production CLI lifecycle.  The graph, checkpoint
        # serializer, Human Review node, Final Guard, writer, exporter and run
        # registry are all real; only the graph factory/memory/output roots are
        # redirected to this clean-room's injected dependencies.
        registry.close()
        registry = None
        monkeypatch.setattr(main, "RUN_REGISTRY_PATH", tmp_path / "agent_runs.sqlite")
        monkeypatch.setattr(main, "DEFAULT_CHECKPOINT_PATH", checkpoint_path)
        monkeypatch.setattr(main, "_create_v4_graph", lambda: graph)
        monkeypatch.setattr(main, "XHSMemoryManager", lambda *_args, **_kwargs: memory)
        monkeypatch.setattr(
            main,
            "_resolve_run_output_dir",
            lambda _thread_id: str(tmp_path / "render-output"),
        )
        monkeypatch.setattr(v4_artifacts_module, "V4_PUBLISH_ROOT", tmp_path / "publish")
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "main.py",
                "--resume",
                thread_id,
                "--review-reference",
                str(reference_path),
            ],
        )
        main.main()
        completed_state = graph.get_state(config)
        assert completed_state.next == ()
        assert completed_state.values["final_policy_attestation_v4"].passed is True
        assert completed_state.values["current_node"] == "CONTENT_WRITER"
        assert completed_state.values["data_writed"] is True
        assert decision_record.read_bytes() == decision_record_bytes

        attestation_paths = list((tmp_path / "publish").rglob("publish-attestation.json"))
        assert len(attestation_paths) == 1
        attestation = json.loads(attestation_paths[0].read_text(encoding="utf-8"))
        assert attestation["workflow_version"] == "llm_scene_v4"

        with sqlite3.connect(tmp_path / "xhs_memory.db") as memory_connection:
            structured_count = memory_connection.execute(
                "SELECT COUNT(*) FROM contents"
            ).fetchone()[0]
        assert structured_count == 1
        assert len(vector.rows) == 1

        completed_registry = RunRegistry(tmp_path / "agent_runs.sqlite")
        try:
            completed = completed_registry.get_by_thread_id(thread_id)
            assert completed is not None
            assert completed.execution_state == "COMPLETED"
            assert completed.last_node == "CONTENT_WRITER"
        finally:
            completed_registry.close()
    finally:
        memory.close()
        if registry is not None:
            registry.close()
        connection.close()
