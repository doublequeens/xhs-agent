"""v5 post-generation multimodal QA (Q2').

Spec: docs/superpowers/specs/2026-09-14-llm-scene-v5-full-page-generative-design.md

The generator's own model re-reads each page: every text block must match
its ContentAtomSet fragment verbatim, with located regions for repair.
Failures walk the ladder: local repaint (Chromium paints only the located
text regions) -> whole-page regeneration -> typed revision. A page only
enters the publish package with a text-verified green light.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict

from src.schemas.v5 import (
    PageBriefSetV5,
    PageTextVerificationV5,
    PostGenerationIssueV5,
    PostGenerationQAResultV5,
    TextRegionV5,
    validate_persisted_contract_v5,
)

_CURRENT_NODE = "V5_POST_QA"
_NEXT_ROUTE = "visual_critic"
_FAIL_ROUTE = "page_generator"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ReadbackReportV5(BaseModel):
    """Multimodal readback output for one page (untrusted, gate-parsed)."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=False)

    page_id: str
    read_blocks: tuple[Mapping[str, Any], ...] = ()


class Repainter:
    """Local text-region repaint seam (production: Chromium paint-only)."""

    def repaint(self, png_bytes: bytes, regions: tuple[TextRegionV5, ...], texts: Mapping[str, str]) -> bytes:
        raise NotImplementedError("repaint requires an injected painter")


def _compare_page(
    page: Any,
    fragments_by_id: Mapping[str, str],
    readback: ReadbackReportV5,
    png_sha: str,
) -> tuple[PageTextVerificationV5, tuple[PostGenerationIssueV5, ...]]:
    from src.nodes.v5.page_planning import _sealed_v5

    read_texts: dict[str, str] = {}
    regions: list[TextRegionV5] = []
    for index, block in enumerate(readback.read_blocks):
        ref = str(block.get("fragment_ref", ""))
        text = str(block.get("text", ""))
        region = block.get("region")
        if ref in fragments_by_id and isinstance(region, Mapping):
            regions.append(
                TextRegionV5(
                    region_id=f"region-{index}",
                    fragment_ref=ref,
                    x=int(region.get("x", 0)),
                    y=int(region.get("y", 0)),
                    width=int(region.get("width", 0)),
                    height=int(region.get("height", 0)),
                )
            )
        read_texts[ref] = text
    matched: list[str] = []
    mismatched: list[str] = []
    for ref in page.fragment_refs:
        expected = fragments_by_id.get(ref)
        actual = read_texts.get(ref)
        if actual is not None and actual.strip() == (expected or "").strip():
            matched.append(ref)
        else:
            mismatched.append(ref)
    exact = not mismatched
    verification = _sealed_v5(
        PageTextVerificationV5,
        {
            "page_id": page.page_id,
            "verified_png_sha256": png_sha,
            "exact_match": exact,
            "matched_fragment_refs": tuple(matched),
            "mismatched_fragment_refs": tuple(mismatched),
            "text_regions": tuple(regions),
        },
    )
    issues = tuple(
        PostGenerationIssueV5(
            code="TEXT_MISMATCH",
            page_id=page.page_id,
            message=f"fragment {ref} readback differs from the atom text",
            fragment_ref=ref,
        )
        for ref in mismatched
    )
    return verification, issues


def verify_page(
    *,
    page: Any,
    png_bytes: bytes,
    fragments_by_id: Mapping[str, str],
    readback: ReadbackReportV5,
) -> tuple[PageTextVerificationV5, tuple[PostGenerationIssueV5, ...]]:
    return _compare_page(page, fragments_by_id, readback, _sha256(png_bytes))


def _regions_for(page: Any, verification: PageTextVerificationV5) -> tuple[TextRegionV5, ...]:
    return tuple(
        region
        for region in verification.text_regions
        if region.fragment_ref in page.fragment_refs
    )


def post_qa_node(
    state: Mapping[str, Any],
    *,
    readback_fn: Any,
    repainter: Repainter | None = None,
    max_regenerations: int = 1,
) -> dict[str, Any]:
    """Verify every generated page; repaint mismatched regions when possible.

    ``readback_fn(page, png_bytes) -> ReadbackReportV5`` is the multimodal
    readback seam. When a page mismatches and located regions cover every
    mismatched fragment, the repainter repaints only those regions and the
    page is re-verified once; a second failure flags whole-page regeneration
    (up to ``max_regenerations`` handled by the caller's ladder wiring).
    """

    if not isinstance(state, Mapping):
        raise ValueError("v5 post QA requires state")
    page_set = validate_persisted_contract_v5(state.get("v5_page_brief_set"), PageBriefSetV5)
    semantic_model = state.get("semantic_content_model", state.get("semantic_model"))
    fragments_by_id = {f.fragment_id: f.exact_text for f in semantic_model.fragments}
    pages_png: Mapping[str, bytes] = state.get("v5_page_pngs") or {}

    verifications: list[PageTextVerificationV5] = []
    all_issues: list[PostGenerationIssueV5] = []
    final_pngs: dict[str, bytes] = dict(pages_png)
    for page in page_set.pages:
        png = final_pngs.get(page.page_id)
        if png is None:
            all_issues.append(
                PostGenerationIssueV5(
                    code="GENERATION_FAILED",
                    page_id=page.page_id,
                    message="page png missing from generation output",
                )
            )
            continue
        readback = readback_fn(page, png)
        verification, issues = verify_page(
            page=page, png_bytes=png, fragments_by_id=fragments_by_id, readback=readback
        )
        if not verification.exact_match and repainter is not None:
            regions = _regions_for(page, verification)
            mismatched = set(verification.mismatched_fragment_refs)
            if mismatched and {r.fragment_ref for r in regions} >= mismatched:
                repainted = repainter.repaint(
                    png, regions, {r.fragment_ref: fragments_by_id[r.fragment_ref] for r in regions}
                )
                second = readback_fn(page, repainted)
                verification, issues = verify_page(
                    page=page, png_bytes=repainted, fragments_by_id=fragments_by_id, readback=second
                )
                final_pngs[page.page_id] = repainted
        verifications.append(verification)
        all_issues.extend(issues)

    from src.nodes.v5.page_planning import _sealed_v5

    passed = bool(verifications) and all(v.exact_match for v in verifications) and not all_issues
    result = _sealed_v5(
        PostGenerationQAResultV5,
        {
            "passed": passed,
            "pages": tuple(verifications),
            "issues": tuple(all_issues),
            "content_atom_set_sha256": page_set.content_atom_set_sha256,
            "page_brief_set_sha256": page_set.canonical_sha256,
        },
    )
    route = _NEXT_ROUTE if passed else _FAIL_ROUTE
    return {
        "v5_post_qa_result": result,
        "v5_page_pngs": final_pngs,
        "post_qa_route": route,
        "route": route,
        "visual_route": route,
        "current_node": _CURRENT_NODE,
    }


__all__ = [
    "ReadbackReportV5",
    "Repainter",
    "post_qa_node",
    "verify_page",
]
