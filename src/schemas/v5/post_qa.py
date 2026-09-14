"""v5 post-generation multimodal QA (Q2') contracts."""

from __future__ import annotations

import re

from pydantic import Field, field_validator, model_validator

from .content import _FrozenV5, canonical_sha256_v5

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")

POST_QA_ISSUE_CODES_V5 = (
    "TEXT_MISMATCH",
    "TEXT_UNREADABLE",
    "IMAGE_IRRELEVANT",
    "PAGE_QUALITY",
    "GENERATION_FAILED",
)


def _hash(value: str, name: str) -> str:
    if not _SHA_RE.fullmatch(value):
        raise ValueError(f"{name} must be a lowercase sha256")
    return value


class TextRegionV5(_FrozenV5):
    """One located text region on a generated page (pixel coordinates)."""

    region_id: str = Field(min_length=1, max_length=64)
    fragment_ref: str = Field(min_length=1, max_length=128)
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)

    @field_validator("region_id", "fragment_ref")
    @classmethod
    def _ref(cls, value: str, info) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", value):
            raise ValueError(f"{info.field_name} must be a structural identifier")
        return value


class PageTextVerificationV5(_FrozenV5):
    """Per-page readback: the model re-read its own page and we compared."""

    page_id: str = Field(min_length=1, max_length=64)
    verified_png_sha256: str
    exact_match: bool
    matched_fragment_refs: tuple[str, ...] = ()
    mismatched_fragment_refs: tuple[str, ...] = ()
    text_regions: tuple[TextRegionV5, ...] = ()
    canonical_sha256: str

    @field_validator("verified_png_sha256")
    @classmethod
    def _png(cls, value: str) -> str:
        return _hash(value, "verified_png_sha256")

    @field_validator("matched_fragment_refs", "mismatched_fragment_refs")
    @classmethod
    def _unique(cls, value: tuple[str, ...], info) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError(f"{info.field_name} must be unique")
        return value

    @model_validator(mode="after")
    def _integrity(self) -> "PageTextVerificationV5":
        if self.exact_match and self.mismatched_fragment_refs:
            raise ValueError("an exact match cannot report mismatched fragments")
        payload = self.model_dump(mode="json", exclude={"canonical_sha256"}, exclude_none=True)
        if self.canonical_sha256 != canonical_sha256_v5(payload):
            raise ValueError("page text verification canonical sha256 does not match payload")
        return self


class PostGenerationIssueV5(_FrozenV5):
    code: str
    page_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=4, max_length=280)
    fragment_ref: str | None = None

    @field_validator("code")
    @classmethod
    def _code(cls, value: str) -> str:
        if value not in POST_QA_ISSUE_CODES_V5:
            raise ValueError("unknown v5 post-generation issue code")
        return value

    @field_validator("message")
    @classmethod
    def _message(cls, value: str) -> str:
        if "\n" in value or "\r" in value:
            raise ValueError("issue messages must be single-line")
        return value.strip()


class PostGenerationQAResultV5(_FrozenV5):
    """Q2' aggregate: every page needs a text-verified green light to publish."""

    passed: bool
    pages: tuple[PageTextVerificationV5, ...] = Field(min_length=1)
    issues: tuple[PostGenerationIssueV5, ...] = ()
    content_atom_set_sha256: str
    page_brief_set_sha256: str
    canonical_sha256: str

    @field_validator("content_atom_set_sha256", "page_brief_set_sha256")
    @classmethod
    def _binding(cls, value: str, info) -> str:
        return _hash(value, info.field_name)

    @model_validator(mode="after")
    def _integrity(self) -> "PostGenerationQAResultV5":
        page_ids = [page.page_id for page in self.pages]
        if len(set(page_ids)) != len(page_ids):
            raise ValueError("post-generation QA pages must be unique")
        if self.passed and any(not page.exact_match for page in self.pages):
            raise ValueError("a passed result requires every page text-verified")
        if self.passed and self.issues:
            raise ValueError("a passed result cannot carry issues")
        payload = self.model_dump(mode="json", exclude={"canonical_sha256"}, exclude_none=True)
        if self.canonical_sha256 != canonical_sha256_v5(payload):
            raise ValueError("post-generation QA canonical sha256 does not match payload")
        return self
