"""Restart a failed v4 run from semantic_modeling with a fresh visual budget.

Rewinds the interrupted run's LangGraph state to the completed
``content_lock_builder`` boundary through the graph's own ``update_state``
seam (so channel versioning stays correct), clears every v4 visual-stage
channel (semantic model, authoring, assets, layout, render, review, publish),
and re-issues the visual identity (fresh ``run_id`` for gateway ledger
budgets, ``candidate-1``/``revision-1``). The whole content chain (topic,
drafts, R1/R2, titles, hashtags, assembler, atomizer, lock) is preserved, so
resuming re-enters ``semantic_modeling`` immediately.

Local debugging tool; not part of the production workflow.

Usage:
    python restart_from_semantic.py <thread_id_prefix>
    python main.py --resume <thread_id>       # printed by this tool
"""

from __future__ import annotations

import argparse
import sqlite3
import sys

import src.schemas  # noqa: F401  (register trusted checkpoint classes)

CHECKPOINTS_DB = "checkpoints.sqlite"
RUNS_DB = "data/agent_runs.sqlite"

# Every channel the v4 visual stage owns, from semantic_modeling onward.
VISUAL_CHANNELS = (
    "semantic_content_model", "semantic_model", "semantic_qa_result",
    "semantic_route",
    "revision_history_v4", "revision_request_v4", "revision_invalidation_v4",
    "normalized_failures_v4", "prior_revision_id",
    "narrative", "carousel_narrative",
    "page_brief_set", "page_briefs", "visual_direction_plan",
    "authoring_qa_result", "authoring_route",
    "asset_manifest",
    "carousel_design_plan", "carousel_design_plan_v4",
    "design_plan_qa_result", "design_plan_qa_result_v4",
    "render_manifest", "render_manifest_v4",
    "render_qa_result", "render_qa_result_v4",
    "visual_critique", "visual_route",
    "review_workspace", "review_feedback", "review_round", "review_route",
    "review_status", "human_review_decision", "human_review_reference",
    "final_policy_issues", "final_policy_attestation",
    "final_content",
    # v5 generative visual channels
    "v5_page_brief_set", "v5_page_planning_issues", "v5_asset_layer_result",
    "v5_reference_assets", "v5_reference_image_store", "v5_asset_decisions",
    "v5_art_direction", "v5_page_pngs", "v5_generation_evidences",
    "v5_post_qa_result",
    "page_planning_route", "page_planning_failures",
    "asset_layer_route", "page_generator_route", "post_qa_route",
    # NOTE: publish_package belongs to the content chain (assembler output)
    # and the review/publish boundary needs it — do NOT clear it here.
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("thread_prefix", help="interrupted run's thread id (prefix ok)")
    args = parser.parse_args()

    conn = sqlite3.connect(CHECKPOINTS_DB)
    row = conn.execute(
        "SELECT thread_id FROM checkpoints WHERE thread_id LIKE ? ORDER BY rowid LIMIT 1",
        (args.thread_prefix + "%",),
    ).fetchone()
    conn.close()
    if row is None:
        raise SystemExit(f"no thread matches {args.thread_prefix!r}")
    thread_id = row[0]

    conn = sqlite3.connect(CHECKPOINTS_DB)
    conn.close()

    from src.graph_v4 import create_graph_v4
    from src.visual_runtime.checkpointing import _create_checkpointer

    checkpointer = _create_checkpointer()
    graph = create_graph_v4(checkpointer=checkpointer)
    config = {"configurable": {"thread_id": thread_id}}
    state = graph.get_state(config)
    if not state.values:
        raise SystemExit("thread has no state")
    current_run_id = state.values.get("run_id")
    if not isinstance(current_run_id, str):
        raise SystemExit("state has no run_id")

    import re

    match = re.fullmatch(r"(.+)_vis(\d+)", current_run_id)
    base_run_id = match.group(1) if match else current_run_id
    prior = int(match.group(2)) if match else 0
    new_run_id = f"{base_run_id}_vis{prior + 1}"
    updates: dict[str, object] = {channel: None for channel in VISUAL_CHANNELS}
    updates.update(
        {
            "run_id": new_run_id,
            "candidate_id": "candidate-1",
            "revision_id": "revision-1",
            "parent_revision_id": None,
            "current_node": "V4_CONTENT_LOCK_BUILDER",
        }
    )
    graph.update_state(config, updates, as_node="content_lock_builder")
    state = graph.get_state(config)
    print(f"rewound to content_lock_builder; next={state.next}")

    conn = sqlite3.connect(RUNS_DB)
    conn.execute(
        "UPDATE agent_runs SET status='running', execution_state='RUNNING', "
        "error_summary=NULL, last_node='V4_CONTENT_LOCK_BUILDER', "
        "updated_at=datetime('now') WHERE thread_id = ?",
        (thread_id,),
    )
    conn.commit()
    conn.close()

    print(f"visual chain reset with fresh gateway identity: {new_run_id}")
    print(f"resume with: python main.py --resume {thread_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
