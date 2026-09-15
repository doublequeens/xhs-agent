"""Chromium paint-only repainter for v5 post-generation QA.

Spec: docs/superpowers/specs/2026-09-14-llm-scene-v5-full-page-generative-design.md

The generative stage owns the visual design; this layer is only the "eraser":
when the multimodal readback detects text mismatches with located regions,
the repainter covers each mismatched region with a background-matched patch
and paints the correct atom text on top using Chromium. It makes no layout
decisions — position, size and text come from the verification's region data
and the ContentAtomSet fragments.
"""

from __future__ import annotations

import base64
import io
from collections.abc import Mapping
from typing import Any

from PIL import Image

from src.schemas.v5 import TextRegionV5

# Painted text uses the same CJK-safe system font stack as the v4 renderer.
_FONT_STACK = "'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', sans-serif"






def _sample_background(png_bytes: bytes, x: int, y: int, w: int, h: int) -> str:
    """Sample the dominant edge color around a region for the patch fill."""

    with Image.open(io.BytesIO(png_bytes)) as image:
        image.load()
        if image.mode != "RGB":
            image = image.convert("RGB")
        # Sample a thin border ring around the region.
        ring_w = max(2, w // 8)
        samples: list[tuple[int, int, int]] = []
        for px in range(max(0, x - ring_w), min(image.width, x + w + ring_w), max(1, ring_w // 2)):
            for py in (max(0, y - ring_w), min(image.height - 1, y + h + ring_w)):
                if 0 <= px < image.width and 0 <= py < image.height:
                    samples.append(image.getpixel((px, py)))
        for py in range(max(0, y - ring_w), min(image.height, y + h + ring_w), max(1, ring_w // 2)):
            for px in (max(0, x - ring_w), min(image.width - 1, x + w + ring_w)):
                if 0 <= px < image.width and 0 <= py < image.height:
                    samples.append(image.getpixel((px, py)))
        if not samples:
            return "#ffffff"
        r = sum(s[0] for s in samples) // len(samples)
        g = sum(s[1] for s in samples) // len(samples)
        b = sum(s[2] for s in samples) // len(samples)
        return f"rgb({r},{g},{b})"


def _pick_text_color(bg: str) -> str:
    """High-contrast text color against the sampled background."""

    parts = bg.strip("rgb()").split(",")
    try:
        r, g, b = int(parts[0]), int(parts[1]), int(parts[2])
    except (ValueError, IndexError):
        return "#1a1a1a"
    luminance = 0.299 * r + 0.587 * g + 0.114 * b
    return "#1a1a1a" if luminance > 140 else "#f5f5f5"


def _fit_font_size(text: str, width: int, height: int) -> int:
    """Largest font size that fits the text in the region (single-line heuristic)."""

    if not text or width <= 0 or height <= 0:
        return 16
    char_width = max(1, int(width / max(1, len(text))))
    line_height = max(1, int(height / 1.3))
    return max(12, min(64, char_width, line_height))


def build_repaint_html(
    png_bytes: bytes,
    regions: tuple[TextRegionV5, ...],
    texts: Mapping[str, str],
) -> str:
    """Compose the repaint overlay HTML."""

    with Image.open(io.BytesIO(png_bytes)) as image:
        width, height = image.size
    patches = []
    for region in regions:
        text = texts.get(region.fragment_ref, "")
        if not text:
            continue
        bg = _sample_background(png_bytes, region.x, region.y, region.width, region.height)
        color = _pick_text_color(bg)
        font_size = _fit_font_size(text, region.width, region.height)
        safe_text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        patches.append(
            f'<div class="patch" style="left:{region.x}px;top:{region.y}px;'
            f'width:{region.width}px;height:{region.height}px;background:{bg};">'
            f'<span style="font-size:{font_size}px;color:{color};">{safe_text}</span></div>'
        )
    img_b64 = base64.b64encode(png_bytes).decode("ascii")
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8"><style>'
        '*{margin:0;padding:0;box-sizing:border-box;}'
        f'body{{width:{width}px;height:{height}px;position:relative;overflow:hidden;}}'
        '.base{position:absolute;top:0;left:0;width:100%;height:100%;}'
        '.patch{position:absolute;display:flex;align-items:center;justify-content:center;overflow:hidden;}'
        f'.patch span{{font-family:{_FONT_STACK};line-height:1.3;text-align:center;word-break:break-all;}}'
        '</style></head><body>'
        f'<img class="base" src="data:image/png;base64,{img_b64}" />'
        + "\n".join(patches) +
        '</body></html>'
    )


class ChromiumRepainter:
    """Production repainter using Playwright headless Chromium."""

    def __init__(self) -> None:
        self._playwright = None
        self._browser = None
        self._page = None

    def __enter__(self):
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch()
        self._page = self._browser.new_page()
        return self

    def __exit__(self, *args):
        if self._page:
            self._page.close()
        if self._browser:
            self._browser.close()
        if self._playwright:
            self._playwright.stop()

    def repaint(self, png_bytes: bytes, regions: tuple[TextRegionV5, ...], texts: Mapping[str, str]) -> bytes:
        if not regions:
            return png_bytes
        if self._page is None:
            raise RuntimeError("ChromiumRepainter used before __enter__")
        html = build_repaint_html(png_bytes, regions, texts)
        self._page.set_content(html, wait_until="load")
        return self._page.screenshot(type="png", full_page=True)


__all__ = ["ChromiumRepainter", "build_repaint_html"]
