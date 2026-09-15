"""v5 aesthetic critic tests — routing on the exact critique contract."""

from __future__ import annotations

from typing import Any

from src.nodes.v5.critic import aesthetic_critic_node_v5, route_after_aesthetic_critic_v5
from src.schemas.v4.critique import CarouselAestheticEvaluationV4
from src.schemas.v5 import (
    PageBriefSetV5,
    PageBriefV5,
    PostGenerationQAResultV5,
    PageTextVerificationV5,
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


def _page_set(pages) -> PageBriefSetV5:
    return _sealed(
        PageBriefSetV5,
        dict(
            page_count=len(pages), pages=tuple(pages),
            content_atom_set_sha256="a" * 64,
            semantic_content_model_sha256="b" * 64,
        ),
    )


def _qa_result(page_set: PageBriefSetV5) -> PostGenerationQAResultV5:
    verifications = tuple(
        _sealed(
            PageTextVerificationV5,
            dict(page_id=page.page_id, verified_png_sha256="d" * 64, exact_match=True,
                 matched_fragment_refs=page.fragment_refs),
        )
        for page in page_set.pages
    )
    return _sealed(
        PostGenerationQAResultV5,
        dict(passed=True, pages=verifications,
             content_atom_set_sha256=page_set.content_atom_set_sha256,
             page_brief_set_sha256=page_set.canonical_sha256),
    )


def _state(page_set, qa, pngs) -> dict[str, Any]:
    return {
        "run_id": "run-1", "run_mode": "shadow",
        "candidate_id": "c1", "revision_id": "r1",
        "v5_page_brief_set": page_set,
        "v5_post_qa_result": qa,
        "v5_page_pngs": pngs,
    }


class _FakeCritique:
    def __init__(self, passed: bool):
        self.passed = passed

    def validate_integrity(self):
        pass


def test_critic_routes_to_review_on_passed_critique():
    page_set = _page_set([_page(i) for i in range(1, 6)])
    state = dict(
        _state(page_set, _qa_result(page_set), {p.page_id: b"png" for p in page_set.pages}),
        visual_critique=_FakeCritique(True),
    )
    assert route_after_aesthetic_critic_v5(state) == "review_workspace_builder"


def test_critic_routes_to_revision_on_failed_critique():
    page_set = _page_set([_page(i) for i in range(1, 6)])
    state = dict(
        _state(page_set, _qa_result(page_set), {p.page_id: b"png" for p in page_set.pages}),
        visual_critique=_FakeCritique(False),
    )
    assert route_after_aesthetic_critic_v5(state) == "revision"


def test_critic_routes_to_revision_on_missing_critique():
    page_set = _page_set([_page(i) for i in range(1, 6)])
    state = _state(page_set, _qa_result(page_set), {p.page_id: b"png" for p in page_set.pages})
    assert route_after_aesthetic_critic_v5(state) == "revision"


def test_critic_node_rejects_unpassed_qa():
    page_set = _page_set([_page(i) for i in range(1, 6)])
    qa = _qa_result(page_set)
    verifications = tuple(
        _sealed(
            PageTextVerificationV5,
            dict(page_id=page.page_id, verified_png_sha256="d" * 64, exact_match=False,
                 mismatched_fragment_refs=page.fragment_refs),
        )
        for page in page_set.pages
    )
    bad_qa = _sealed(
        PostGenerationQAResultV5,
        dict(passed=False, pages=verifications,
             content_atom_set_sha256=page_set.content_atom_set_sha256,
             page_brief_set_sha256=page_set.canonical_sha256),
    )
    state = _state(page_set, bad_qa, {p.page_id: b"png" for p in page_set.pages})
    try:
        aesthetic_critic_node_v5(state, gateway=type("G", (), {"evaluate_images": lambda self, *a, **k: None})())
    except ValueError as error:
        assert "passed post-generation QA" in str(error)
    else:
        raise AssertionError("expected rejection")
