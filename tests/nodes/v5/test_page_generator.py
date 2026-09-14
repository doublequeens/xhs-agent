"""v5 page generator tests — prompt construction and conditioning order."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.nodes.v5.page_generator import (
    CANVAS_HEIGHT_V5,
    CANVAS_WIDTH_V5,
    _thumbnail,
    generate_page,
)
from src.schemas.v5 import AssetNeedQueryV5, PageBriefV5, canonical_sha256_v5


def _sealed(model_type, payload):
    staged = model_type.model_construct(**payload)
    digest = canonical_sha256_v5(
        staged.model_dump(mode="json", exclude={"canonical_sha256"}, exclude_none=True)
    )
    return model_type(**payload, canonical_sha256=digest)


def _photo_page() -> PageBriefV5:
    need = AssetNeedQueryV5(
        need_id="need-1",
        semantic_label="质地特写",
        english_query="skincare lotion texture close-up, no text",
    )
    return _sealed(
        PageBriefV5,
        dict(
            page_id="page-2", sequence=2, narrative_role="步骤示范", beat_ref="beat-2",
            page_kind="photo", density="medium",
            fragment_refs=("f1", "f2"), visual_priority=("f1",),
            asset_needs=(need,),
            content_atom_set_sha256="a" * 64, semantic_content_model_sha256="b" * 64,
        ),
    )


@dataclass
class FakeGenerated:
    data: bytes
    model: str = "gemini-3.1-flash-image"

    @property
    def bytes(self) -> bytes:
        return self.data


@dataclass
class FakeGateway:
    png: bytes
    calls: list[dict[str, Any]] = field(default_factory=list)

    def generate_image(self, request, policy=None):
        self.calls.append(
            {
                "prompt": request.payload["prompt"],
                "image_inputs": tuple(request.image_inputs),
                "width": request.payload["width"],
                "height": request.payload["height"],
            }
        )
        return FakeGenerated(self.png)


def _identity() -> dict[str, Any]:
    return {
        "run_id": "run-1", "run_mode": "shadow",
        "candidate_id": "candidate-1", "revision_id": "revision-1",
    }


def _tiny_png() -> bytes:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (64, 40), (200, 30, 40)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_prompt_carries_fragment_text_verbatim_and_reference_ordering():
    page = _photo_page()
    gateway = FakeGateway(b"generated-png")
    reference = b"reference-photo-bytes"
    prior = b"prior-page-png"

    png, evidence = generate_page(
        gateway=gateway,
        request_identity=_identity(),
        page=page,
        fragments_by_id={"f1": "第一步轻柔清洁", "f2": "第二步按压保湿"},
        art_direction="clean minimal",
        reference_images={"need-1": reference},
        prior_page_pngs=(prior,),
    )

    assert png == b"generated-png"
    (call,) = gateway.calls
    # Reference first, then prior thumbnails.
    assert call["image_inputs"] == (reference, prior)
    assert call["width"] == CANVAS_WIDTH_V5 and call["height"] == CANVAS_HEIGHT_V5
    assert "第一步轻柔清洁" in call["prompt"]
    assert "第二步按压保湿" in call["prompt"]
    assert "clean minimal" in call["prompt"]
    # Evidence chain binds prompt, references, prior pages and the png.
    import hashlib

    assert evidence.reference_image_sha256s == (hashlib.sha256(reference).hexdigest(),)
    assert evidence.prior_thumbnail_sha256s == (hashlib.sha256(prior).hexdigest(),)
    assert evidence.generated_png_sha256 == hashlib.sha256(png).hexdigest()
    assert evidence.prompt_sha256 == hashlib.sha256(call["prompt"].encode()).hexdigest()


def test_unknown_fragment_reference_fails_closed():
    page = _photo_page()
    try:
        generate_page(
            gateway=FakeGateway(b"x"),
            request_identity=_identity(),
            page=page,
            fragments_by_id={"f1": "只有一"},
            art_direction="style",
            reference_images={},
            prior_page_pngs=(),
        )
    except ValueError as error:
        assert "unknown fragment" in str(error)
    else:
        raise AssertionError("expected failure for unknown fragment")


def test_thumbnail_downscales():
    thumb = _thumbnail(_tiny_png(), max_edge=16)
    import io

    from PIL import Image

    with Image.open(io.BytesIO(thumb)) as image:
        assert max(image.width, image.height) <= 16
