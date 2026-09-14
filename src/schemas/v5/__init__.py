"""Frozen contracts for the llm_scene_v5 full-page generative path.

Design: docs/superpowers/specs/2026-09-14-llm-scene-v5-full-page-generative-design.md

The v5 visual chain replaces deterministic layout compilation with per-page
multimodal generation. Content-level guarantees stay deterministic and
hash-bound (Q1' fragment coverage), while per-page pixels are produced by the
image model and verified by a post-generation multimodal QA (Q2'). The
publish attestation carries a per-page generation evidence chain instead of
deterministic replay.
"""

from .content import (
    DENSITY_LEVELS_V5,
    PAGE_KINDS_V5,
    AssetNeedQueryV5,
    PageBriefDraftV5,
    PageBriefSetDraftV5,
    PageBriefSetV5,
    PageBriefV5,
    canonical_sha256_v5,
    sha256_text_v5,
    validate_persisted_contract_v5,
)
from .generation import (
    GenerationEvidenceV5,
    PageGenerationRecordV5,
    RepaintRecordV5,
)
from .post_qa import (
    PageTextVerificationV5,
    PostGenerationIssueV5,
    PostGenerationQAResultV5,
    TextRegionV5,
)

__all__ = [
    "PAGE_KINDS_V5",
    "DENSITY_LEVELS_V5",
    "AssetNeedQueryV5",
    "GenerationEvidenceV5",
    "PageBriefDraftV5",
    "PageBriefSetDraftV5",
    "PageBriefSetV5",
    "PageBriefV5",
    "PageGenerationRecordV5",
    "PageTextVerificationV5",
    "PostGenerationIssueV5",
    "PostGenerationQAResultV5",
    "RepaintRecordV5",
    "TextRegionV5",
    "canonical_sha256_v5",
    "sha256_text_v5",
    "validate_persisted_contract_v5",
]
