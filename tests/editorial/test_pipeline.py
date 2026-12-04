import copy
import json
from argparse import Namespace

import pytest
from src.editorial import cli
from src.editorial.layout import Design, bind
from src.editorial.workflow import CopyDraft


@pytest.fixture
def draft():
    return CopyDraft.model_validate(
        {
            "reference_id": "ref1",
            "hierarchy": "clear",
            "alignment": "left",
            "focus": "title",
            "whitespace": "ample",
            "image_ratio": "none",
            "rhythm": "steady",
            "publish_title": "完整标题",
            "title_refs": ["s1"],
            "pages": [
                {
                    "id": "p1",
                    "task": "cover",
                    "items": [
                        {
                            "id": "title",
                            "kind": "title",
                            "text": "标题",
                            "source_refs": ["s1"],
                        },
                        {
                            "id": "subtitle",
                            "kind": "text",
                            "text": "原样保留\n第二行",
                            "source_refs": ["s2"],
                        },
                    ],
                },
                {
                    "id": "p2",
                    "task": "body",
                    "items": [
                        {
                            "id": "body",
                            "kind": "item",
                            "text": "① 第一步",
                            "source_refs": ["s2"],
                        }
                    ],
                },
            ],
        }
    )


@pytest.fixture
def design():
    def group(group_id, ids):
        return {
            "id": group_id,
            "kind": "stack",
            "x": 50,
            "y": 60,
            "width": 900,
            "gap": 20,
            "elements": [{"id": i} for i in ids],
        }

    return {
        "pages": [
            {
                "id": "p1",
                "background": "#ffffff",
                "groups": [group("g1", ["title", "subtitle"])],
            },
            {"id": "p2", "background": "#ffffff", "groups": [group("g2", ["body"])]},
        ]
    }


def make_spec(draft, design):
    return bind(
        draft,
        Design.model_validate(design),
        {"s1": "标题", "s2": "事实"},
        {"ref1"},
        set(),
    )


def content(spec):
    return [
        [
            (e.id, e.kind, e.text, e.source_refs)
            for g in p.groups
            for e in g.elements
            if e.kind != "image"
        ]
        for p in spec.pages
    ]


def test_bind_retains_approved_words_sources_and_order_through_geometry_changes(
    draft, design
):
    original = make_spec(draft, design)
    changed = copy.deepcopy(design)
    group = changed["pages"][0]["groups"][0]
    group.update(x=120, y=200, width=700, padding=20, background="#eeeeee")
    group["elements"] = group["elements"][:1]
    changed["pages"][0]["groups"].append(
        {
            "id": "g3",
            "kind": "step",
            "x": 70,
            "y": 700,
            "width": 700,
            "gap": 10,
            "elements": [{"id": "subtitle", "size": 44}],
        }
    )
    assert (
        content(original)
        == content(make_spec(draft, changed))
        == [
            [(e.id, e.kind, e.text, e.source_refs) for e in p.items]
            for p in draft.pages
        ]
    )


@pytest.mark.parametrize(
    "mutation",
    [
        lambda d: d["pages"].reverse(),
        lambda d: d["pages"][0]["groups"][0]["elements"].reverse(),
        lambda d: d["pages"][0]["groups"][0]["elements"].append({"id": "invented"}),
        lambda d: d["pages"][0]["groups"][0]["elements"].append(
            d["pages"][1]["groups"][0]["elements"].pop()
        ),
    ],
)
def test_bind_rejects_reordering_wrong_page_and_unknown_ids(draft, design, mutation):
    mutation(design)
    with pytest.raises(ValueError):
        make_spec(draft, design)


@pytest.fixture
def pipeline(tmp_path, monkeypatch, draft, design):
    article = tmp_path / "article.txt"
    article.write_text("标题\n事实", encoding="utf8")
    reference = tmp_path / "reference.png"
    reference.write_bytes(b"ref")
    out = tmp_path / "out"
    args = Namespace(
        article=article,
        out=out,
        asset=[],
        compare=None,
        scale=1,
        max_revisions=1,
        model="test",
        env_file=None,
        approved_copy=None,
        brief="",
    )
    monkeypatch.setattr(cli, "references", lambda: {"ref1": reference})
    monkeypatch.setattr(cli, "Gemini", lambda *args: object())
    monkeypatch.setattr(cli, "choose_style", lambda *args: draft)
    calls = []

    def edit(*args, **kwargs):
        calls.append("copy")
        return draft

    def design_pages(*args, **kwargs):
        calls.append("layout")
        return make_spec(draft, design)

    def render(spec, assets, current, scale):
        for folder in ("pages", "mobile"):
            (current / folder).mkdir()
            (current / folder / "p1.png").write_bytes(b"retained")
        (current / "contact-sheet.png").write_bytes(b"contact")
        return []

    monkeypatch.setattr(cli, "edit", edit)
    monkeypatch.setattr(cli, "design_pages", design_pages)
    monkeypatch.setattr(cli, "render", render)
    monkeypatch.setattr(cli, "gallery", lambda *args: None)
    return args, out, calls


@pytest.mark.parametrize(
    "layer,expected",
    [
        ("copy", ["copy", "layout", "copy", "layout"]),
        ("layout", ["copy", "layout", "layout"]),
    ],
)
def test_revision_routes_to_producing_layer_and_exhaustion_is_not_pass(
    pipeline, monkeypatch, layer, expected
):
    args, out, calls = pipeline
    monkeypatch.setattr(
        cli, "inspect", lambda *a: ([], [{"layer": layer, "message": "issue"}])
    )
    assert cli.run(args) == 2
    assert calls == expected
    result = json.loads((out / "qa.json").read_text())
    assert result["issues"] and "通过" not in result["status"]


def test_approved_copy_fact_issue_routes_to_human(pipeline, monkeypatch, draft):
    args, out, calls = pipeline
    approved = out.parent / "approved.json"
    approved.write_text(draft.model_dump_json(), encoding="utf8")
    args.approved_copy = approved
    monkeypatch.setattr(
        cli, "inspect", lambda *a: ([], [{"layer": "copy", "message": "missing fact"}])
    )
    assert cli.run(args) == 2
    assert calls == ["layout"]
    result = json.loads((out / "qa.json").read_text())
    assert "重新确认" in result["status"] and result["issues"]


def test_network_failure_after_render_preserves_last_candidate(pipeline, monkeypatch):
    args, out, calls = pipeline

    def fail(*args):
        raise ConnectionError("unavailable")

    monkeypatch.setattr(cli, "inspect", fail)
    with pytest.raises(ConnectionError):
        cli.run(args)
    assert (out / "pages" / "p1.png").read_bytes() == b"retained"
    assert (out / "contact-sheet.png").read_bytes() == b"contact"
    result = json.loads((out / "qa.json").read_text())
    assert result["error_type"] == "ConnectionError" and "中断" in result["status"]
