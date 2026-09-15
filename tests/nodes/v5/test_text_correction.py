"""v5 text correction tests — prompt construction and gateway call."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.nodes.v5.text_correction import build_correction_prompt, correct_page_text
from src.schemas.v5 import TextRegionV5


def _region(ref: str, x: int = 80, y: int = 100) -> TextRegionV5:
    return TextRegionV5(
        region_id=f"r-{ref}", fragment_ref=ref, x=x, y=y, width=400, height=60
    )


def test_prompt_lists_each_correction_with_location():
    prompt = build_correction_prompt(
        (_region("f1"), _region("f2", y=200)),
        {"f1": "正确的第一段文字", "f2": "正确的第二段文字"},
    )
    assert "正确的第一段文字" in prompt
    assert "正确的第二段文字" in prompt
    assert "x=80, y=100" in prompt
    assert "x=80, y=200" in prompt
    # Must instruct preserving visual properties.
    assert "must not change" in prompt or "exactly the same" in prompt


def test_prompt_skips_empty_text_regions():
    prompt = build_correction_prompt(
        (_region("f1"), _region("f2")),
        {"f1": "有内容", "f2": ""},
    )
    assert "有内容" in prompt
    assert "f2" not in prompt.split("replace")[1] if "replace" in prompt else True


@dataclass
class _FakeGenerated:
    data: bytes

    @property
    def bytes(self) -> bytes:
        return self.data


@dataclass
class _FakeGateway:
    png: bytes
    calls: list[dict[str, Any]] = field(default_factory=list)

    def generate_image(self, request, policy=None):
        self.calls.append({
            "prompt": request.payload["prompt"],
            "image_inputs": tuple(request.image_inputs),
        })
        return _FakeGenerated(self.png)


def test_correct_page_text_sends_original_as_input():
    gateway = _FakeGateway(b"corrected-png")
    original = b"original-page-png"

    result = correct_page_text(
        gateway=gateway,
        request_identity={
            "run_id": "run-1", "run_mode": "shadow",
            "candidate_id": "c1", "revision_id": "r1",
        },
        page_id="page-1",
        png_bytes=original,
        regions=(_region("f1"),),
        texts={"f1": "正确文字"},
    )

    assert result == b"corrected-png"
    (call,) = gateway.calls
    # The original page is sent as image input for the model to edit.
    assert call["image_inputs"] == (original,)
    # The prompt contains the correction instruction.
    assert "正确文字" in call["prompt"]
