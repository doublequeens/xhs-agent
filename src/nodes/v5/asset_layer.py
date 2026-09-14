"""v5 asset layer: retrieval with a multimodal relevance hard gate.

Spec: docs/superpowers/specs/2026-09-14-llm-scene-v5-full-page-generative-design.md

Symptom (3) treatment: photo-page asset needs carry English queries
(rewritten by the planner); candidates are filtered by a multimodal
relevance gate (fragment text x candidate image scoring). A need whose
candidates all fail the gate downgrades its page to illustration and the
decision is recorded. Providers, licensing, containment and byte hashes
reuse the v4 safety chain.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict

from src.schemas.v5 import AssetNeedQueryV5, PageBriefSetV5, PageBriefV5

_CURRENT_NODE = "V5_ASSET_LAYER"
_NEXT_ROUTE = "page_generator"
_FAIL_ROUTE = "page_planning"

RELEVANCE_THRESHOLD_V5 = 0.62
MAX_CANDIDATES_PER_NEED_V5 = 6


class _FrozenV5(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ReferenceAssetV5(_FrozenV5):
    """One gate-passed reference image for one asset need."""

    need_id: str
    page_id: str
    provider: str
    provider_asset_id: str
    license: str
    image_sha256: str
    relevance_score: float
    width: int
    height: int


class AssetGateDecisionV5(_FrozenV5):
    """Per-need gate outcome; downgrades are first-class records."""

    need_id: str
    page_id: str
    status: str  # "passed" | "downgraded"
    best_score: float
    reason: str


class AssetLayerResultV5(_FrozenV5):
    references: tuple[ReferenceAssetV5, ...] = ()
    downgrades: tuple[AssetGateDecisionV5, ...] = ()


@dataclass(frozen=True)
class _ScoredCandidate:
    candidate: Any
    score: float


class RelevanceGate:
    """Multimodal relevance scoring seam (production: gateway-backed)."""

    def score(self, query: AssetNeedQueryV5, fragment_text: str, image_bytes: bytes) -> float:
        raise NotImplementedError("relevance gate requires an injected scorer")


class _DirectiveShim:
    """Adapter so v3/v4 providers can serve v5 needs unchanged."""

    def __init__(self, need: AssetNeedQueryV5, page_id: str) -> None:
        self.directive_id = need.need_id
        self.page_id = page_id
        self.role = "evidence_example"
        self.purpose = "evidence"
        self.required = True
        self.preferred_source = "search"
        self.fallback_source = "none"
        self.min_width = 1080
        self.min_height = 1080
        # v3 provider search uses `query` when present.
        self.query = need.english_query
        self.negative_constraints = tuple(need.negative_terms)
        self.orientation = "any"


def _fragment_text_for_page(page_set: PageBriefSetV5, page_id: str, model: Any) -> str:
    fragments_by_id = {f.fragment_id: f.exact_text for f in model.fragments}
    page = next(p for p in page_set.pages if p.page_id == page_id)
    return "".join(fragments_by_id.get(ref, "") for ref in page.fragment_refs)


def _bytes_sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def resolve_reference_assets(
    *,
    page_set: PageBriefSetV5,
    semantic_model: Any,
    search_provider: Any,
    relevance_gate: RelevanceGate,
    downloader: Any | None = None,
) -> AssetLayerResultV5:
    """Resolve every photo page need through the relevance hard gate."""

    references: list[ReferenceAssetV5] = []
    decisions: list[AssetGateDecisionV5] = []
    download = downloader or search_provider
    for page in page_set.pages:
        for need in page.asset_needs:
            fragment_text = _fragment_text_for_page(page_set, page.page_id, semantic_model)
            try:
                candidates = search_provider.search(_DirectiveShim(need, page.page_id)) or []
            except Exception:
                candidates = []
            scored: list[_ScoredCandidate] = []
            for candidate in candidates[:MAX_CANDIDATES_PER_NEED_V5]:
                try:
                    raw = download.download(candidate)
                except Exception:
                    continue
                score = relevance_gate.score(need, fragment_text, raw)
                if score >= RELEVANCE_THRESHOLD_V5:
                    scored.append(_ScoredCandidate(candidate, score))
            if not scored:
                decisions.append(
                    AssetGateDecisionV5(
                        need_id=need.need_id,
                        page_id=page.page_id,
                        status="downgraded",
                        best_score=max(
                            (c.score for c in scored), default=0.0
                        ),
                        reason="no candidate passed the relevance gate",
                    )
                )
                continue
            best = max(scored, key=lambda item: (item.score, item.candidate.provider_asset_id))
            try:
                search_provider.record_download(best.candidate)
                raw = download.download(best.candidate)
            except Exception:
                decisions.append(
                    AssetGateDecisionV5(
                        need_id=need.need_id,
                        page_id=page.page_id,
                        status="downgraded",
                        best_score=best.score,
                        reason="selected candidate failed to redownload",
                    )
                )
                continue
            references.append(
                ReferenceAssetV5(
                    need_id=need.need_id,
                    page_id=page.page_id,
                    provider=best.candidate.provider,
                    provider_asset_id=best.candidate.provider_asset_id,
                    license=best.candidate.license,
                    image_sha256=_bytes_sha256(raw),
                    relevance_score=best.score,
                    width=best.candidate.width,
                    height=best.candidate.height,
                )
            )
            decisions.append(
                AssetGateDecisionV5(
                    need_id=need.need_id,
                    page_id=page.page_id,
                    status="passed",
                    best_score=best.score,
                    reason="gate passed",
                )
            )
    return AssetLayerResultV5(references=tuple(references), downgrades=tuple(decisions))


def apply_downgrades(page_set: PageBriefSetV5, result: AssetLayerResultV5) -> PageBriefSetV5:
    """Rewrite downgraded photo pages as illustration pages (no asset needs).

    Page identity and fragment ownership stay untouched; only the kind and
    the needs change, and the set hash is resealed.
    """

    from src.nodes.v5.page_planning import _sealed_v5

    if not result.downgrades:
        return page_set
    downgraded_pages = {d.page_id for d in result.downgrades if d.status == "downgraded"}
    if not downgraded_pages:
        return page_set
    pages = []
    for page in page_set.pages:
        if page.page_id in downgraded_pages:
            payload = page.model_dump(mode="python", exclude={"canonical_sha256"})
            payload["page_kind"] = "illustration"
            payload["asset_needs"] = ()
            pages.append(_sealed_v5(PageBriefV5, payload))
        else:
            pages.append(page)
    set_payload = {
        "page_count": len(pages),
        "pages": tuple(pages),
        "content_atom_set_sha256": page_set.content_atom_set_sha256,
        "semantic_content_model_sha256": page_set.semantic_content_model_sha256,
    }
    return _sealed_v5(PageBriefSetV5, set_payload)


def asset_layer_node(state: Mapping[str, Any], *, search_provider: Any, relevance_gate: RelevanceGate) -> dict[str, Any]:
    if not isinstance(state, Mapping):
        raise ValueError("v5 asset layer requires state")
    from src.schemas.v5 import validate_persisted_contract_v5, PageBriefSetV5

    page_set = validate_persisted_contract_v5(
        state.get("v5_page_brief_set"), PageBriefSetV5
    )
    semantic_model = state.get("semantic_content_model", state.get("semantic_model"))
    result = resolve_reference_assets(
        page_set=page_set,
        semantic_model=semantic_model,
        search_provider=search_provider,
        relevance_gate=relevance_gate,
    )
    final_set = apply_downgrades(page_set, result)
    route = _NEXT_ROUTE
    return {
        "v5_page_brief_set": final_set,
        "v5_asset_layer_result": result,
        "v5_reference_assets": result.references,
        "v5_asset_decisions": result.downgrades,
        "asset_layer_route": route,
        "route": route,
        "visual_route": route,
        "current_node": _CURRENT_NODE,
    }


__all__ = [
    "AssetLayerResultV5",
    "AssetGateDecisionV5",
    "RelevanceGate",
    "ReferenceAssetV5",
    "RELEVANCE_THRESHOLD_V5",
    "asset_layer_node",
    "apply_downgrades",
    "resolve_reference_assets",
]
