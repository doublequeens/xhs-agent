"""v5 Gemini-based text correction: the model fixes its own output.

Instead of locally painting a patch over mismatched regions (which breaks
visual coherence — wrong font, wrong background), we send the original page
back to the image model with the correct text and ask it to edit ONLY the
text regions. Same model, same style, seamless correction.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from src.schemas.v5 import TextRegionV5


def build_correction_prompt(
    regions: tuple[TextRegionV5, ...],
    texts: Mapping[str, str],
) -> str:
    """Compose an edit prompt that lists each mismatched region and its correct text."""

    lines = [
        "Edit this page image to correct the text errors listed below.",
        "For each item, replace ONLY the text at the described location with the",
        "exact corrected text. Keep everything else in the image exactly the same:",
        "the layout, colors, illustrations, photos, fonts, and style must not change.",
        "",
    ]
    for index, region in enumerate(regions, start=1):
        text = texts.get(region.fragment_ref, "")
        if not text:
            continue
        lines.append(f"{index}. At approximately x={region.x}, y={region.y} "
                     f"(width={region.width}, height={region.height}): "
                     f"replace the existing text with exactly: 「{text}」")
    lines.append("")
    lines.append("Output the corrected page image at the same resolution.")
    return "\n".join(lines)


def correct_page_text(
    *,
    gateway: Any,
    request_identity: Mapping[str, Any],
    page_id: str,
    png_bytes: bytes,
    regions: tuple[TextRegionV5, ...],
    texts: Mapping[str, str],
    policy: Any | None = None,
) -> bytes:
    """Send the page back to the image model for text-only correction.

    The original PNG is passed as an image input; the model edits it to fix
    the listed text errors while preserving all visual properties.
    """

    from src.visual_ai.protocols import InvocationRequest

    prompt = build_correction_prompt(regions, texts)
    # Text corrections get their own revision identity so they don't
    # exhaust the main candidate's attempt budget (run: 14 calls hit the
    # ceiling with generation + correction combined).
    correction_revision = f"{request_identity['revision_id']}-fix-{page_id}"
    request = InvocationRequest(
        run_id=request_identity["run_id"],
        run_mode=request_identity["run_mode"],
        candidate_id=request_identity["candidate_id"],
        revision_id=correction_revision,
        parent_revision_id=request_identity.get("parent_revision_id"),
        node="text_correction",
        page_ids=(page_id,),
        operation_kind="image_generation",
        payload={
            "prompt": prompt,
            "width": 1080,
            "height": 1440,
            "correction_page_id": page_id,
            "correction_fragment_refs": tuple(r.fragment_ref for r in regions),
        },
        image_inputs=(png_bytes,),
    )
    from src.visual_ai.protocols import InvocationPolicy

    effective_policy = policy or InvocationPolicy(
        deadline_seconds=300.0,
        candidate_attempt_ceiling=100,
    )
    result = gateway.generate_image(request, effective_policy)
    return result.bytes if hasattr(result, "bytes") else result.data


__all__ = ["build_correction_prompt", "correct_page_text"]
