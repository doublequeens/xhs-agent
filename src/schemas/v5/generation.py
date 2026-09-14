"""v5 generation evidence: per-page traceable (not replayable) records."""

from __future__ import annotations

import re

from pydantic import Field, field_validator, model_validator

from .content import _FrozenV5, canonical_sha256_v5

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def _hash(value: str, name: str) -> str:
    if not _SHA_RE.fullmatch(value):
        raise ValueError(f"{name} must be a lowercase sha256")
    return value


class GenerationEvidenceV5(_FrozenV5):
    """Everything that determined one generated page, hash-bound.

    The publish attestation aggregates these records: prompt text, model,
    reference images (with license provenance), prior-page thumbnails, and
    verification/repaint history. Two runs never replay the same bytes; the
    evidence chain makes every published byte traceable instead.
    """

    page_id: str = Field(min_length=1, max_length=64)
    prompt_sha256: str
    model: str = Field(min_length=1, max_length=128)
    reference_image_sha256s: tuple[str, ...] = ()
    reference_license_provenance: tuple[str, ...] = ()
    prior_thumbnail_sha256s: tuple[str, ...] = ()
    generated_png_sha256: str
    generation_attempt: int = Field(ge=1)
    canonical_sha256: str

    @field_validator(
        "prompt_sha256",
        "generated_png_sha256",
    )
    @classmethod
    def _single_hash(cls, value: str, info) -> str:
        return _hash(value, info.field_name)

    @field_validator("reference_image_sha256s", "prior_thumbnail_sha256s")
    @classmethod
    def _hash_tuple(cls, value: tuple[str, ...], info) -> tuple[str, ...]:
        for item in value:
            _hash(item, info.field_name)
        if len(set(value)) != len(value):
            raise ValueError(f"{info.field_name} must be unique")
        return value

    @field_validator("reference_license_provenance")
    @classmethod
    def _provenance(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for item in value:
            if not item.strip() or len(item) > 200 or any(ord(c) < 0x20 for c in item):
                raise ValueError("license provenance entries must be short safe strings")
        return value

    @model_validator(mode="after")
    def _integrity(self) -> "GenerationEvidenceV5":
        if len(self.reference_license_provenance) not in (0, len(self.reference_image_sha256s)):
            raise ValueError("license provenance must match reference images or be empty")
        payload = self.model_dump(mode="json", exclude={"canonical_sha256"}, exclude_none=True)
        if self.canonical_sha256 != canonical_sha256_v5(payload):
            raise ValueError("generation evidence canonical sha256 does not match payload")
        return self


class RepaintRecordV5(_FrozenV5):
    """One local text-region repaint applied to a generated page."""

    page_id: str = Field(min_length=1, max_length=64)
    repainted_png_sha256: str
    repainted_fragment_refs: tuple[str, ...] = Field(min_length=1)
    repaint_attempt: int = Field(ge=1)
    canonical_sha256: str

    @field_validator("repainted_png_sha256")
    @classmethod
    def _png_hash(cls, value: str) -> str:
        return _hash(value, "repainted_png_sha256")

    @model_validator(mode="after")
    def _integrity(self) -> "RepaintRecordV5":
        payload = self.model_dump(mode="json", exclude={"canonical_sha256"}, exclude_none=True)
        if self.canonical_sha256 != canonical_sha256_v5(payload):
            raise ValueError("repaint record canonical sha256 does not match payload")
        return self


class PageGenerationRecordV5(_FrozenV5):
    """Aggregated per-page record entering the publish attestation."""

    page_id: str = Field(min_length=1, max_length=64)
    evidence: GenerationEvidenceV5
    repaints: tuple[RepaintRecordV5, ...] = ()
    final_png_sha256: str
    verified_text_pass: bool
    canonical_sha256: str

    @field_validator("final_png_sha256")
    @classmethod
    def _final(cls, value: str) -> str:
        return _hash(value, "final_png_sha256")

    @model_validator(mode="after")
    def _integrity(self) -> "PageGenerationRecordV5":
        if self.final_png_sha256 != (
            self.repaints[-1].repainted_png_sha256 if self.repaints else self.evidence.generated_png_sha256
        ):
            raise ValueError("final png must be the last repaint or the generated original")
        if self.evidence.page_id != self.page_id or any(
            item.page_id != self.page_id for item in self.repaints
        ):
            raise ValueError("generation record parts must reference the same page")
        payload = self.model_dump(mode="json", exclude={"canonical_sha256"}, exclude_none=True)
        if self.canonical_sha256 != canonical_sha256_v5(payload):
            raise ValueError("page generation record canonical sha256 does not match payload")
        return self
