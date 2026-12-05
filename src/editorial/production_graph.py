"""Production LangGraph for model-directed carousels and three bound approvals."""

import tempfile
from pathlib import Path

from langgraph.graph import END, StateGraph
from langgraph.types import interrupt

from src.editorial.model import write_json
from src.editorial.production_copy import copy_preview, prepare_copy, revise_article
from src.editorial.production_export import (
    editorial_policy_issues,
    write_editorial_node,
)
from src.editorial.production_review import (
    BUNDLES,
    STAGES,
    parent_dir,
    record_decision,
    seal,
    verified_artifacts,
)
from src.editorial.production_visual import prepare_layout, render_final
from src.editorial_carousel.graph_common import add_content_chain
from src.schemas.v4.agent_state import AgentStateV4
from src.visual_runtime.checkpointing import (
    DEFAULT_CHECKPOINT_PATH,
    _create_checkpointer,
)


class EditorialState(AgentStateV4, total=False):
    run_started_at: str
    editorial_copy: dict
    editorial_layout: dict
    editorial_result: dict
    editorial_artifacts: dict
    editorial_history: list
    editorial_approvals: dict
    editorial_feedback: dict
    editorial_next: str
    editorial_attempts: int
    editorial_export_path: str
    editorial_content_id: str


def _feedback(state, stage, findings):
    info = verified_artifacts(state, stage, approved=False)
    root = info["root"]
    images = []
    affected = {i.get("page_id") for i in findings}
    for name in info["files"]:
        path = Path(name)
        if (
            name == "contact-sheet.png"
            or (path.parent.name == "mobile" and path.suffix == ".png")
            or (
                path.parent.name == "pages"
                and path.stem in affected
                and path.suffix == ".png"
            )
        ):
            images.append({"label": name, "path": str(root / name)})
    return {
        "findings": findings,
        "prior_copy": state["editorial_copy"]["draft"],
        "prior_layout": (state.get("editorial_layout") or {}).get("spec"),
        "images": images,
        "from_stage": stage,
    }


def _prepare(state, stage):
    previous = STAGES[: STAGES.index(stage)]
    if previous:
        verified_artifacts(state, previous[-1])
    parent = parent_dir(state)
    parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=stage + "-", dir=parent))
    feedback = state.get("editorial_feedback") or None
    if feedback:
        # References are from a checkpointed, previously rendered candidate.
        verified_artifacts(state, feedback["from_stage"], approved=False)
    if stage == "copy":
        bundle = prepare_copy({**state, "editorial_work_dir": str(root)}, feedback)
        policy_findings = [
            {"layer": "copy", "repair": issue["message"], **issue}
            for issue in editorial_policy_issues(bundle)
        ]
        if policy_findings:
            bundle = {
                **bundle,
                "status": "needs_revision",
                "qa": {"issues": policy_findings},
            }
        (root / "index.html").write_text(copy_preview(state, bundle), encoding="utf-8")
        write_json(root / "copy.json", bundle["draft"])
    elif stage == "layout":
        bundle = prepare_layout(state["editorial_copy"], root, feedback)
    else:
        bundle = render_final(
            state["editorial_copy"], state["editorial_layout"], root, feedback
        )
    artifacts = {s: state["editorial_artifacts"][s] for s in previous}
    approvals = {s: state["editorial_approvals"][s] for s in previous}
    updates = {BUNDLES[s]: {} for s in STAGES[STAGES.index(stage) + 1 :]}
    updates.update(
        {
            BUNDLES[stage]: bundle,
            "editorial_approvals": approvals,
            "editorial_artifacts": artifacts,
            "editorial_feedback": {},
            "current_node": "editorial_" + stage,
            "editorial_next": stage + "_approval",
        }
    )
    combined = {**state, **updates}
    artifacts[stage] = seal(combined, stage, root)
    issues = bundle.get("qa", {}).get("issues", [])
    if issues and state.get("editorial_attempts", 0) < 2:
        target = _target(stage, {i["layer"] for i in issues})
        updates.update(
            editorial_attempts=state.get("editorial_attempts", 0) + 1,
            editorial_next=target,
            editorial_feedback=_feedback(combined, stage, issues),
        )
    return updates


def _target(stage, layers):
    if "copy" in layers:
        return "copy"
    if stage == "layout" or "layout" in layers:
        return "layout"
    return "final"


def _approve(state, stage):
    info = verified_artifacts(state, stage, approved=False)
    decision = interrupt(
        {"kind": "editorial_review", "stage": stage, "binding": info["binding"]}
    )
    if not isinstance(decision, dict) or decision.get("binding") != info["binding"]:
        raise ValueError("审核决定不属于当前稿件")
    answer = decision.get("answer")
    feedback = decision.get("feedback", "")
    if (
        not isinstance(feedback, str)
        or answer not in ("YES", "NO")
        or (
            answer == "YES"
            and (feedback or state[BUNDLES[stage]].get("status", "ready") != "ready")
        )
        or (answer == "NO" and not feedback.strip())
    ):
        raise ValueError("无效的审核决定或尚有待解决的问题")
    decision = {"answer": answer, "binding": info["binding"], "feedback": feedback}
    record_decision(state, decision)
    update = {
        "editorial_history": [
            *state.get("editorial_history", []),
            {"stage": stage, **decision},
        ],
        "current_node": stage + "_approval",
    }
    if answer == "YES":
        update["editorial_approvals"] = {
            **state.get("editorial_approvals", {}),
            stage: info["binding"],
        }
        update["editorial_next"] = {
            "copy": "layout",
            "layout": "final",
            "final": "editorial_writer",
        }[stage]
    else:
        if feedback.startswith(("正文：", "正文:")):
            target = "revise_article"
        elif stage == "copy" or feedback.startswith(
            ("文案：", "分页：", "文案:", "分页:")
        ):
            target = "copy"
        elif stage == "final" and feedback.startswith(("配图：", "配图:")):
            target = "final"
        else:
            target = "layout"
        finding = {
            "layer": {
                "copy": "copy",
                "layout": "layout",
                "final": "asset",
                "revise_article": "article",
            }[target],
            "message": feedback,
            "repair": feedback,
        }
        update.update(
            editorial_next=target,
            editorial_attempts=0,
            editorial_feedback=_feedback(state, stage, [finding]),
        )
    return update


def create_editorial_graph(checkpointer=None, checkpoint_path=DEFAULT_CHECKPOINT_PATH):
    builder = StateGraph(EditorialState)
    add_content_chain(builder, input_schema=EditorialState)
    builder.add_edge("assembler", "copy")
    builder.add_node("revise_article", revise_article)
    builder.add_edge("revise_article", "r2_compliance")
    for stage in STAGES:
        builder.add_node(stage, lambda state, s=stage: _prepare(state, s))
        gate = stage + "_approval"
        builder.add_node(gate, lambda state, s=stage: _approve(state, s))
        builder.add_conditional_edges(
            stage,
            lambda state: state["editorial_next"],
            {s: s for s in (*STAGES, gate)},
        )
        builder.add_conditional_edges(
            gate,
            lambda state: state["editorial_next"],
            {s: s for s in (*STAGES, "revise_article", "editorial_writer")},
        )
    builder.add_node("editorial_writer", write_editorial_node)
    builder.add_edge("editorial_writer", END)
    return builder.compile(
        checkpointer=(
            checkpointer
            if checkpointer is not None
            else _create_checkpointer(checkpoint_path)
        )
    )
