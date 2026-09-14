"""v5 contract round-trips through the canonical JSON seam."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.schemas.v5 import (
    AssetNeedQueryV5,
    PostGenerationIssueV5,
    GenerationEvidenceV5,
    PageBriefSetV5,
    PageBriefV5,
    PageGenerationRecordV5,
    PageTextVerificationV5,
    PostGenerationQAResultV5,
    canonical_sha256_v5,
    validate_persisted_contract_v5,
)


def _sealed(model_type, payload):
    body = {k: v for k, v in payload.items() if v is not None}
    staged = model_type.model_construct(**body)
    digest = canonical_sha256_v5(
        staged.model_dump(mode="json", exclude={"canonical_sha256"}, exclude_none=True)
    )
    return model_type(**body, canonical_sha256=digest)


def _page(sequence: int, kind: str = "photo") -> PageBriefV5:
    return _sealed(
        PageBriefV5,
        dict(
            page_id=f"page-{sequence}",
            sequence=sequence,
            narrative_role=f"叙事角色{sequence}",
            beat_ref=f"beat-{sequence}",
            page_kind=kind,
            density="medium",
            fragment_refs=(f"fragment-{sequence}-a", f"fragment-{sequence}-b"),
            visual_priority=(f"fragment-{sequence}-a",),
            asset_needs=(
                AssetNeedQueryV5(
                    need_id="need-1",
                    semantic_label="质地特写",
                    english_query="skincare texture close-up photograph, no text",
                ),
            )
            if kind == "photo"
            else (),
            content_atom_set_sha256="a" * 64,
            semantic_content_model_sha256="b" * 64,
        ),
    )


def test_page_brief_round_trips_through_json_seam():
    page = _page(1)
    restored = validate_persisted_contract_v5(page.model_dump(mode="json"), PageBriefV5)
    assert restored == page
    assert restored.asset_needs[0].english_query.startswith("skincare")


def test_illustration_page_rejects_asset_needs():
    with pytest.raises(ValidationError):
        _page(1, kind="illustration").model_copy(
            update={"asset_needs": (AssetNeedQueryV5(need_id="n", semantic_label="x", english_query="y" * 8),)}
        )


def test_visual_priority_must_be_page_owned():
    with pytest.raises(ValidationError):
        _sealed(
            PageBriefV5,
            dict(
                page_id="page-1", sequence=1, narrative_role="r", beat_ref="beat-1",
                page_kind="illustration", density="low",
                fragment_refs=("f1",), visual_priority=("f2",),
                content_atom_set_sha256="a" * 64,
                semantic_content_model_sha256="b" * 64,
            ),
        )


def test_page_brief_set_requires_continuous_sequences():
    pages = tuple(_page(i) for i in range(1, 6))
    pages = pages[:3] + (pages[4],)  # skip sequence 4
    with pytest.raises(ValidationError):
        _sealed(
            PageBriefSetV5,
            dict(
                page_count=4,
                pages=pages,
                content_atom_set_sha256="a" * 64,
                semantic_content_model_sha256="b" * 64,
            ),
        )


def test_generation_evidence_and_record_round_trip():
    ev = _sealed(
        GenerationEvidenceV5,
        dict(
            page_id="page-1", prompt_sha256="c" * 64, model="gemini-3.1-flash-image",
            reference_image_sha256s=("e" * 64,),
            reference_license_provenance=("pexels: license/urls bound",),
            generated_png_sha256="d" * 64, generation_attempt=1,
        ),
    )
    validate_persisted_contract_v5(ev.model_dump(mode="json"), GenerationEvidenceV5)
    record = _sealed(
        PageGenerationRecordV5,
        dict(page_id="page-1", evidence=ev, final_png_sha256="d" * 64, verified_text_pass=True),
    )
    validate_persisted_contract_v5(record.model_dump(mode="json"), PageGenerationRecordV5)
    assert record.final_png_sha256 == ev.generated_png_sha256


def test_post_qa_requires_all_pages_exact_for_pass():
    ok = _sealed(
        PageTextVerificationV5,
        dict(page_id="page-1", verified_png_sha256="d" * 64, exact_match=True, matched_fragment_refs=("f1",)),
    )
    bad = _sealed(
        PageTextVerificationV5,
        dict(page_id="page-2", verified_png_sha256="e" * 64, exact_match=False, mismatched_fragment_refs=("f2",)),
    )
    result = _sealed(
        PostGenerationQAResultV5,
        dict(passed=False, pages=(ok, bad), issues=(PostGenerationIssueV5(code="TEXT_MISMATCH", page_id="page-2", message="读回文字与原文不一致"),), content_atom_set_sha256="a" * 64, page_brief_set_sha256="f" * 64),
    )
    validate_persisted_contract_v5(result.model_dump(mode="json"), PostGenerationQAResultV5)
    with pytest.raises(ValidationError):
        _sealed(
            PostGenerationQAResultV5,
            dict(passed=True, pages=(ok, bad), content_atom_set_sha256="a" * 64, page_brief_set_sha256="f" * 64),
        )
