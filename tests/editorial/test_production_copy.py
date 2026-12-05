import copy
import json

import pytest

from src.editorial import production_copy


class FakeGemini:
    calls = []

    def __init__(self, model, directory):
        self.model = model
        self.directory = directory

    def ask(self, stage, prompt, context, images, schema):
        self.calls.append((stage, copy.deepcopy(context), list(images)))
        style = dict(
            reference_id=images[0][0].split("/", 1)[1],
            hierarchy="a",
            alignment="b",
            focus="c",
            whitespace="d",
            image_ratio="e",
            rhythm="f",
        )
        if stage == "style":
            return schema.model_validate(style)
        return schema.model_validate(
            {
                **style,
                "publish_title": "编辑后的发布标题",
                "title_refs": ["title"],
                "pages": [
                    {
                        "id": "p1",
                        "task": "cover",
                        "items": [
                            {
                                "id": "i1",
                                "kind": "title",
                                "text": "不同的封面标题",
                                "source_refs": ["cover_copy"],
                            }
                        ],
                    },
                    {
                        "id": "p2",
                        "task": "body",
                        "items": [
                            {
                                "id": "i2",
                                "kind": "text",
                                "text": "正文选文<script>",
                                "source_refs": ["s1"],
                            }
                        ],
                    },
                ],
            }
        )


@pytest.fixture
def state(tmp_path):
    return {
        "editorial_work_dir": str(tmp_path),
        "publish_package": {
            "title": "原始标题 <title>",
            "cover_copy": "封面原意",
            "content": "第一行\n\n第二行 & 内容",
            "hashtags": ["#护肤", "#安全"],
            "topic": "主题",
            "angle": "角度",
            "target_group": "人群",
            "core_pain": "需求",
        },
    }


def test_prepare_uses_full_immutable_source_and_reference_photos(monkeypatch, state):
    monkeypatch.setattr(production_copy, "Gemini", FakeGemini)
    before = copy.deepcopy(state)
    FakeGemini.calls.clear()
    bundle = production_copy.prepare_copy(state)
    assert state == before
    assert bundle["source"]["title"] == "原始标题 <title>"
    assert bundle["source"]["cover_copy"] == "封面原意"
    assert bundle["source"]["content"] == "第一行\n\n第二行 & 内容"
    assert bundle["source"]["s1"] == "第一行"
    assert bundle["source"]["s2"] == "第二行 & 内容"
    assert "core_pain" not in bundle["source"]
    assert bundle["draft"]["publish_title"] == "编辑后的发布标题"
    assert bundle["draft"]["pages"][0]["items"][0]["text"] == "不同的封面标题"
    assert all(
        path.is_file()
        for label, path in FakeGemini.calls[0][2]
        if label.startswith("reference/")
    )
    assert FakeGemini.calls[0][2]
    json.dumps(bundle, ensure_ascii=False)


def test_feedback_is_sent_to_editor_and_preview_escapes_every_section(
    monkeypatch, state
):
    monkeypatch.setattr(production_copy, "Gemini", FakeGemini)
    FakeGemini.calls.clear()
    feedback = {"request": "保留重点 & 删除重复"}
    bundle = production_copy.prepare_copy(state, feedback)
    assert FakeGemini.calls[-1][1]["revision"] == feedback
    html = production_copy.copy_preview(state, bundle)
    for value in [
        "原始标题 &lt;title&gt;",
        "第一行",
        "第二行 &amp; 内容",
        "#护肤",
        "#安全",
        "编辑后的发布标题",
        "不同的封面标题",
        "正文选文&lt;script&gt;",
    ]:
        assert value in html
    assert "<script>" not in html


def test_missing_content_is_rejected_before_model_call(monkeypatch, state):
    monkeypatch.setattr(production_copy, "Gemini", FakeGemini)
    state["publish_package"]["content"] = ""
    with pytest.raises(ValueError, match="content"):
        production_copy.prepare_copy(state)


def test_feedback_images_are_passed_to_model_without_paths_in_context(
    monkeypatch, state, tmp_path
):
    monkeypatch.setattr(production_copy, "Gemini", FakeGemini)
    FakeGemini.calls.clear()
    image = tmp_path / "candidate.png"
    image.write_bytes(b"candidate")
    production_copy.prepare_copy(
        state,
        {
            "request": "调整文字",
            "images": [{"label": "previous/candidate", "path": str(image)}],
        },
    )
    _, context, images = FakeGemini.calls[-1]
    assert ("previous/candidate", image) in images
    assert context["revision"] == {"request": "调整文字"}
    assert str(image) not in json.dumps(context, ensure_ascii=False)


