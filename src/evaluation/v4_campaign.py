"""Immutable, hash-bound inputs and evidence for the G4 shadow campaign.

Campaign inputs are deliberately independent of checkpoints and production
output roots.  A frozen manifest names only byte-hashed source contracts and
baseline files below each case's own bundle root.  The evidence models use the
same canonical JSON convention as the v4 attempt ledger, so later gate and
blind-review code can re-open and fail closed on any drift.
"""

from __future__ import annotations

import hashlib
import json
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator, model_validator

from src.editorial_carousel.publish_profile import resolve_publish_package_profile
from src.nodes.v4.content import content_atomizer_node, content_lock_builder_node
from src.schemas.v4.runtime import canonical_json


_SHA256_CHARS = frozenset("0123456789abcdef")
_TRUSTED_QUALITY_MANIFEST_PATH = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "llm_scene_v4" / "quality_manifest.json"
).resolve()
_TRUSTED_QUALITY_MANIFEST_SHA256 = "1671e27d1011b67001fa08e670a320f012c70d6a51f46d61d2b929cb8feabf12"


def _validate_sha256(value: str, field_name: str) -> str:
    if len(value) != 64 or any(character not in _SHA256_CHARS for character in value):
        raise ValueError(f"{field_name} must be a lowercase sha256")
    return value


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _canonical_payload(value: BaseModel | Mapping[str, Any], *, exclude: set[str]) -> dict[str, Any]:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", exclude=exclude)
    return {key: item for key, item in value.items() if key not in exclude}


def campaign_sha256(
    value: BaseModel | Mapping[str, Any], *, exclude: set[str] | None = None
) -> str:
    """Hash a campaign contract using the v4 runtime's canonical JSON rules."""

    payload = _canonical_payload(value, exclude=exclude or set())
    return _sha256_bytes(canonical_json(payload).encode("utf-8"))


def _created_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if key != "canonical_sha256"}


def campaign_page_key(case_id: str, page_id: str) -> str:
    """Return the collision-free identity used by calibration and gate evidence."""

    if not case_id or not page_id or ":" in case_id or ":" in page_id:
        raise ValueError("campaign case/page IDs must be non-empty and cannot contain ':'")
    return f"{case_id}:{page_id}"


