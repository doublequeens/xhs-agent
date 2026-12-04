from src.editorial.workflow import (
    paragraphs,
    copy_errors,
    changes,
    initial_kind,
    CopyDraft,
)


def candidate():
    return CopyDraft.model_validate(
        {
            "reference_id": "pink",
            "hierarchy": "标题突出",
            "alignment": "左齐",
            "focus": "步骤",
            "whitespace": "围绕一组",
            "image_ratio": "小插图",
            "rhythm": "先简后详",
            "publish_title": "怎样整理化妆包",
            "title_refs": ["s1"],
            "pages": [
                {
                    "id": "cover",
                    "task": "封面",
                    "items": [
                        {
                            "id": "title",
                            "kind": "title",
                            "text": "整理化妆包",
                            "source_refs": ["s1"],
                        }
                    ],
                }
            ],
        }
    )


def test_source_ids_stable_and_cover_not_truncated():
    assert paragraphs("原题\r\n\r\n正文。\n第二句。") == {
        "s1": "原题",
        "s2": "正文。",
        "s3": "第二句。",
    }
    draft = candidate()
    assert not copy_errors(draft, {"s1": "整理化妆包"}, {"pink"})
    draft.pages[0].items[0].text += "→"
    assert copy_errors(draft, {"s1": "整理化妆包"}, {"pink"})


def test_layout_repair_preserves_accepted_copy_and_fact_failures_route_to_editor():
    draft = candidate()
    assert initial_kind([{"layer": "layout", "message": "overlap"}]) == "layout"
    assert initial_kind([{"layer": "copy", "message": "missing condition"}]) == "copy"
    other = candidate()
    other.pages[0].items[0].text += "！"
    assert changes(draft, other)
