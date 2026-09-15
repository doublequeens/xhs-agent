"""v5 Chromium paint-only repainter tests."""

from __future__ import annotations

import io

from PIL import Image

from src.rendering.v5_repaint import build_repaint_html, _sample_background, _pick_text_color, _fit_font_size
from src.schemas.v5 import TextRegionV5


def _solid_png(color: tuple[int, int, int], size: tuple[int, int] = (1080, 1440)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def test_background_sampling_from_solid_image():
    png = _solid_png((240, 230, 220))
    bg = _sample_background(png, 100, 200, 300, 80)
    assert bg.startswith("rgb(")
    # Close to the original color.
    parts = [int(x) for x in bg.strip("rgb()").split(",")]
    assert abs(parts[0] - 240) < 20
    assert abs(parts[1] - 230) < 20


def test_text_color_picks_dark_on_light_bg():
    assert _pick_text_color("rgb(255,255,255)") == "#1a1a1a"
    assert _pick_text_color("rgb(20,20,30)") == "#f5f5f5"


def test_font_size_fits_text_in_region():
    size = _fit_font_size("四个字的文本", 400, 60)
    assert 12 <= size <= 64
    # Very short text in a big region caps at 64.
    assert _fit_font_size("好", 800, 200) == 64
    # Empty or zero-size returns minimum.
    assert _fit_font_size("", 400, 60) == 16


def test_repaint_html_contains_image_and_patches():
    png = _solid_png((200, 200, 200))
    regions = (
        TextRegionV5(region_id="r1", fragment_ref="f1", x=80, y=100, width=400, height=60),
        TextRegionV5(region_id="r2", fragment_ref="f2", x=80, y=200, width=400, height=60),
    )
    html = build_repaint_html(png, regions, {"f1": "正确的文字内容", "f2": "另一段正确文字"})

    assert "data:image/png;base64," in html
    assert "正确的文字内容" in html
    assert "另一段正确文字" in html
    assert "left:80px" in html
    assert "top:100px" in html
    # HTML-escaped text
    assert "<script>" not in html


def test_repaint_html_escapes_html_in_fragment_text():
    png = _solid_png((100, 100, 100))
    regions = (TextRegionV5(region_id="r1", fragment_ref="f1", x=0, y=0, width=200, height=50),)
    html = build_repaint_html(png, regions, {"f1": '<script>alert("x")</script>'})
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
