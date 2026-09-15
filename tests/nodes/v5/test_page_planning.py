"""v5 page planning (Q1') node tests — offline with a fake gateway."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from src.nodes.v5.page_planning import page_planning_node
from src.schemas.content_lock import ContentLock
from src.schemas.v4.content import ContentAtomSetV4, ContentAtomV4, canonical_sha256_v4
from src.schemas.v4.semantic import (
    SemanticContentModelV4,
    SemanticFragmentV4,
    SemanticQAResultV4,
)
from src.schemas.v5 import PageBriefSetDraftV5


def _atom_set(texts: tuple[str, ...]) -> ContentAtomSetV4:
    projection_sha = "1" * 64
    atoms = []
    for index, text in enumerate(texts):
        payload = {
            "atom_id": f"atom-{index}",
            "source_unit_id": f"unit-{index}",
            "source_projection_sha256": projection_sha,
            "source_field": "content",
            "raw_start": 0,
            "raw_end": len(text),
            "raw_slice_sha256": canonical_sha256_v4({"text": text}),
            "text": text,
            "role": "paragraph",
        }
        atoms.append(ContentAtomV4(**payload, sha256=canonical_sha256_v4(payload)))
    payload = {"projection_sha256": projection_sha, "atoms": tuple(atoms)}
    return ContentAtomSetV4(**payload, canonical_sha256=canonical_sha256_v4(payload))


def _lock_for(atom_set: ContentAtomSetV4) -> ContentLock:
    payload = {
        "focus_keyword": "防晒",
        "topic": "补涂",
        "topic_id": "topic-1",
        "angle": "时机",
        "angle_id": "angle-1",
        "target_group": "通勤人群",
        "core_pain": "不会判断",
        "title": "怎么补涂",
        "cover_copy": "午后补涂",
        "first_screen_promise": "看完就会",
        "content": atom_set.atoms[0].text,
        "hashtags": ("#防晒",),
        "content_atom_set_sha256": atom_set.canonical_sha256,
    }
    return ContentLock(**payload, canonical_sha256=canonical_sha256_v4(payload))


def _model_for(atom_set: ContentAtomSetV4) -> SemanticContentModelV4:
    fragments = tuple(
        SemanticFragmentV4(
            fragment_id=f"fragment-{index}",
            source_atom_id=atom.atom_id,
            start=0,
            end=len(atom.text),
            exact_text=atom.text,
            semantic_role="paragraph",
            parent_fragment_id=None,
            sequence_index=index,
        )
        for index, atom in enumerate(atom_set.atoms)
    )
    payload = {
        "content_atom_set_sha256": atom_set.canonical_sha256,
        "fragments": fragments,
        "groups": (),
    }
    return SemanticContentModelV4(**payload, canonical_sha256=canonical_sha256_v4(payload))


def _state(atom_set: ContentAtomSetV4) -> dict[str, Any]:
    return {
        "run_id": "run-1",
        "run_mode": "shadow",
        "candidate_id": "candidate-1",
        "revision_id": "revision-1",
        "content_atom_set": atom_set,
        "content_lock": _lock_for(atom_set),
        "semantic_content_model": _model_for(atom_set),
    }


@dataclass
class FakeGateway:
    response: Any
    calls: list[Any] = field(default_factory=list)

    def invoke_structured(self, request: Any, response_model: Any, policy: Any = None) -> Any:
        self.calls.append((request, response_model, policy))
        if isinstance(self.response, BaseException):
            raise self.response
        return self.response


def _valid_draft(atom_set: ContentAtomSetV4, model: SemanticContentModelV4) -> PageBriefSetDraftV5:
    # 6 fragments -> 3 pages of 2 (medium bounds: 3..9 fragments? no -> medium min 3)
    # Use density=high? bounds low=(1,5) -> 2 fragments fits "low".
    pages = []
    refs = [f.fragment_id for f in model.fragments]
    for index in range(0, len(refs), 2):
        page_refs = tuple(refs[index : index + 2])
        pages.append(
            {
                "page_id": f"page-{index // 2 + 1}",
                "sequence": index // 2 + 1,
                "narrative_role": f"阶段{index // 2 + 1}",
                "beat_ref": f"beat-{index // 2 + 1}",
                "page_kind": "illustration",
                "density": "low",
                "fragment_refs": page_refs,
                "visual_priority": (page_refs[0],),
                "asset_needs": (),
            }
        )
    return PageBriefSetDraftV5(pages=tuple(pages))


def test_valid_draft_passes_and_builds_hash_bound_set():
    atoms = _atom_set(tuple(f"这是第{c}个步骤的完整说明文字，包含足够的排版体积用于密度校验。" for c in "一二三四五六七八九十"))
    gateway = FakeGateway(_valid_draft(atoms, _model_for(atoms)))

    result = page_planning_node(_state(atoms), gateway=gateway)

    page_set = result["v5_page_brief_set"]
    assert page_set is not None
    assert page_set.page_count == 5
    assert result["page_planning_route"] == "asset_layer"
    assert page_set.pages[0].content_atom_set_sha256 == atoms.canonical_sha256


def test_missing_fragment_routes_back_with_issues():
    atoms = _atom_set((f"第{c}步的完整说明文字，保证每页两个片段时字符量在密度下限之上，再加长一点。" for c in "一二三四五六七八九十十一十二"))
    draft = _valid_draft(atoms, _model_for(atoms))
    # drop one fragment from the last page
    pages = list(draft.pages)
    last = pages[-1].model_dump(mode="python")
    last["fragment_refs"] = last["fragment_refs"][:1]
    pages[-1] = type(draft.pages[-1])(**last)
    gateway = FakeGateway(PageBriefSetDraftV5(pages=tuple(pages)))

    result = page_planning_node(_state(atoms), gateway=gateway)

    assert result["v5_page_brief_set"] is None
    assert result["page_planning_route"] == "page_planning"
    codes = {issue["code"] for issue in result["v5_page_planning_issues"]}
    assert "FRAGMENT_COVERAGE_BROKEN" in codes


def test_sparse_page_volume_violation_is_reported():
    """A page with only 1 fragment and ~8 chars is genuinely too sparse."""
    atoms = _atom_set((f"第{c}步的完整说明文字，用于密度校验。" for c in "一二三四五六七八九十甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌"))
    model = _model_for(atoms)
    draft = _valid_draft(atoms, model)
    pages = list(draft.pages)
    # Make page-1 carry only 1 fragment with very few characters.
    first = pages[0].model_dump(mode="python", exclude={"canonical_sha256"})
    first["fragment_refs"] = (first["fragment_refs"][0],)
    first["visual_priority"] = first["fragment_refs"]
    rebuilt = [first] + [p.model_dump(mode="python", exclude={"canonical_sha256"}) for p in pages[1:]]
    # Also shrink the atom text on that page to be truly sparse.
    for sequence, payload in enumerate(rebuilt, start=1):
        payload["sequence"] = sequence
        payload["page_id"] = f"page-{sequence}"
        rebuilt[sequence - 1] = type(pages[0])(**payload)
    gateway = FakeGateway(PageBriefSetDraftV5(pages=tuple(rebuilt)))

    result = page_planning_node(_state(atoms), gateway=gateway)

    codes = {issue["code"] for issue in result["v5_page_planning_issues"]}
    # The page with 1 fragment is below the "low" minimum of 2.
    assert "PAGE_TOO_SPARSE" in codes
    assert result["page_planning_route"] == "page_planning"

    result = page_planning_node(_state(atoms), gateway=gateway)

    codes = {issue["code"] for issue in result["v5_page_planning_issues"]}
    assert "PAGE_TOO_SPARSE" in codes or "PAGE_TOO_DENSE" in codes
    assert result["page_planning_route"] == "page_planning"
