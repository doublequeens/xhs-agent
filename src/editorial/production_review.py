"""Bind terminal decisions to a particular run, upstream approvals and local bytes."""

import json
import os
import tempfile
from pathlib import Path

from src.schemas.v4.content import canonical_sha256_v4 as digest
from src.visual_runtime.artifact_identity import read_verified_artifact_snapshot

STAGES = ("copy", "layout", "final")
BUNDLES = {
    "copy": "editorial_copy",
    "layout": "editorial_layout",
    "final": "editorial_result",
}
LABELS = {"copy": "文案与分页", "layout": "排版与配图说明", "final": "最终成图"}


def parent_dir(state):
    return Path(state["run_output_dir"]).absolute() / "editorial"


def _files(root):
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("审核文件不能使用符号链接")
        if path.is_file():
            files[path.relative_to(root).as_posix()] = read_verified_artifact_snapshot(
                path, None, containment_root=root
            ).sha256
    if "index.html" not in files:
        raise ValueError("审核预览不存在")
    return files


def _binding(state, stage, evidence):
    previous = STAGES[: STAGES.index(stage)]
    return digest(
        {
            "run": state["run_id"],
            "engine": state["workflow_version"],
            "article": state["publish_package"],
            "compliance": state.get("r2_output"),
            "stage": stage,
            "upstream": [state["editorial_approvals"][s] for s in previous],
            "bundle": state[BUNDLES[stage]],
            **evidence,
        }
    )


def seal(state, stage, root):
    evidence = {"directory": root.name, "files": _files(root)}
    return {**evidence, "binding": _binding(state, stage, evidence)}


def _read_decision(state, binding):
    path = parent_dir(state) / "decisions" / (binding + ".json")
    return json.loads(
        read_verified_artifact_snapshot(
            path, None, containment_root=parent_dir(state)
        ).raw
    )


def verified_artifacts(state, stage, *, approved=True):
    """Verify the complete chain before showing a preview or consuming a decision."""
    result = None
    for current in STAGES[: STAGES.index(stage) + 1]:
        record = state["editorial_artifacts"][current]
        directory = record["directory"]
        if Path(directory).name != directory or not directory.startswith(current + "-"):
            raise ValueError("无效的审核目录")
        root = parent_dir(state) / directory
        actual = seal(state, current, root)
        if actual != record:
            raise ValueError(f"{LABELS[current]}审核文件或输入已改变，请检查该轮产物")
        if current != stage or approved:
            binding = actual["binding"]
            if state["editorial_approvals"].get(current) != binding or _read_decision(
                state, binding
            ) != {"answer": "YES", "binding": binding, "feedback": ""}:
                raise ValueError("缺少与此版本匹配的人工批准")
        result = {"root": root, "files": actual["files"], "binding": actual["binding"]}
    return result


def record_decision(state, decision):
    """Atomically create once. Identical checkpoint replays are idempotent."""
    folder = parent_dir(state) / "decisions"
    folder.mkdir(exist_ok=True)
    destination = folder / (decision["binding"] + ".json")
    with tempfile.NamedTemporaryFile(
        dir=folder, mode="w", encoding="utf-8", delete=False
    ) as stream:
        temp = Path(stream.name)
        json.dump(decision, stream, ensure_ascii=False)
    try:
        try:
            os.link(temp, destination)
        except FileExistsError:
            if _read_decision(state, decision["binding"]) != decision:
                raise ValueError("这份审核稿已有不同决定")
    finally:
        temp.unlink()


def terminal_decision(
    state, payload, input_fn, output_fn, interactive, credential_preflight
):
    stage = payload["stage"]
    info = verified_artifacts(state, stage, approved=False)
    if info["binding"] != payload["binding"]:
        raise ValueError("审核请求与当前稿件不一致")
    output_fn(f"{LABELS[stage]}审核预览：{(info['root'] / 'index.html').as_uri()}")
    blocked = state[BUNDLES[stage]].get("status") == "needs_revision"
    if blocked:
        output_fn("自动修订已达上限，此稿有未解决的问题，只能退回修改。")
        for issue in state[BUNDLES[stage]]["qa"]["issues"]:
            output_fn(f"- {issue.get('page_id', '')} {issue.get('message', '')}")
    if not interactive:
        output_fn("已保存审核进度，请在终端用 --resume 继续。")
        return None
    try:
        while True:
            answer = input_fn("通过审核？请输入 YES 或 NO：").strip().upper()
            if answer not in ("YES", "NO") or (blocked and answer == "YES"):
                output_fn("请输入有效的审核决定。")
                continue
            feedback = ""
            if answer == "NO":
                feedback = input_fn(
                    "修改意见（可写「正文：…」「文案：…」「排版：…」或「配图：…」）："
                ).strip()
                if not feedback:
                    output_fn("请输入具体修改意见。")
                    continue
            if credential_preflight and (stage != "final" or answer != "YES"):
                credential_preflight(
                    (
                        "article_revision"
                        if feedback.startswith(("正文：", "正文:"))
                        else "editorial_review"
                    ),
                    answer,
                )
            return {"answer": answer, "feedback": feedback, "binding": info["binding"]}
    except (EOFError, KeyboardInterrupt):
        output_fn("已暂停审核，可使用 --resume 继续。")
        return None