def test_revise_article_restarts_compliance_and_clears_approval(monkeypatch, state):
    from types import SimpleNamespace

    messages = []
    revised = {
        "title": "新标题",
        "cover_copy": "新封面",
        "content": "修订正文",
        "hashtags": ["#新话题"],
    }
    monkeypatch.setattr(
        production_copy,
        "get_model",
        lambda *_: SimpleNamespace(execute=lambda m: (messages.extend(m) or revised)),
    )
    state.update(
        editorial_feedback={"findings": [{"message": "正文：强调保湿"}]},
        editorial_approvals={"copy": "approved"},
        editorial_artifacts={"copy": "old"},
        editorial_copy={"draft": "old"},
        editorial_layout={"spec": "old"},
        editorial_result={"pages": "old"},
    )
    result = production_copy.revise_article(state)
    assert "正文：强调保湿" in str(messages)
    assert result["r2_input_v4"]["content"] == "修订正文"
    assert result["r2_input_v4"]["title"] == "新标题"
    assert result["copy_revised_hashtags_v4"] == ["#新话题"]
    assert result["copy_manual_content_budget_v4"] is True
    for key in (
        "editorial_approvals",
        "editorial_artifacts",
        "editorial_feedback",
        "editorial_copy",
        "editorial_layout",
        "editorial_result",
    ):
        assert not result[key]
    assert state["publish_package"]["content"] == "第一行\n\n第二行 & 内容"


def test_revised_article_flows_through_r2_hashtags_and_assembler(monkeypatch, state):
    from types import SimpleNamespace
    from src.nodes import (
        node_i_r2_compliance as r2,
        node_k_hashtag_seo as hashtag,
        node_o_assembler as assembler,
    )
    from tests.dynamic_visual.golden_fixtures import (
        all_case_ids,
        load_case,
        _build_r2_output,
    )
    from tests.nodes.test_publish_metadata import _assembler_state

    previous = _build_r2_output(load_case(all_case_ids()[0]))
    base = _assembler_state(focus_keyword="", focus_keyword_cli_present=False)
    state.update(base)
    state.update(
        editorial_workflow_version="editorial_carousel_v1",
        editorial_feedback={"findings": [{"message": "正文：更清楚"}]},
        decision_output=SimpleNamespace(
            normalized_input=SimpleNamespace(
                r2_input=None, hashtag_input=base["final_content"]
            )
        ),
        r2_output=previous,
    )
    revised = {
        "title": "修订标题",
        "cover_copy": "修订封面",
        "content": "修订后的正文",
        "hashtags": ["#新话题"],
    }
    monkeypatch.setattr(
        production_copy,
        "get_model",
        lambda *_: SimpleNamespace(execute=lambda _: revised),
    )
    state.update(production_copy.revise_article(state))
    snapshot = previous.content_snapshot.model_copy(
        update={
            "revised_title": revised["title"],
            "revised_md": revised["content"],
            "best_cover_copy": revised["cover_copy"],
        }
    )
    checked = previous.model_copy(update={"content_snapshot": snapshot})
    monkeypatch.setattr(r2, "compose_prompt_for_state", lambda *_: "test")
    monkeypatch.setattr(
        r2,
        "get_model",
        lambda *_: SimpleNamespace(execute=lambda _: checked.model_dump()),
    )
    state.update(r2.r2_compliance_node(state))
    monkeypatch.setattr(hashtag, "compose_prompt_for_state", lambda *_: "test")
    monkeypatch.setattr(
        hashtag,
        "get_model",
        lambda: SimpleNamespace(execute=lambda _: {"hashtags": ["#模型话题"]}),
    )
    state.update(hashtag.hashtag_node(state))
    monkeypatch.setattr(assembler, "compose_prompt_for_state", lambda *_: "test")
    monkeypatch.setattr(
        assembler,
        "get_model",
        lambda: SimpleNamespace(
            execute=lambda _: {"images": [], "hashtags": ["#模型话题"], "notes": []}
        ),
    )
    package = assembler.assembler_node(state)["publish_package"]
    assert (
        package["title"],
        package["cover_copy"],
        package["content"],
        package["hashtags"],
    ) == ("修订标题", "修订封面", "修订后的正文", ["#新话题"])
