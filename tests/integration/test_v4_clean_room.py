"""Clean-room v4 production orchestration evidence.

This test owns every state root under ``tmp_path``.  Model, asset, renderer and
vector dependencies are deterministic in-process doubles; the graph, review
CLI loader/decision verifier, memory writer and v4 publisher remain real.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

import main
import src.graph_v4 as graph_v4_module
from memory.memory_manager import XHSMemoryManager
from src.nodes.v4 import content_writer as v4content_writer
from src.nodes.v4 import human_review as v4human_review
from src.checkpoint_serde import checkpoint_serializer
from src.publishing.v4_artifacts import export_v4_publish_package
from src.review.v4_workspace import read_review_intent
from src.run_registry import RunRegistry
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
            json.dumps({"action": "APPROVE"}),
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
        assert verified_summary["action"] == "APPROVE"
        assert verified_summary["decision_canonical_sha256"] == verified.canonical_sha256
        assert read_review_intent(workspace).action == "APPROVE"
        assert submitted.reference.decision_id == verified.decision_id

        # The production CLI has already appended and verified the immutable
        # approval.  Re-entry of the graph's Human Review node would otherwise
        # attempt a second append; this narrow test adapter reuses that exact
        # verified action result while retaining the real route and Final Guard.
        monkeypatch.setattr(
            v4human_review,
            "submit_human_review_intent",
            lambda *_args, **_kwargs: submitted,
        )
        graph.invoke(Command(resume={"intent": {"action": "APPROVE"}}), config)
        completed_state = graph.get_state(config)
        assert completed_state.next == ()
        assert completed_state.values["final_policy_attestation_v4"].passed is True
        assert completed_state.values["current_node"] == "CONTENT_WRITER"
        assert completed_state.values["data_writed"] is True

        exported = export_v4_publish_package(
            dict(completed_state.values),
            publish_root=tmp_path / "publish",
        )
        assert exported.publish_attestation.workflow_version == "llm_scene_v4"
        assert exported.publish_attestation_path.is_file()
        assert exported.package_directory.parent == tmp_path / "publish"

        with sqlite3.connect(tmp_path / "xhs_memory.db") as memory_connection:
            structured_count = memory_connection.execute(
                "SELECT COUNT(*) FROM contents"
            ).fetchone()[0]
        assert structured_count == 1
        assert len(vector.rows) == 1

        registry.update_run(
            thread_id,
            status="completed",
            execution_state="COMPLETED",
            last_node="CONTENT_WRITER",
        )
        assert registry.get_by_thread_id(thread_id).execution_state == "COMPLETED"
    finally:
        memory.close()
        registry.close()
        connection.close()
