import pytest
from src.editorial.amend import Correction, apply_corrections
from tests.editorial.test_workflow import candidate


def test_corrections_only_update_requested_ids_and_verified_citations():
    draft = candidate()
    edits = [Correction(id="title", text="化妆包怎么收", source_refs=["s1"])]
    fixed = apply_corrections(
        draft, edits, {"title": "保留完整语义"}, {"s1": "整理化妆包"}, {"pink"}
    )
    assert fixed.pages[0].items[0].text == "化妆包怎么收"
    assert draft.pages[0].items[0].text == "整理化妆包"
    with pytest.raises(ValueError):
        apply_corrections(
            draft, edits, {"other": "elsewhere"}, {"s1": "原文"}, {"pink"}
        )
    with pytest.raises(ValueError):
        apply_corrections(
            draft,
            [edits[0].model_copy(update={"source_refs": ["s2"]})],
            {"title": "feedback"},
            {"s1": "原文"},
            {"pink"},
        )
