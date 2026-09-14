"""Deterministic R1 loop-breaker tests for the decision engine.

Run 23 (2026-09-08) looped ``r1_reflector -> decision_engine`` for 44 rounds:
R1 kept demanding invented "code-layer/human" tasks about retired storyboard
frames, ``should_run_R1_again`` stayed true, and nothing in the routing layer
bounded the loop.  These tests pin the deterministic round ceiling that routes
an exhausted R1 loop into R2 compliance review (the mandatory gate — nothing
is force-passed).
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from src.nodes.node_j_decision_engine import _enforce_r1_round_ceiling
from src.schemas.decision import DecisionOutput


def _r1_output(round_number: int) -> dict[str, Any]:
    return {
        "draft_id": "draft_002",
        "revised_title": "标题",
        "revised_md": "正文",
        "topic_id": "topic-1",
        "topic": "主题",
        "angle_id": "angle-1",
        "angle": "角度",
        "target_group": "人群",
        "core_pain": "痛点",
        "best_cover_copy": "封面文案",
        "storyboard_visible_text": [],
        "revision_meta": {
            "revision_id": "rev_draft_002_r44",
            "round": round_number,
            "diff_summary": ["R1 请求继续循环"],
            "next_actions": ["继续修订"],
        },
    }


def _loop_decision(round_number: int) -> dict[str, Any]:
    return {
        "next_node": "R1_REFLECTOR",
        "normalized_input": {
            "r1_input": {
                "content_candidate": {
                    "draft_id": "draft_002",
                    "draft_md": "正文",
                    "best_title": None,
                    "best_title_id": None,
                    "safer_title": None,
                    "safer_title_id": None,
                    "why_win": None,
                    "topic_id": "topic-1",
                    "topic": "主题",
                    "angle_id": "angle-1",
                    "angle": "角度",
                    "target_group": "人群",
                    "core_pain": "痛点",
                    "best_cover_copy": "封面文案",
                },
                "editorial_tasks": {"mandatory": [], "optional": []},
                "revision_meta": {
                    "revision_id": "rev_draft_002_r44",
                    "round": round_number,
                    "diff_summary": [],
                    "next_actions": [],
                },
                "decision_trace": {
                    "source_node": "R1_REFLECTOR",
                    "why_this_route": ["模型坚持继续 R1"],
                },
            }
        },
    }


def test_round_ceiling_routes_exhausted_r1_loop_to_r2() -> None:
    decision = _enforce_r1_round_ceiling(_loop_decision(3), _r1_output(3))

    assert decision["next_node"] == "R2_COMPLIANCE"
    snapshot = decision["normalized_input"]["r2_input"]["content_snapshot"]
    assert snapshot["revised_title"] == "标题"
    assert snapshot["revised_md"] == "正文"
    assert decision["normalized_input"]["r2_input"]["decision_trace"]["source_node"] == "R1_REFLECTOR"


def test_round_ceiling_result_validates_with_injected_narrative_plan() -> None:
    decision = _enforce_r1_round_ceiling(_loop_decision(44), _r1_output(44))
    snapshot = decision["normalized_input"]["r2_input"]["content_snapshot"]
    snapshot["narrative_plan"] = {
        "narrative_form": "step_tutorial",
        "beats": [
            {"beat_id": f"b{index}", "kind": kind, "purpose": f"beat {index}"}
            for index, kind in enumerate(("hook", "scene", "tension", "steps"))
        ],
        "saveable_beat": {"beat_id": "b3", "kind": "steps", "purpose": "beat 3"},
        "closing_mode": "boundary",
    }

    parsed = DecisionOutput(**decision)
    assert parsed.next_node == "R2_COMPLIANCE"
    assert parsed.normalized_input.r2_input is not None
    assert parsed.normalized_input.r2_input.content_snapshot.revised_md == "正文"


def test_round_ceiling_does_not_touch_loops_below_the_limit() -> None:
    original = _loop_decision(2)

    decision = _enforce_r1_round_ceiling(copy.deepcopy(original), _r1_output(2))

    assert decision == original


def test_round_ceiling_does_not_touch_non_r1_routes() -> None:
    original = _loop_decision(44)
    original["next_node"] = "R2_COMPLIANCE"

    decision = _enforce_r1_round_ceiling(copy.deepcopy(original), _r1_output(44))

    assert decision == original


@pytest.mark.parametrize("bad_round", [None, "3", True, 0])
def test_round_ceiling_ignores_invalid_round_metadata(bad_round: Any) -> None:
    original = _loop_decision(44)
    r1_output = _r1_output(44)
    r1_output["revision_meta"]["round"] = bad_round

    decision = _enforce_r1_round_ceiling(copy.deepcopy(original), r1_output)

    assert decision == original
