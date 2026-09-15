"""v5 review workspace and attestation tests."""

from __future__ import annotations

import json
from pathlib import Path

from src.nodes.v5.review import build_v5_attestation, build_v5_review_workspace
from src.schemas.v5 import (
    PageBriefSetV5,
    PageBriefV5,
    PageTextVerificationV5,
    PostGenerationQAResultV5,
    canonical_sha256_v5,
)


def _sealed(model_type, payload):
    staged = model_type.model_construct(**payload)
    digest = canonical_sha256_v5(
        staged.model_dump(mode="json", exclude={"canonical_sha256"}, exclude_none=True)
    )
    return model_type(**payload, canonical_sha256=digest)


def _page(sequence: int) -> PageBriefV5:
    return _sealed(
        PageBriefV5,
        dict(
            page_id=f"page-{sequence}", sequence=sequence,
            narrative_role=f"角色{sequence}", beat_ref=f"beat-{sequence}",
            page_kind="illustration", density="low",
            fragment_refs=(f"f{sequence}a", f"f{sequence}b"),
            visual_priority=(f"f{sequence}a",),
            content_atom_set_sha256="a" * 64,
            semantic_content_model_sha256="b" * 64,
        ),
    )


def _state(tmp_path: Path):
    pages = tuple(_page(i) for i in range(1, 6))
    page_set = _sealed(
        PageBriefSetV5,
        dict(page_count=5, pages=pages,
             content_atom_set_sha256="a" * 64,
             semantic_content_model_sha256="b" * 64),
    )
    verifications = tuple(
        _sealed(
            PageTextVerificationV5,
            dict(page_id=p.page_id, verified_png_sha256="d" * 64, exact_match=True,
                 matched_fragment_refs=p.fragment_refs),
        )
        for p in pages
    )
    qa = _sealed(
        PostGenerationQAResultV5,
        dict(passed=True, pages=verifications,
             content_atom_set_sha256="a" * 64,
             page_brief_set_sha256=page_set.canonical_sha256),
    )
    import io

    from PIL import Image

    def _png_bytes() -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (100, 140), (220, 200, 190)).save(buf, format="PNG")
        return buf.getvalue()

    pngs = {p.page_id: _png_bytes() for p in pages}
    return {
        "run_id": "test-run-v5", "run_mode": "shadow",
        "candidate_id": "c1", "revision_id": "r1",
        "v5_page_brief_set": page_set,
        "v5_post_qa_result": qa,
        "v5_page_pngs": pngs,
    }, page_set


def test_review_workspace_creates_pages_and_index(tmp_path):
    state, _ = _state(tmp_path)
    result = build_v5_review_workspace(state=state, output_root=tmp_path)

    review_dir = Path(result["v5_review_dir"])
    assert review_dir.is_dir()
    assert (review_dir / "index.html").exists()
    assert (review_dir / "index.json").exists()
    pages_dir = review_dir / "pages"
    png_files = sorted(pages_dir.glob("*.png"))
    assert len(png_files) == 5
    index_data = json.loads((review_dir / "index.json").read_text())
    assert index_data["workflow_version"] == "llm_scene_v5"
    assert index_data["page_count"] == 5
    assert index_data["post_qa_passed"] is True
    assert result["route"] == "human_review"


def test_attestation_is_traceable_not_replayable(tmp_path):
    state, page_set = _state(tmp_path)
    result = build_v5_attestation(state=state, output_root=tmp_path)

    att_path = Path(result["v5_attestation_path"])
    assert att_path.exists()
    att = json.loads(att_path.read_text())
    assert att["workflow_version"] == "llm_scene_v5"
    assert att["attestation_semantics"] == "traceable-not-replayable"
    assert len(att["page_records"]) == 5
    for record in att["page_records"]:
        assert "final_png_sha256" in record
        assert "evidence" in record
        assert "canonical_sha256" in record
        assert record["verified_text_pass"] is True
    assert att["content_atom_set_sha256"] == page_set.content_atom_set_sha256
    assert att["page_brief_set_sha256"] == page_set.canonical_sha256
