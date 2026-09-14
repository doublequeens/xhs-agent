"""v5 asset layer tests — retrieval gate and downgrade semantics."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.nodes.v5.asset_layer import (
    RelevanceGate,
    apply_downgrades,
    resolve_reference_assets,
)
from src.schemas.v5 import AssetNeedQueryV5, PageBriefSetV5, PageBriefV5, canonical_sha256_v5


def _sealed(model_type, payload):
    staged = model_type.model_construct(**payload)
    digest = canonical_sha256_v5(
        staged.model_dump(mode="json", exclude={"canonical_sha256"}, exclude_none=True)
    )
    return model_type(**payload, canonical_sha256=digest)


def _page(sequence: int, kind: str = "photo", needs: tuple[AssetNeedQueryV5, ...] = ()) -> PageBriefV5:
    return _sealed(
        PageBriefV5,
        dict(
            page_id=f"page-{sequence}",
            sequence=sequence,
            narrative_role=f"阶段{sequence}",
            beat_ref=f"beat-{sequence}",
            page_kind=kind,
            density="low",
            fragment_refs=(f"fragment-{sequence}-a", f"fragment-{sequence}-b"),
            visual_priority=(f"fragment-{sequence}-a",),
            asset_needs=needs,
            content_atom_set_sha256="a" * 64,
            semantic_content_model_sha256="b" * 64,
        ),
    )


def _page_set(pages) -> PageBriefSetV5:
    return _sealed(
        PageBriefSetV5,
        dict(
            page_count=len(pages),
            pages=tuple(pages),
            content_atom_set_sha256="a" * 64,
            semantic_content_model_sha256="b" * 64,
        ),
    )


class _Model:
    fragments = tuple(
        type("F", (), {"fragment_id": f"fragment-{i}-{s}", "exact_text": f"文字{i}"})
        for i in (1, 2, 3, 4)
        for s in ("a", "b")
    )


@dataclass
class _Candidate:
    provider: str = "pexels"
    provider_asset_id: str = "img-1"
    license: str = "pexels-license"
    width: int = 2000
    height: int = 2000
    tag: str = "good"


@dataclass
class _Provider:
    fail_after_counts: dict[str, int] = field(default_factory=dict)
    _counts: dict[str, int] = field(default_factory=dict)
    downloaded: list[str] = field(default_factory=list)

    def search(self, directive) -> list[_Candidate]:
        return [
            _Candidate(provider_asset_id="img-low", tag="low"),
            _Candidate(provider_asset_id="img-good", tag="good"),
        ]

    def record_download(self, candidate) -> None:
        self.downloaded.append(candidate.provider_asset_id)

    def download(self, candidate) -> bytes:
        count = self._counts.get(candidate.tag, 0) + 1
        self._counts[candidate.tag] = count
        limit = self.fail_after_counts.get(candidate.tag)
        if limit is not None and count > limit:
            raise RuntimeError("network")
        return f"png-bytes-{candidate.tag}".encode()


class _Gate(RelevanceGate):
    def __init__(self, good_tag: str = "good") -> None:
        self._good = good_tag
        self.scored: list[tuple[str, str]] = []

    def score(self, query, fragment_text: str, image_bytes: bytes) -> float:
        tag = image_bytes.decode().rsplit("-", 1)[-1]
        self.scored.append((query.need_id, tag))
        return 0.9 if tag == self._good else 0.1


def _need(need_id: str = "need-1") -> AssetNeedQueryV5:
    return AssetNeedQueryV5(
        need_id=need_id,
        semantic_label="质地特写",
        english_query="skincare lotion texture close-up, no text",
    )


def test_gate_passes_best_candidate_and_records_reference():
    page_set = _page_set([_page(1, needs=(_need(),))] + [_page(i, kind="illustration") for i in range(2, 6)])
    provider = _Provider()
    gate = _Gate()

    result = resolve_reference_assets(
        page_set=page_set, semantic_model=_Model(), search_provider=provider, relevance_gate=gate
    )

    assert len(result.references) == 1
    ref = result.references[0]
    assert ref.provider_asset_id == "img-good"
    assert ref.relevance_score == 0.9
    assert "img-good" in provider.downloaded
    assert result.downgrades[0].status == "passed"


def test_all_candidates_fail_downgrades_page_to_illustration():
    page_set = _page_set([_page(1, needs=(_need(),))] + [_page(i, kind="illustration") for i in range(2, 6)])
    provider = _Provider()
    gate = _Gate(good_tag="nothing-passes")

    result = resolve_reference_assets(
        page_set=page_set, semantic_model=_Model(), search_provider=provider, relevance_gate=gate
    )

    assert result.references == ()
    decision = result.downgrades[0]
    assert decision.status == "downgraded"
    final_set = apply_downgrades(page_set, result)
    assert final_set.pages[0].page_kind == "illustration"
    assert final_set.pages[0].asset_needs == ()
    # Ownership untouched.
    assert final_set.pages[0].fragment_refs == page_set.pages[0].fragment_refs
    # Resealed set validates.
    PageBriefSetV5.model_validate(final_set.model_dump(mode="python"))


def test_selected_candidate_redownload_failure_downgrades():
    page_set = _page_set([_page(1, needs=(_need(),))] + [_page(i, kind="illustration") for i in range(2, 6)])
    provider = _Provider(fail_after_counts={"good": 1})  # first download (scoring) ok, redownload fails
    gate = _Gate()

    result = resolve_reference_assets(
        page_set=page_set, semantic_model=_Model(), search_provider=provider, relevance_gate=gate
    )

    assert result.references == ()
    assert result.downgrades[0].status == "downgraded"
    assert "redownload" in result.downgrades[0].reason
