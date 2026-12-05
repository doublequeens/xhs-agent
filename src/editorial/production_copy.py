"""Prepare and preview an editorial copy proposal from the assembled article."""

from __future__ import annotations

from html import escape
import os
from pathlib import Path
from collections.abc import Mapping

from src.models import get_model
from src.nodes.v4.content import invalidate_visible_copy_artifacts
from src.nodes.v4.copy_reviser import RevisedCopy, _execute_revision
from src.editorial.model import Gemini
from src.editorial.workflow import choose_style, edit, paragraphs, references


def prepare_copy(state, feedback=None):
    """Build a JSON-safe copy proposal while leaving the assembled package untouched."""
    package = state.get("publish_package")
    if not isinstance(package, Mapping):
        raise ValueError("prepare_copy requires publish_package")
    title, content = package.get("title"), package.get("content")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("publish_package.title must be a non-empty string")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("publish_package.content must be a non-empty string")
    source = {"title": title, "content": content, **paragraphs(content)}
    cover = package.get("cover_copy")
    if isinstance(cover, str) and cover.strip():
        source["cover_copy"] = cover
    if feedback is not None and not isinstance(feedback, dict):
        raise ValueError("feedback must be a dictionary")
    feedback = dict(feedback) if feedback is not None else None
    images = []
    if feedback is not None:
        images = [
            (item["label"], Path(item["path"])) for item in feedback.pop("images", [])
        ]
    work_dir = state.get("editorial_work_dir")
    if not work_dir:
        raise ValueError("prepare_copy requires editorial_work_dir")
    refs = references()
    assets = {}
    model = Gemini(
        os.environ.get("GEMINI_AUTHORING_MODEL") or "gemini-flash-latest",
        Path(work_dir) / "requests",
    )
    brief = "保留原文和封面的核心含义，分别撰写发布标题与封面标题。"
    style = choose_style(model, source, refs, assets, brief)
    draft = edit(model, source, refs, assets, brief, feedback, images, style=style)
    return {"source": source, "draft": draft.model_dump(mode="json"), "assets": {}}


def copy_preview(state, copy_bundle):
    """Render the original article and all proposed copy for human review."""
    package = state["publish_package"]
    draft = copy_bundle["draft"]
    tags = package.get("hashtags") or []
    pages = []
    for index, page in enumerate(draft["pages"], 1):
        items = "".join(f"<li>{escape(item['text'])}</li>" for item in page["items"])
        pages.append(f"<section><h3>第 {index} 页</h3><ul>{items}</ul></section>")
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        "<title>文案审核</title><style>body{font-family:sans-serif;max-width:800px;"
        "margin:2rem auto;padding:0 1rem;line-height:1.6}pre{white-space:pre-wrap;"
        "font:inherit;overflow-wrap:anywhere}li{white-space:pre-wrap}</style></head><body>"
        f"<h1>文案审核</h1><h2>原始标题</h2><p>{escape(package['title'])}</p>"
        f"<h2>完整正文</h2><pre>{escape(package['content'])}</pre>"
        f"<h2>话题</h2><p>{escape(' '.join(tags))}</p>"
        f"<h2>拟发布标题</h2><p>{escape(draft['publish_title'])}</p>"
        f"<h2>逐页文案</h2>{''.join(pages)}</body></html>"
    )


def revise_article(state):
    """Apply explicit article feedback before rerunning the shared compliance chain."""
    import json
    from langchain_core.messages import HumanMessage, SystemMessage

    package = state.get("publish_package")
    feedback = (state.get("editorial_feedback") or {}).get("findings")
    if (
        not isinstance(package, Mapping)
        or not isinstance(feedback, list)
        or not feedback
    ):
        raise ValueError(
            "article revision requires publish_package and feedback findings"
        )
    messages = [
        SystemMessage(
            content="根据用户反馈修改标题、封面文案和正文。保留主题与叙事，不添加未经证实的事实。仅返回 JSON，字段为 title、cover_copy、content、hashtags，hashtags 为字符串数组。"
        ),
        HumanMessage(
            content=json.dumps(
                {"copy": dict(package), "feedback": feedback},
                ensure_ascii=False,
                default=str,
            )
        ),
    ]
    model = get_model(state.get("content_provider") or None)
    result = None
    for _ in range(3):
        try:
            result = RevisedCopy.model_validate(_execute_revision(model, messages))
            if all(
                result.model_dump()[key] == package.get(key)
                for key in ("title", "cover_copy", "content", "hashtags")
            ):
                result = None
                raise ValueError("revised copy is unchanged")
            break
        except (ValueError, TypeError) as error:
            messages.append(
                HumanMessage(
                    content=f"格式错误或没有修改，请重新返回有效 JSON: {error}"
                )
            )
    if result is None:
        raise ValueError(
            "article reviser failed structured validation or returned unchanged copy"
        )
    revised = {**package, **result.model_dump()}
    return {
        **invalidate_visible_copy_artifacts(),
        "publish_package": revised,
        "r2_input_v4": revised,
        "copy_revised_hashtags_v4": result.hashtags,
        "copy_manual_content_budget_v4": True,
        "editorial_approvals": {},
        "editorial_artifacts": {},
        "editorial_feedback": {},
        "editorial_copy": {},
        "editorial_layout": {},
        "editorial_result": {},
        "editorial_attempts": 0,
        "current_node": "EDITORIAL_ARTICLE_REVISER",
    }