class _FrozenCampaignModel(BaseModel):
    """Strict immutable schema boundary for every persisted G4 contract."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    _hash_field: ClassVar[str] = "canonical_sha256"

    def validate_integrity(self) -> None:
        """Re-run validators after ``model_copy`` or deserialization boundaries."""

        type(self).model_validate(self.model_dump(mode="python"))


class BaselinePageV4(_FrozenCampaignModel):
    """One byte-hashed frozen baseline or shadow page."""

    page_id: StrictStr = Field(min_length=1)
    path: StrictStr = Field(min_length=1)
    sha256: StrictStr
    canonical_sha256: StrictStr

    @field_validator("page_id")
    @classmethod
    def validate_page_id(cls, value: str) -> str:
        campaign_page_key("case", value)
        return value

    @field_validator("sha256", "canonical_sha256")
    @classmethod
    def validate_hash_shape(cls, value: str, info) -> str:
        return _validate_sha256(value, info.field_name)

    @model_validator(mode="after")
    def validate_page_hash(self) -> "BaselinePageV4":
        if self.canonical_sha256 != campaign_sha256(self, exclude={"canonical_sha256"}):
            raise ValueError("baseline page canonical_sha256 mismatch")
        return self

    @classmethod
    def create(cls, payload: Mapping[str, Any]) -> "BaselinePageV4":
        value = _created_payload(payload)
        value["canonical_sha256"] = campaign_sha256(value)
        return cls.model_validate(value)


class CampaignCaseV4(_FrozenCampaignModel):
    """One independent beauty/skincare topic with its frozen source and baseline."""

    case_id: StrictStr = Field(min_length=1)
    domain: Literal["beauty"]
    subdomain: Literal["skincare"]
    topic_fingerprint: StrictStr
    source_contract_path: StrictStr = Field(min_length=1)
    source_contract_sha256: StrictStr
    baseline_bundle_path: StrictStr = Field(min_length=1)
    baseline_manifest_sha256: StrictStr
    baseline_pages: tuple[BaselinePageV4, ...] = Field(min_length=1)
    canonical_sha256: StrictStr

    @field_validator("case_id")
    @classmethod
    def validate_case_id(cls, value: str) -> str:
        campaign_page_key(value, "page")
        return value

    @field_validator(
        "topic_fingerprint",
        "source_contract_sha256",
        "baseline_manifest_sha256",
        "canonical_sha256",
    )
    @classmethod
    def validate_hash_shape(cls, value: str, info) -> str:
        return _validate_sha256(value, info.field_name)

    @field_validator("baseline_pages", mode="before")
    @classmethod
    def tuple_pages(cls, value: Any) -> tuple[Any, ...]:
        return tuple(value)

    @model_validator(mode="after")
    def validate_case(self) -> "CampaignCaseV4":
        page_ids = tuple(page.page_id for page in self.baseline_pages)
        if len(page_ids) != len(set(page_ids)):
            raise ValueError("campaign baseline page_id values must be unique per case")
        for page in self.baseline_pages:
            campaign_page_key(self.case_id, page.page_id)
        if self.canonical_sha256 != campaign_sha256(self, exclude={"canonical_sha256"}):
            raise ValueError("campaign case canonical_sha256 mismatch")
        return self

    @classmethod
    def create(cls, payload: Mapping[str, Any]) -> "CampaignCaseV4":
        value = _created_payload(payload)
        pages = value.get("baseline_pages", ())
        value["baseline_pages"] = tuple(
            BaselinePageV4.create(page).model_dump(mode="json") for page in pages
        )
        value["canonical_sha256"] = campaign_sha256(value)
        return cls.model_validate(value)


class CampaignManifestV4(_FrozenCampaignModel):
    """The frozen input corpus for one G4 campaign."""

    campaign_id: StrictStr = Field(min_length=1)
    thresholds_sha256: StrictStr
    cases: tuple[CampaignCaseV4, ...] = Field(min_length=10)
    canonical_sha256: StrictStr

    @field_validator("thresholds_sha256", "canonical_sha256")
    @classmethod
    def validate_hash_shape(cls, value: str, info) -> str:
        return _validate_sha256(value, info.field_name)

    @field_validator("cases", mode="before")
    @classmethod
    def tuple_cases(cls, value: Any) -> tuple[Any, ...]:
        return tuple(value)

    @model_validator(mode="after")
    def validate_manifest(self) -> "CampaignManifestV4":
        case_ids = tuple(case.case_id for case in self.cases)
        if len(case_ids) != len(set(case_ids)):
            raise ValueError("campaign case_id values must be unique")
        fingerprints = tuple(case.topic_fingerprint for case in self.cases)
        if len(fingerprints) != len(set(fingerprints)):
            raise ValueError("campaign topic_fingerprint values must be unique")
        if self.canonical_sha256 != campaign_sha256(self, exclude={"canonical_sha256"}):
            raise ValueError("campaign manifest canonical_sha256 mismatch")
        return self

    @classmethod
    def create(cls, payload: Mapping[str, Any]) -> "CampaignManifestV4":
        value = _created_payload(payload)
        value["cases"] = tuple(
            CampaignCaseV4.create(case).model_dump(mode="json")
            for case in value.get("cases", ())
        )
        value["canonical_sha256"] = campaign_sha256(value)
        return cls.model_validate(value)


class BlindDecisionV4(_FrozenCampaignModel):
    """A hash-locked carousel-level blind decision for one campaign case."""

    case_id: StrictStr = Field(min_length=1)
    decision: Literal["A_BETTER", "B_BETTER", "EQUAL"]
    blind_payload_sha256: StrictStr
    critical_page_issues: tuple[StrictStr, ...] = ()
    canonical_sha256: StrictStr

    @field_validator("case_id")
    @classmethod
    def validate_case_id(cls, value: str) -> str:
        campaign_page_key(value, "page")
        return value

    @field_validator("blind_payload_sha256", "canonical_sha256")
    @classmethod
    def validate_hash_shape(cls, value: str, info) -> str:
        return _validate_sha256(value, info.field_name)

    @field_validator("critical_page_issues", mode="before")
    @classmethod
    def tuple_issues(cls, value: Any) -> tuple[Any, ...]:
        return tuple(value)

    @model_validator(mode="after")
    def validate_decision_hash(self) -> "BlindDecisionV4":
        if self.canonical_sha256 != campaign_sha256(self, exclude={"canonical_sha256"}):
            raise ValueError("blind decision canonical_sha256 mismatch")
        return self

    @classmethod
    def create(cls, payload: Mapping[str, Any]) -> "BlindDecisionV4":
        value = _created_payload(payload)
        value.setdefault("critical_page_issues", ())
        value["canonical_sha256"] = campaign_sha256(value)
        return cls.model_validate(value)


class BlindVariantIdentityV4(_FrozenCampaignModel):
    """Private, hash-bound mapping from blind labels to workflow versions."""

    A: Literal["llm_scene_v3", "llm_scene_v4"]
    B: Literal["llm_scene_v3", "llm_scene_v4"]
    canonical_sha256: StrictStr

    @field_validator("canonical_sha256")
    @classmethod
    def validate_hash_shape(cls, value: str) -> str:
        return _validate_sha256(value, "canonical_sha256")

    @model_validator(mode="after")
    def validate_identity(self) -> "BlindVariantIdentityV4":
        if self.A == self.B:
            raise ValueError("blind variants must map to distinct v3 and v4 workflows")
        if self.canonical_sha256 != campaign_sha256(self, exclude={"canonical_sha256"}):
            raise ValueError("blind variant identity canonical_sha256 mismatch")
        return self

    @classmethod
    def create(cls, payload: Mapping[str, Any]) -> "BlindVariantIdentityV4":
        value = _created_payload(payload)
        value["canonical_sha256"] = campaign_sha256(value)
        return cls.model_validate(value)


class AttemptEvidenceV4(_FrozenCampaignModel):
    """One append-only projected v4 request attempt used by the release gate."""

    attempt_id: StrictStr = Field(min_length=1)
    run_id: StrictStr = Field(min_length=1)
    candidate_id: StrictStr = Field(min_length=1)
    status: StrictStr = Field(min_length=1)
    latency_ms: StrictInt = Field(ge=0)
    canonical_sha256: StrictStr

    @field_validator("canonical_sha256")
    @classmethod
    def validate_hash_shape(cls, value: str) -> str:
        return _validate_sha256(value, "canonical_sha256")

    @model_validator(mode="after")
    def validate_attempt_hash(self) -> "AttemptEvidenceV4":
        if self.canonical_sha256 != campaign_sha256(self, exclude={"canonical_sha256"}):
            raise ValueError("attempt evidence canonical_sha256 mismatch")
        return self

    @classmethod
    def create(cls, payload: Mapping[str, Any]) -> "AttemptEvidenceV4":
        value = _created_payload(payload)
        value["canonical_sha256"] = campaign_sha256(value)
        return cls.model_validate(value)


class CampaignCaseEvidenceV4(_FrozenCampaignModel):
    """The complete, re-verifiable shadow result for one manifest case."""

    case_id: StrictStr = Field(min_length=1)
    topic_fingerprint: StrictStr
    run_id: StrictStr = Field(min_length=1)
    candidate_id: StrictStr = Field(min_length=1)
    v4_pages: tuple[BaselinePageV4, ...] = Field(min_length=1)
    attempts: tuple[AttemptEvidenceV4, ...]
    aesthetic_revision_count: StrictInt = Field(ge=0)
    decision: BlindDecisionV4 | None = None
    blind_variant_identity: BlindVariantIdentityV4 | None = None
    critical_regression_page_keys: tuple[StrictStr, ...] = ()
    canonical_sha256: StrictStr

    @field_validator("case_id")
    @classmethod
    def validate_case_id(cls, value: str) -> str:
        campaign_page_key(value, "page")
        return value

    @field_validator("topic_fingerprint", "canonical_sha256")
    @classmethod
    def validate_hash_shape(cls, value: str, info) -> str:
        return _validate_sha256(value, info.field_name)

    @field_validator("v4_pages", "attempts", "critical_regression_page_keys", mode="before")
    @classmethod
    def tuple_values(cls, value: Any) -> tuple[Any, ...]:
        return tuple(value)

    @model_validator(mode="after")
    def validate_case_evidence(self) -> "CampaignCaseEvidenceV4":
        page_ids = tuple(page.page_id for page in self.v4_pages)
        if len(page_ids) != len(set(page_ids)):
            raise ValueError("campaign evidence v4 page_id values must be unique per case")
        if len({attempt.attempt_id for attempt in self.attempts}) != len(self.attempts):
            raise ValueError("campaign evidence attempt_id values must be unique per case")
        if self.decision is not None and self.decision.case_id != self.case_id:
            raise ValueError("blind decision case_id must match campaign evidence case_id")
        if self.decision is not None and self.blind_variant_identity is None:
            raise ValueError(
                "post-review campaign evidence requires private A/B identity with its blind decision"
            )
        known_page_keys = {
            campaign_page_key(self.case_id, page.page_id) for page in self.v4_pages
        }
        if any(key not in known_page_keys for key in self.critical_regression_page_keys):
            raise ValueError(
                "critical regression page keys must be exact case-qualified v4 page IDs"
            )
        if self.canonical_sha256 != campaign_sha256(self, exclude={"canonical_sha256"}):
            raise ValueError("campaign case evidence canonical_sha256 mismatch")
        return self

    def validate_integrity(self) -> None:
        super().validate_integrity()
        for page in self.v4_pages:
            page.validate_integrity()
        for attempt in self.attempts:
            attempt.validate_integrity()
        if self.decision is not None:
            self.decision.validate_integrity()
        if self.blind_variant_identity is not None:
            self.blind_variant_identity.validate_integrity()

    @classmethod
    def create(cls, payload: Mapping[str, Any]) -> "CampaignCaseEvidenceV4":
        value = _created_payload(payload)
        value.setdefault("decision", None)
        value.setdefault("blind_variant_identity", None)
        value.setdefault("critical_regression_page_keys", ())
        value["v4_pages"] = tuple(
            BaselinePageV4.create(page).model_dump(mode="json")
            for page in value.get("v4_pages", ())
        )
        value["attempts"] = tuple(
            AttemptEvidenceV4.create(attempt).model_dump(mode="json")
            for attempt in value.get("attempts", ())
        )
        if value.get("decision") is not None:
            value["decision"] = BlindDecisionV4.create(value["decision"]).model_dump(mode="json")
        if value.get("blind_variant_identity") is not None:
            value["blind_variant_identity"] = BlindVariantIdentityV4.create(
                value["blind_variant_identity"]
            ).model_dump(mode="json")
        value["canonical_sha256"] = campaign_sha256(value)
        return cls.model_validate(value)


class CampaignEvidenceV4(_FrozenCampaignModel):
    """All append-only evidence needed to derive a G4 release decision."""

    campaign_id: StrictStr = Field(min_length=1)
    campaign_manifest_sha256: StrictStr
    cases: tuple[CampaignCaseEvidenceV4, ...] = Field(min_length=1)
    canonical_sha256: StrictStr

    @field_validator("campaign_manifest_sha256", "canonical_sha256")
    @classmethod
    def validate_hash_shape(cls, value: str, info) -> str:
        return _validate_sha256(value, info.field_name)

    @field_validator("cases", mode="before")
    @classmethod
    def tuple_cases(cls, value: Any) -> tuple[Any, ...]:
        return tuple(value)

    @model_validator(mode="after")
    def validate_evidence_hash(self) -> "CampaignEvidenceV4":
        if len({case.case_id for case in self.cases}) != len(self.cases):
            raise ValueError("campaign evidence case_id values must be unique")
        if self.canonical_sha256 != campaign_sha256(self, exclude={"canonical_sha256"}):
            raise ValueError("campaign evidence canonical_sha256 mismatch")
        return self

    def validate_integrity(self, manifest: CampaignManifestV4 | None = None) -> None:
        super().validate_integrity()
        for case in self.cases:
            case.validate_integrity()
        if manifest is None:
            return
        manifest.validate_integrity()
        if self.campaign_id != manifest.campaign_id:
            raise ValueError("campaign evidence campaign_id does not match manifest")
        if self.campaign_manifest_sha256 != manifest.canonical_sha256:
            raise ValueError("campaign evidence campaign_manifest_sha256 mismatch")
        cases_by_id = {case.case_id: case for case in self.cases}
        manifest_cases = {case.case_id: case for case in manifest.cases}
        if set(cases_by_id) != set(manifest_cases):
            raise ValueError("campaign evidence case IDs must exactly match the manifest")
        for case_id, case in cases_by_id.items():
            if case.topic_fingerprint != manifest_cases[case_id].topic_fingerprint:
                raise ValueError("campaign evidence topic_fingerprint does not match manifest")

    @classmethod
    def create(cls, payload: Mapping[str, Any]) -> "CampaignEvidenceV4":
        value = _created_payload(payload)
        value["cases"] = tuple(
            CampaignCaseEvidenceV4.create(case).model_dump(mode="json")
            for case in value.get("cases", ())
        )
        value["canonical_sha256"] = campaign_sha256(value)
        return cls.model_validate(value)


def _regular_file_below(path: str, *, root: Path, label: str) -> tuple[Path, bytes]:
    """Open one regular, no-symlink file only if every component stays in ``root``."""

    root = Path(root)
    try:
        root_stat = root.lstat()
    except FileNotFoundError as error:
        raise ValueError(f"{label} bundle root does not exist") from error
    if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
        raise ValueError(f"{label} bundle root must be a real directory")
    root = root.resolve(strict=True)
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        relative = candidate.relative_to(root)
    except ValueError as error:
        raise ValueError(f"{label} must be contained below its declared bundle root") from error
    current = root
    for part in relative.parts:
        current = current / part
        try:
            current_stat = current.lstat()
        except FileNotFoundError as error:
            raise ValueError(f"{label} does not exist") from error
        if stat.S_ISLNK(current_stat.st_mode):
            raise ValueError(f"{label} cannot traverse a symlink")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(root) or not stat.S_ISREG(resolved.stat().st_mode):
        raise ValueError(f"{label} must be a regular file contained below its declared bundle root")
    return resolved, resolved.read_bytes()


def _validate_baseline_manifest(case: CampaignCaseV4, raw: bytes) -> tuple[Mapping[str, Any], ...]:
    """Ensure the hash-bound manifest describes exactly the pages this case names."""

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("baseline manifest must be valid UTF-8 JSON") from error
    if not isinstance(payload, dict) or payload.get("case_id") != case.case_id:
        raise ValueError("baseline manifest case_id does not match campaign case")
    if payload.get("source_contract_sha256") != case.source_contract_sha256:
        raise ValueError("baseline manifest source_contract_sha256 does not match case")
    pages = payload.get("pages")
    if not isinstance(pages, list):
        raise ValueError("baseline manifest must contain pages")
    expected = [(page.page_id, page.sha256) for page in case.baseline_pages]
    observed: list[tuple[Any, Any]] = []
    declared_pages: list[Mapping[str, Any]] = []
    for page in pages:
        if not isinstance(page, dict):
            raise ValueError("baseline manifest pages must be objects")
        if not isinstance(page.get("path"), str) or not page["path"]:
            raise ValueError("baseline manifest pages must declare a path")
        observed.append((page.get("page_id"), page.get("sha256")))
        declared_pages.append(page)
    if observed != expected:
        raise ValueError("baseline manifest pages do not match campaign case")
    return tuple(declared_pages)


def _validate_source_contract(case: CampaignCaseV4, raw: bytes) -> None:
    """Re-open a frozen source through the profile and v4 ContentLock boundary."""

    try:
        source = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("source contract must be valid UTF-8 JSON") from error
    if not isinstance(source, dict):
        raise ValueError("source contract must be a publish-package object")
    if source.get("domain") != case.domain:
        raise ValueError("source contract domain does not match campaign case")
    try:
        resolve_publish_package_profile(source)
        atomized = content_atomizer_node({"publish_package": source})
        content_lock_builder_node({**atomized, "publish_package": source})
    except (TypeError, ValueError) as error:
        raise ValueError("source contract failed publish-package/profile/content-lock validation") from error


def load_campaign_manifest(path: Path, *, quality_manifest_path: Path) -> CampaignManifestV4:
    """Load a frozen campaign only after rechecking all byte and path bindings."""

    try:
        payload = json.loads(Path(path).read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("campaign manifest must be readable UTF-8 JSON") from error
    manifest = CampaignManifestV4.model_validate(payload)
    manifest.validate_integrity()

    try:
        provided_quality_path = Path(quality_manifest_path).resolve(strict=True)
        quality_bytes = _TRUSTED_QUALITY_MANIFEST_PATH.read_bytes()
        quality_payload = json.loads(quality_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("trusted quality manifest must be readable UTF-8 JSON") from error
    if provided_quality_path != _TRUSTED_QUALITY_MANIFEST_PATH:
        raise ValueError("quality manifest must be the trusted G4 quality fixture")
    if _sha256_bytes(quality_bytes) != _TRUSTED_QUALITY_MANIFEST_SHA256:
        raise ValueError("trusted quality manifest sha256 drifted from the approved G4 fixture")
    if not isinstance(quality_payload, dict) or not isinstance(quality_payload.get("campaign"), dict):
        raise ValueError("trusted quality manifest must declare campaign thresholds")
    if manifest.thresholds_sha256 != _TRUSTED_QUALITY_MANIFEST_SHA256:
        raise ValueError("campaign thresholds_sha256 does not match the trusted G4 fixture")

    for case in manifest.cases:
        bundle_root = Path(case.baseline_bundle_path)
        _, source_bytes = _regular_file_below(
            case.source_contract_path, root=bundle_root, label="source contract"
        )
        if _sha256_bytes(source_bytes) != case.source_contract_sha256:
            raise ValueError("source contract sha256 does not match campaign case")
        _validate_source_contract(case, source_bytes)
        _, baseline_manifest_bytes = _regular_file_below(
            "baseline-manifest.json", root=bundle_root, label="baseline manifest"
        )
        if _sha256_bytes(baseline_manifest_bytes) != case.baseline_manifest_sha256:
            raise ValueError("baseline manifest sha256 does not match campaign case")
        manifest_pages = _validate_baseline_manifest(case, baseline_manifest_bytes)
        for page, manifest_page in zip(case.baseline_pages, manifest_pages, strict=True):
            manifest_page_path, _ = _regular_file_below(
                manifest_page["path"], root=bundle_root, label="baseline manifest page"
            )
            page_path, page_bytes = _regular_file_below(
                page.path, root=bundle_root, label="baseline page"
            )
            if manifest_page_path != page_path:
                raise ValueError("baseline manifest page path does not match campaign case page binding")
            if _sha256_bytes(page_bytes) != page.sha256:
                raise ValueError("baseline page sha256 does not match campaign case")
    return manifest


__all__ = [
    "AttemptEvidenceV4",
    "BaselinePageV4",
    "BlindDecisionV4",
    "BlindVariantIdentityV4",
    "CampaignCaseEvidenceV4",
    "CampaignCaseV4",
    "CampaignEvidenceV4",
    "CampaignManifestV4",
    "campaign_page_key",
    "campaign_sha256",
    "load_campaign_manifest",
]
