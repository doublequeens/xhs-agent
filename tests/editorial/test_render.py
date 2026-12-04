from pathlib import Path

from PIL import Image
import pytest
from playwright.sync_api import sync_playwright

from src.editorial.render import render


def spec(text="你好世界"):
    return {
        "style": "editorial",
        "publish_title": "示例",
        "pages": [
            {
                "id": "page-1",
                "task": "cover",
                "background": "#ffffff",
                "groups": [
                    {
                        "id": "group-1",
                        "x": 60,
                        "y": 80,
                        "width": 960,
                        "gap": 20,
                        "kind": "stack",
                        "elements": [
                            {
                                "id": "text-1",
                                "kind": "title",
                                "text": text,
                                "source_refs": ["source-1"],
                                "asset_id": None,
                                "font_id": "sans",
                                "size": 60,
                                "weight": 400,
                                "line_height": 1.3,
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


def browser_available():
    with sync_playwright() as p:
        return Path(p.chromium.executable_path).exists()


@pytest.mark.skipif(not browser_available(), reason="Chromium is not installed")
def test_render_outputs_readable_portable_page_and_real_images(tmp_path):
    issues = render(spec(), {}, tmp_path)
    assert issues == []
    assert "你好世界" in (tmp_path / "pages/page-1.html").read_text()
    assert "data:font/" in (tmp_path / "pages/page-1.html").read_text()
    assert Image.open(tmp_path / "pages/page-1.png").size == (1080, 1440)
    assert Image.open(tmp_path / "mobile/page-1.png").size == (360, 480)
    assert Image.open(tmp_path / "contact-sheet.png").width >= 360


@pytest.mark.skipif(not browser_available(), reason="Chromium is not installed")
def test_detects_actual_overflow_and_missing_glyph(tmp_path):
    data = spec("你好\U0001f984")
    data["pages"][0]["groups"][0]["y"] = 1430
    issues = render(data, {}, tmp_path)
    assert any(i["layer"] == "layout" and i["element_id"] == "text-1" for i in issues)
    assert any("glyph" in i["message"].lower() for i in issues)


@pytest.mark.skipif(not browser_available(), reason="Chromium is not installed")
def test_detects_overlap_and_bad_asset(tmp_path):
    data = spec()
    group = dict(data["pages"][0]["groups"][0])
    group["id"] = "group-2"
    group["elements"] = [dict(group["elements"][0], id="text-2")]
    data["pages"][0]["groups"].append(group)
    group["elements"].append(
        dict(
            group["elements"][0],
            id="image-1",
            kind="image",
            asset_id="missing",
            text="",
        )
    )
    issues = render(data, {}, tmp_path)
    assert any("overlap" in i["message"].lower() for i in issues)
    assert any(i["element_id"] == "image-1" for i in issues)


@pytest.mark.skipif(not browser_available(), reason="Chromium is not installed")
def test_image_is_embedded_decoded_and_renders_at_double_scale(tmp_path):
    image = tmp_path / "input.png"
    Image.new("RGB", (40, 30), "red").save(image)
    data = spec()
    data["pages"][0]["groups"][0]["elements"].append(
        {
            "id": "image-1",
            "kind": "image",
            "asset_id": "asset-1",
            "height": 300,
            "space_before": 0,
            "layer": 0,
        }
    )
    issues = render(data, {"asset-1": image}, tmp_path / "out", scale=2)
    assert issues == []
    assert "data:image/png;base64," in (tmp_path / "out/pages/page-1.html").read_text()
    assert Image.open(tmp_path / "out/pages/page-1.png").size == (2160, 2880)


@pytest.mark.skipif(not browser_available(), reason="Chromium is not installed")
def test_reports_visual_group_order_mismatch(tmp_path):
    data = spec()
    group = dict(data["pages"][0]["groups"][0], id="group-2", y=0)
    group["elements"] = [dict(group["elements"][0], id="text-2")]
    data["pages"][0]["groups"].append(group)
    issues = render(data, {}, tmp_path)
    assert any("order" in i["message"].lower() for i in issues)


def test_rejects_css_injection(tmp_path):
    data = spec()
    data["pages"][0]["background"] = "#fff;display:none"
    with pytest.raises(ValueError):
        render(data, {}, tmp_path)


@pytest.mark.skipif(not browser_available(), reason="Chromium is not installed")
def test_reports_invisible_text_from_screenshot(tmp_path):
    data = spec()
    data["pages"][0]["groups"][0]["elements"][0]["color"] = "#ffffff"
    issues = render(data, {}, tmp_path)
    assert any("pixels" in i["message"].lower() for i in issues)


@pytest.mark.skipif(not browser_available(), reason="Chromium is not installed")
def test_group_styling_and_background_visibility(tmp_path):
    data = spec()
    group = data["pages"][0]["groups"][0]
    group.update(padding=24, background="#222222", radius=16, accent="#ff0000")
    group["elements"][0]["color"] = "#222222"
    issues = render(data, {}, tmp_path)
    html = (tmp_path / "pages/page-1.html").read_text()
    assert "padding:24px" in html and "border-left:6px solid #ff0000" in html
    assert any("pixels" in i["message"].lower() for i in issues)


@pytest.mark.skipif(not browser_available(), reason="Chromium is not installed")
def test_accepts_validated_contract_model(tmp_path):
    from src.editorial.spec import CarouselLayoutSpec

    data = spec()
    data["style"] = {
        "reference_id": "ref-1",
        "hierarchy": "clear",
        "alignment": "left",
        "focus": "title",
        "whitespace": "ample",
        "image_ratio": "none",
        "rhythm": "even",
    }
    model = CarouselLayoutSpec.model_validate(data)
    assert render(model, {}, tmp_path) == []


@pytest.mark.skipif(not browser_available(), reason="Chromium is not installed")
def test_dom_evidence_records_approved_and_actual_text(tmp_path):
    import json

    data = spec("保湿\n步骤 ①")
    assert render(data, {}, tmp_path) == []
    evidence = json.loads((tmp_path / "dom.json").read_text(encoding="utf-8"))
    page = evidence["pages"][0]
    assert page["page_id"] == "page-1"
    assert page["approved"][0]["text"] == "保湿\n步骤 ①"
    assert page["dom"]["entries"][0]["text"] == "保湿\n步骤 ①"
    assert page["dom"]["entries"][0]["rect"]["width"] > 0
    assert page["fonts"]["text-1"]
    assert page["issues"] == []


@pytest.mark.skipif(not browser_available(), reason="Chromium is not installed")
def test_detects_dom_text_tampering_and_unowned_visible_text(tmp_path, monkeypatch):
    import json
    import src.editorial.render as renderer

    original = renderer._page_html

    def corrupt(*args):
        doc, issues = original(*args)
        doc = doc.replace("你好世界", "错误文字").replace(
            "</body>", "<p>未授权文字</p></body>"
        )
        return doc, issues

    monkeypatch.setattr(renderer, "_page_html", corrupt)
    issues = renderer.render(spec(), {}, tmp_path)
    assert any(
        i["layer"] == "layout" and "text" in i["message"].lower() for i in issues
    )
    assert any("unowned" in i["message"].lower() for i in issues)
    evidence = json.loads((tmp_path / "dom.json").read_text())
    assert evidence["pages"][0]["dom"]["unowned_text"][0]["text"] == "未授权文字"


@pytest.mark.skipif(not browser_available(), reason="Chromium is not installed")
def test_regular_and_bold_weights_use_distinct_real_font_pixels(tmp_path):
    data = spec("保湿修护")
    first = data["pages"][0]["groups"][0]
    second = dict(first, id="group-2", y=400)
    second["elements"] = [dict(first["elements"][0], id="text-2", weight=700)]
    data["pages"][0]["groups"].append(second)
    assert render(data, {}, tmp_path) == []
    image = Image.open(tmp_path / "pages/page-1.png").convert("RGB")
    assert (
        image.crop((60, 80, 600, 160)).tobytes()
        != image.crop((60, 400, 600, 480)).tobytes()
    )
    document = (tmp_path / "pages/page-1.html").read_text()
    assert "font-weight:400;font-display:block" in document
    assert "font-weight:700;font-display:block" in document


def test_dom_comparison_detects_missing_reordered_and_extra_elements():
    from src.editorial.render import _compare_dom

    data = spec()["pages"][0]
    expected = data["groups"][0]["elements"][0]
    probes = {
        "groups": [{"id": "group-1"}],
        "unowned_text": [],
        "entries": [
            {
                "group": "group-1",
                "id": "unexpected",
                "kind": expected["kind"],
                "text": expected["text"],
            }
        ],
    }
    _, issues = _compare_dom(data, probes)
    assert any(
        "IDs" in issue["message"] and issue["layer"] == "layout" for issue in issues
    )
    probes["entries"] = []
    _, issues = _compare_dom(data, probes)
    assert any("IDs" in issue["message"] for issue in issues)
