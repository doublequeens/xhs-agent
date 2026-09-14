"""v5 post-generation QA tests — verbatim gate, repaint ladder, aggregate."""

from __future__ import annotations

from typing import Any

from src.nodes.v5.post_qa import (
    ReadbackReportV5,
    Repainter,
    post_qa_node,
    verify_page,
)
from src.schemas.v5 import (
    PageBriefSetV5,
    PageBriefV5,
    canonical_sha256_v5,
)


def _sealed(model_type, payload):
    staged = model_type.model_construct(**payload)
    digest = canonical_sha256_v5(
        staged.model_dump(mode="json", exclude={"canonical_sha256"}, exclude_none=True)
    )
    return model_type(**payload, canonical_sha256=digest)


def _page(sequence: int, refs: tuple[str, ...]) -> PageBriefV5:
    return _sealed(
        PageBriefV5,
        dict(
            page_id=f"page-{sequence}", sequence=sequence,
            narrative_role=f"角色{sequence}", beat_ref=f"beat-{sequence}",
            page_kind="illustration", density="low",
            fragment_refs=refs, visual_priority=(refs[0],),
            content_atom_set_sha256="a" * 64, semantic_content_model_sha256="b" * 64,
        ),
    )


def _state(pages_png, page_set) -> dict[str, Any]:
    return {
        "run_id": "run-1", "run_mode": "shadow",
        "candidate_id": "c1", "revision_id": "r1",
        "v5_page_brief_set": page_set,
        "semantic_content_model": type(
            "M", (), {"fragments": tuple(
                type("F", (), {"fragment_id": f, "exact_text": t})
                for f, t in _FRAGMENTS.items()
            )}
        )(),
        "v5_page_pngs": pages_png,
    }


_FRAGMENTS = {
    "f1": "第一步轻柔清洁",
    "f2": "第二步按压保湿",
}


def _page_set(pages) -> PageBriefSetV5:
    return _sealed(
        PageBriefSetV5,
        dict(
            page_count=len(pages), pages=tuple(pages),
            content_atom_set_sha256="a" * 64, semantic_content_model_sha256="b" * 64,
        ),
    )


def _readback_ok(page, png) -> ReadbackReportV5:
    return ReadbackReportV5(
        page_id=page.page_id,
        read_blocks=(
            {"fragment_ref": "f1", "text": "第一步轻柔清洁", "region": {"x": 80, "y": 120, "width": 600, "height": 90}},
            {"fragment_ref": "f2", "text": "第二步按压保湿", "region": {"x": 80, "y": 260, "width": 600, "height": 90}},
        ),
    )


def test_exact_readback_passes_with_regions_recorded():
    page = _page(1, ("f1", "f2"))
    verification, issues = verify_page(
        page=page, png_bytes=b"png", fragments_by_id=_FRAGMENTS, readback=_readback_ok(page, b"png")
    )
    assert verification.exact_match is True
    assert verification.matched_fragment_refs == ("f1", "f2")
    assert len(verification.text_regions) == 2
    assert issues == ()


def test_mismatch_flags_fragment_and_region_available_for_repair():
    bad = ReadbackReportV5(
        page_id="page-1",
        read_blocks=(
            {"fragment_ref": "f1", "text": "第一步轻柔清洁", "region": {"x": 80, "y": 120, "width": 600, "height": 90}},
            {"fragment_ref": "f2", "text": "第二步按压保湿剂", "region": {"x": 80, "y": 260, "width": 600, "height": 90}},
        ),
    )
    page = _page(1, ("f1", "f2"))
    verification, issues = verify_page(
        page=page, png_bytes=b"png", fragments_by_id=_FRAGMENTS, readback=bad
    )
    assert verification.exact_match is False
    assert verification.mismatched_fragment_refs == ("f2",)
    assert issues and issues[0].code == "TEXT_MISMATCH"


def test_post_qa_repaint_ladder_recovers_page():
    page = _page(1, ("f1", "f2"))
    page_set = _page_set([page] + [_page(i, ("f1", "f2")) for i in range(2, 6)])
    pages_png = {p.page_id: b"png" for p in page_set.pages}

    calls = {"readback": 0, "repaint": 0}

    def readback_fn(p, png):
        calls["readback"] += 1
        if calls["readback"] == 1 and p.page_id == "page-1":
            # First read: f2 mismatched on page-1 only.
            return ReadbackReportV5(
                page_id=p.page_id,
                read_blocks=(
                    {"fragment_ref": "f1", "text": "第一步轻柔清洁", "region": {"x": 80, "y": 120, "width": 600, "height": 90}},
                    {"fragment_ref": "f2", "text": "错字", "region": {"x": 80, "y": 260, "width": 600, "height": 90}},
                ),
            )
        return _readback_ok(p, png)

    class _Repainter(Repainter):
        def repaint(self, png_bytes, regions, texts):
            calls["repaint"] += 1
            return b"png-repaired"

    result = post_qa_node(_state(pages_png, page_set), readback_fn=readback_fn, repainter=_Repainter())

    assert result["v5_post_qa_result"].passed is True
    assert result["post_qa_route"] == "visual_critic"
    assert result["v5_page_pngs"]["page-1"] == b"png-repaired"
    assert calls["repaint"] == 1


def test_post_qa_missing_png_flags_generation_failure():
    page = _page(1, ("f1", "f2"))
    page_set = _page_set([page] + [_page(i, ("f1", "f2")) for i in range(2, 6)])
    pages_png = {p.page_id: b"png" for p in page_set.pages}
    del pages_png["page-3"]

    result = post_qa_node(_state(pages_png, page_set), readback_fn=_readback_ok, repainter=None)

    assert result["v5_post_qa_result"].passed is False
    codes = {issue.code for issue in result["v5_post_qa_result"].issues}
    assert "GENERATION_FAILED" in codes
    assert result["post_qa_route"] == "page_generator"
