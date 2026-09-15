"""v5 review workspace and publish attestation.

Builds a local review directory (pages + contact sheet + metadata) from the
v5 generation output, and assembles the traceable attestation from the
per-page generation evidence chain.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from src.schemas.v5 import (
    PageBriefSetV5,
    PostGenerationQAResultV5,
    PageGenerationRecordV5,
    validate_persisted_contract_v5,
)

_CURRENT_NODE = "V5_REVIEW_WORKSPACE"
_NEXT_ROUTE = "human_review"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_v5_review_workspace(
    *,
    state: Mapping[str, Any],
    output_root: Path,
) -> dict[str, Any]:
    """Persist the v5 pages and metadata to a review directory."""

    page_set = validate_persisted_contract_v5(state.get("v5_page_brief_set"), PageBriefSetV5)
    qa = validate_persisted_contract_v5(state.get("v5_post_qa_result"), PostGenerationQAResultV5)
    pages_png: Mapping[str, bytes] = state.get("v5_page_pngs") or {}
    run_id = state["run_id"]

    review_dir = output_root / run_id / "v5_review"
    pages_dir = review_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)

    page_records = []
    for index, page in enumerate(page_set.pages, start=1):
        png = pages_png[page.page_id]
        png_path = pages_dir / f"{index:02d}-{page.page_id}.png"
        png_path.write_bytes(png)
        page_records.append({
            "page_id": page.page_id,
            "sequence": index,
            "page_kind": page.page_kind,
            "narrative_role": page.narrative_role,
            "png_path": str(png_path),
            "png_sha256": _sha256(png),
            "fragment_count": len(page.fragment_refs),
        })

    # Contact sheet
    try:
        import io

        from PIL import Image

        images = []
        for page in page_set.pages:
            img = Image.open(io.BytesIO(pages_png[page.page_id]))
            img.thumbnail((360, 480))
            images.append(img)
        if images:
            w = sum(img.width for img in images) + 10 * (len(images) - 1)
            h = max(img.height for img in images)
            sheet = Image.new("RGB", (w, h), (240, 240, 240))
            x = 0
            for img in images:
                sheet.paste(img, (x, 0))
                x += img.width + 10
            sheet_path = review_dir / "contact-sheet.png"
            sheet.save(sheet_path)
    except ImportError:
        sheet_path = None

    index_payload = {
        "workflow_version": "llm_scene_v5",
        "run_id": run_id,
        "page_count": page_set.page_count,
        "post_qa_passed": qa.passed,
        "pages": page_records,
        "contact_sheet": str(sheet_path) if sheet_path else None,
    }
    (review_dir / "index.json").write_text(
        json.dumps(index_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Minimal HTML index for quick browsing
    html_items = "\n".join(
        f'<div class="page"><img src="pages/{r["png_path"].split("/")[-1]}" '
        f'alt="{r["page_id"]}" /><p>{r["sequence"]}. {r["narrative_role"]} ({r["page_kind"]})</p></div>'
        for r in page_records
    )
    (review_dir / "index.html").write_text(
        f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>v5 Review</title>
<style>body{{font-family:sans-serif;background:#f5f5f5;padding:20px;}}
.page{{display:inline-block;margin:10px;text-align:center;}}
.page img{{max-width:300px;border:1px solid #ddd;border-radius:8px;}}
p{{font-size:14px;color:#333;}}</style></head>
<body><h1>v5 Shadow Review — {run_id}</h1>{html_items}</body></html>""",
        encoding="utf-8",
    )

    return {
        "v5_review_dir": str(review_dir),
        "v5_review_index": str(review_dir / "index.html"),
        "v5_review_index_json": str(review_dir / "index.json"),
        "current_node": _CURRENT_NODE,
        "route": _NEXT_ROUTE,
        "visual_route": _NEXT_ROUTE,
    }


def build_v5_attestation(
    *,
    state: Mapping[str, Any],
    output_root: Path,
) -> dict[str, Any]:
    """Assemble the traceable attestation from the per-page evidence chain."""

    page_set = validate_persisted_contract_v5(state.get("v5_page_brief_set"), PageBriefSetV5)
    qa = validate_persisted_contract_v5(state.get("v5_post_qa_result"), PostGenerationQAResultV5)
    evidences = state.get("v5_generation_evidences") or ()
    pages_png: Mapping[str, bytes] = state.get("v5_page_pngs") or {}

    run_id = state["run_id"]
    attestation_dir = output_root / run_id / "v5_attestation"
    attestation_dir.mkdir(parents=True, exist_ok=True)

    records = []
    for index, page in enumerate(page_set.pages):
        evidence = evidences[index] if index < len(evidences) else None
        png = pages_png.get(page.page_id, b"")
        record_payload = {
            "page_id": page.page_id,
            "evidence": (
                evidence.model_dump(mode="json")
                if evidence is not None and hasattr(evidence, "model_dump")
                else dict(evidence) if evidence is not None
                else None
            ),
            "repaints": [],
            "final_png_sha256": _sha256(png),
            "verified_text_pass": any(
                v.page_id == page.page_id and v.exact_match for v in qa.pages
            ),
        }
        staged = PageGenerationRecordV5.model_construct(**record_payload)
        from src.schemas.v5 import canonical_sha256_v5

        record_payload["canonical_sha256"] = canonical_sha256_v5(
            staged.model_dump(mode="json", exclude={"canonical_sha256"}, exclude_none=True)
        )
        records.append(record_payload)

    attestation = {
        "workflow_version": "llm_scene_v5",
        "run_id": run_id,
        "candidate_id": state.get("candidate_id"),
        "revision_id": state.get("revision_id"),
        "content_atom_set_sha256": page_set.content_atom_set_sha256,
        "page_brief_set_sha256": page_set.canonical_sha256,
        "post_qa_sha256": qa.canonical_sha256,
        "post_qa_passed": qa.passed,
        "page_records": records,
        "attestation_semantics": "traceable-not-replayable",
    }
    attestation_path = attestation_dir / "publish-attestation.json"
    attestation_path.write_text(
        json.dumps(attestation, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    return {
        "v5_attestation_path": str(attestation_path),
        "v5_attestation": attestation,
    }


def review_workspace_and_attestation_node(
    state: Mapping[str, Any],
    *,
    output_root: Path | None = None,
) -> dict[str, Any]:
    """Build the review workspace and attestation; route to human review."""

    if not isinstance(state, Mapping):
        raise ValueError("v5 review workspace requires state")
    root = output_root or Path("outputs")
    workspace = build_v5_review_workspace(state=state, output_root=root)
    attestation = build_v5_attestation(state=state, output_root=root)
    return {**workspace, **attestation}


__all__ = [
    "build_v5_attestation",
    "build_v5_review_workspace",
    "review_workspace_and_attestation_node",
]
