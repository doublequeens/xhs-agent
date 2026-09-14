"""v5 structural contracts: page planning stays deterministic and hash-bound."""

from __future__ import annotations

import hashlib
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PAGE_KINDS_V5 = ("photo", "illustration")
DENSITY_LEVELS_V5 = ("low", "medium", "high")

_PAGE_COUNT_RANGE = (5, 18)
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return _jsonable(value.model_dump(mode="python"))
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def canonical_json_v5(value: Any) -> str:
    import json

    return json.dumps(
        _jsonable(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def canonical_sha256_v5(value: Any) -> str:
    return hashlib.sha256(canonical_json_v5(value).encode("utf-8")).hexdigest()


def sha256_text_v5(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class _FrozenV5(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class AssetNeedQueryV5(_FrozenV5):
    """One photo page's retrieval need, rewritten in English by the planner."""

    need_id: str = Field(min_length=1, max_length=64)
    semantic_label: str = Field(min_length=2, max_length=120)
    english_query: str = Field(min_length=8, max_length=280)
    negative_terms: tuple[str, ...] = ()

    @field_validator("need_id")
    @classmethod
    def _need_id(cls, value: str) -> str:
        if not _REF_RE.fullmatch(value):
            raise ValueError("need_id must be a structural identifier")
        return value

    @field_validator("semantic_label", "english_query")
    @classmethod
    def _text(cls, value: str, info) -> str:
        if not value.strip() or "\n" in value or "\r" in value:
            raise ValueError(f"{info.field_name} must be single-line non-empty text")
        return value.strip()

    @field_validator("negative_terms")
    @classmethod
    def _negative(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for item in value:
            if not item.strip() or len(item) > 60:
                raise ValueError("negative terms must be short non-empty strings")
        return tuple(item.strip() for item in value)


class PageBriefDraftV5(_FrozenV5):
    """Untrusted planner output for one page (no hashes)."""

    page_id: str = Field(min_length=1, max_length=64)
    sequence: int = Field(ge=1)
    narrative_role: str = Field(min_length=2, max_length=80)
    beat_ref: str = Field(min_length=1, max_length=64)
    page_kind: Literal["photo", "illustration"]
    density: Literal["low", "medium", "high"]
    fragment_refs: tuple[str, ...] = Field(min_length=1)
    visual_priority: tuple[str, ...] = Field(min_length=1)
    asset_needs: tuple[AssetNeedQueryV5, ...] = ()

    @field_validator("page_id", "beat_ref")
    @classmethod
    def _ids(cls, value: str, info) -> str:
        if not _REF_RE.fullmatch(value):
            raise ValueError(f"{info.field_name} must be a structural identifier")
        return value

    @field_validator("narrative_role")
    @classmethod
    def _role(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("narrative_role must be non-empty")
        return value.strip()

    @field_validator("fragment_refs", "visual_priority")
    @classmethod
    def _refs(cls, value: tuple[str, ...], info) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError(f"{info.field_name} must be unique")
        return value

    @field_validator("asset_needs")
    @classmethod
    def _needs(cls, value: tuple[AssetNeedQueryV5, ...]) -> tuple[AssetNeedQueryV5, ...]:
        ids = [item.need_id for item in value]
        if len(set(ids)) != len(ids):
            raise ValueError("asset need IDs must be unique")
        if len(value) > 3:
            raise ValueError("a page may declare at most three asset needs")
        return value


class PageBriefV5(PageBriefDraftV5):
    """Durable v5 page brief with source hashes."""

    content_atom_set_sha256: str
    semantic_content_model_sha256: str
    canonical_sha256: str

    @field_validator("content_atom_set_sha256", "semantic_content_model_sha256")
    @classmethod
    def _hash(cls, value: str, info) -> str:
        if not _SHA_RE.fullmatch(value):
            raise ValueError(f"{info.field_name} must be a lowercase sha256")
        return value

    @model_validator(mode="after")
    def _integrity(self) -> "PageBriefV5":
        payload = self.model_dump(mode="json", exclude={"canonical_sha256"}, exclude_none=True)
        if self.canonical_sha256 != canonical_sha256_v5(payload):
            raise ValueError("v5 page brief canonical sha256 does not match payload")
        if not set(self.visual_priority) <= set(self.fragment_refs):
            raise ValueError("visual_priority must reference page-owned fragments")
        if self.page_kind == "illustration" and self.asset_needs:
            raise ValueError("illustration pages cannot declare photo asset needs")
        return self

    def validate_integrity(self) -> None:
        type(self).model_validate(self.model_dump(mode="python"))


class PageBriefSetDraftV5(_FrozenV5):
    pages: tuple[PageBriefDraftV5, ...] = Field(min_length=_PAGE_COUNT_RANGE[0])


class PageBriefSetV5(_FrozenV5):
    """Ordered durable v5 page briefs; coverage stays deterministic."""

    page_count: int = Field(ge=_PAGE_COUNT_RANGE[0], le=_PAGE_COUNT_RANGE[1])
    pages: tuple[PageBriefV5, ...] = Field(min_length=_PAGE_COUNT_RANGE[0])
    content_atom_set_sha256: str
    semantic_content_model_sha256: str
    canonical_sha256: str

    @field_validator("content_atom_set_sha256", "semantic_content_model_sha256", "canonical_sha256")
    @classmethod
    def _hash(cls, value: str, info) -> str:
        if not _SHA_RE.fullmatch(value):
            raise ValueError(f"{info.field_name} must be a lowercase sha256")
        return value

    @model_validator(mode="after")
    def _integrity(self) -> "PageBriefSetV5":
        if self.page_count != len(self.pages):
            raise ValueError("page_count must equal the number of page briefs")
        page_ids = [page.page_id for page in self.pages]
        if len(set(page_ids)) != len(page_ids):
            raise ValueError("page IDs must be unique")
        if [page.sequence for page in self.pages] != list(range(1, self.page_count + 1)):
            raise ValueError("page sequences must be continuous and one-based")
        if any(
            page.content_atom_set_sha256 != self.content_atom_set_sha256
            or page.semantic_content_model_sha256 != self.semantic_content_model_sha256
            for page in self.pages
        ):
            raise ValueError("page briefs must share the set-level source hashes")
        beat_refs = [page.beat_ref for page in self.pages]
        if len(set(beat_refs)) != len(beat_refs):
            raise ValueError("page beat anchors must be unique across the set")
        payload = self.model_dump(mode="json", exclude={"canonical_sha256"}, exclude_none=True)
        if self.canonical_sha256 != canonical_sha256_v5(payload):
            raise ValueError("v5 page brief set canonical sha256 does not match payload")
        return self

    def validate_integrity(self) -> None:
        type(self).model_validate(self.model_dump(mode="python"))

    @property
    def asset_needs(self) -> tuple[AssetNeedQueryV5, ...]:
        return tuple(need for page in self.pages for need in page.asset_needs)


def validate_persisted_contract_v5(value: Any, model_type: type) -> Any:
    """Revalidate one checkpoint-carried v5 contract through the JSON seam.

    Same rationale as v4: LangGraph checkpoints rebuild pydantic contracts
    with ``model_construct`` (nested tuples become lists) and strict v5
    contracts only accept arrays at the JSON boundary.
    """

    if isinstance(value, model_type):
        payload = value.model_dump(mode="json")
    elif isinstance(value, dict):
        payload = value
    else:
        raise TypeError("persisted v5 contract must be a mapping or its model type")
    return model_type.model_validate_json(canonical_json_v5(payload).encode("utf-8"))
