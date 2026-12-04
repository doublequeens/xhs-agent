import copy

import pytest
from pydantic import ValidationError
from src.editorial.spec import CarouselLayoutSpec


@pytest.fixture
def layout():
    return {
        "style": {
            "reference_id": "ref1",
            "hierarchy": "clear",
            "alignment": "left",
            "focus": "title",
            "whitespace": "ample",
            "image_ratio": "one third",
            "rhythm": "steady",
        },
        "publish_title": "A title",
        "pages": [
            {
                "id": "p1",
                "task": "cover",
                "background": "#ffffff",
                "groups": [
                    {
                        "id": "g1",
                        "kind": "stack",
                        "x": 80,
                        "y": 90,
                        "width": 920,
                        "gap": 20,
                        "elements": [
                            {
                                "id": "e1",
                                "kind": "title",
                                "text": "A title",
                                "source_refs": ["s1"],
                                "font_id": "bold",
                                "size": 48,
                                "weight": 700,
                                "line_height": 1.2,
                                "align": "left",
                                "color": "#111111",
                                "space_before": 0,
                                "layer": 0,
                            }
                        ],
                    }
                ],
            }
        ],
    }


def test_valid_spec_preserves_order_and_edited_copy_is_json_data(layout):
    spec = CarouselLayoutSpec.model_validate(layout)
    spec.check_inputs({"s1"}, {"ref1"}, set())
    assert spec.pages[0].groups[0].elements[0].text == "A title"
    assert spec.edited_copy()["pages"][0]["groups"][0]["elements"][0][
        "source_refs"
    ] == ["s1"]
    assert "properties" in CarouselLayoutSpec.model_json_schema()


@pytest.mark.parametrize(
    "mutation",
    [
        lambda x: x["pages"][0].update(background="red"),
        lambda x: x["pages"][0]["groups"][0].update(width=1200),
        lambda x: x["pages"][0]["groups"][0]["elements"][0].update(size=12),
        lambda x: x["pages"][0]["groups"][0]["elements"][0].update(text=""),
        lambda x: x["pages"][0]["groups"][0]["elements"][0].update(source_refs=[]),
        lambda x: x["pages"][0]["groups"][0]["elements"][0].update(kind="unknown"),
        lambda x: x["pages"][0]["groups"][0]["elements"][0].update(layer=999),
        lambda x: x["pages"].append(copy.deepcopy(x["pages"][0])),
        lambda x: x["pages"][0]["groups"][0]["elements"].append(
            copy.deepcopy(x["pages"][0]["groups"][0]["elements"][0])
        ),
        lambda x: x.update(unexpected=True),
    ],
)
def test_rejects_invalid_structure(layout, mutation):
    mutation(layout)
    with pytest.raises(ValidationError):
        CarouselLayoutSpec.model_validate(layout)


@pytest.mark.parametrize(
    "source_ids,reference_ids,asset_ids",
    [
        (set(), {"ref1"}, {"asset1"}),
        ({"s1"}, set(), {"asset1"}),
        ({"s1"}, {"ref1"}, set()),
    ],
)
def test_check_inputs_rejects_unknown_references(
    layout, source_ids, reference_ids, asset_ids
):
    elements = layout["pages"][0]["groups"][0]["elements"]
    elements.append({"id": "e2", "kind": "image", "asset_id": "asset1", "height": 300})
    with pytest.raises(ValueError):
        CarouselLayoutSpec.model_validate(layout).check_inputs(
            source_ids, reference_ids, asset_ids
        )


def test_image_requires_asset_and_height(layout):
    layout["pages"][0]["groups"][0]["elements"] = [{"id": "image", "kind": "image"}]
    with pytest.raises(ValidationError):
        CarouselLayoutSpec.model_validate(layout)


def test_known_image_asset_is_accepted_and_preserved(layout):
    layout["pages"][0]["groups"][0]["elements"].append(
        {"id": "image", "kind": "image", "asset_id": "asset1", "height": 300}
    )
    spec = CarouselLayoutSpec.model_validate(layout)
    spec.check_inputs({"s1"}, {"ref1"}, {"asset1"})
    assert (
        spec.edited_copy()["pages"][0]["groups"][0]["elements"][1]["asset_id"]
        == "asset1"
    )


def test_group_ids_are_unique_across_pages(layout):
    second = copy.deepcopy(layout["pages"][0])
    second["id"] = "p2"
    second["groups"][0]["elements"][0]["id"] = "e2"
    layout["pages"].append(second)
    with pytest.raises(ValidationError, match="duplicate group"):
        CarouselLayoutSpec.model_validate(layout)


def test_group_visual_options_have_safe_defaults_and_accept_colors(layout):
    group = CarouselLayoutSpec.model_validate(layout).pages[0].groups[0]
    assert (group.padding, group.background, group.radius, group.accent) == (
        0,
        None,
        0,
        None,
    )
    layout["pages"][0]["groups"][0].update(
        padding=24, background="#f0eedd", radius=12, accent="#aabbcc"
    )
    group = CarouselLayoutSpec.model_validate(layout).pages[0].groups[0]
    assert (group.padding, group.background, group.radius, group.accent) == (
        24,
        "#f0eedd",
        12,
        "#aabbcc",
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("padding", -1),
        ("padding", 101),
        ("radius", 101),
        ("background", "red"),
        ("accent", "#fff"),
    ],
)
def test_group_visual_options_reject_invalid_values(layout, field, value):
    layout["pages"][0]["groups"][0][field] = value
    with pytest.raises(ValidationError):
        CarouselLayoutSpec.model_validate(layout)


def test_rejects_excessive_page_count(layout):
    page = layout["pages"][0]
    layout["pages"] = []
    for i in range(19):
        clone = copy.deepcopy(page)
        clone["id"] = f"p{i}"
        clone["groups"][0]["id"] = f"g{i}"
        clone["groups"][0]["elements"][0]["id"] = f"e{i}"
        layout["pages"].append(clone)
    with pytest.raises(ValidationError):
        CarouselLayoutSpec.model_validate(layout)


def test_rejects_excessive_text(layout):
    layout["pages"][0]["groups"][0]["elements"][0]["text"] = "x" * 4001
    with pytest.raises(ValidationError):
        CarouselLayoutSpec.model_validate(layout)
