"""Auditable blind decisions and sanitized G4 campaign reporting.

The public tree contains complete anonymous A/B carousels.  A separate private
tree binds the unpredictable label assignment to the frozen campaign, exact
public payload, and exact source-version bytes.  Identity records are not
returned until the complete append-only decision set has been reopened and
verified.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Literal, Mapping

from src.schemas.v4.runtime import canonical_json

from .v4_baseline import _rename_no_replace, _validate_case_id_component
from .v4_calibration import CalibrationResult
from .v4_campaign import (
    BlindDecisionV4,
    BlindVariantIdentityV4,
    CampaignCaseEvidenceV4,
    CampaignEvidenceV4,
    CampaignManifestV4,
    campaign_sha256,
)
from .v4_campaign_gate import CampaignThresholdsV4, ReleaseGateResult
from .v4_campaign_runner import validate_campaign_artifact_path
from .v4_comparison import (
    VariantBundle,
    _verified_png_bytes,
    build_blind_report,
    compose_blind_package,
)


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_REPORT_TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_ANONYMOUS_PAGE_RE = re.compile(r"^([AB]):([1-9][0-9]*)$")
_SOURCE_TREE_ID_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_VERSIONS = frozenset({"llm_scene_v3", "llm_scene_v4"})
_REVIEWER_ROLES = frozenset({"independent-blind-reviewer"})
_VERIFICATION_OUTCOMES = frozenset({"PASSED", "FAILED", "NOT_RUN"})
_VERIFICATION_ORIGINS = frozenset({"OPERATOR_RECORDED"})
_VERIFICATION_COMMAND_IDS = (
    "g4-offline-tests",
    "compileall",
    "main-help",
    "campaign-help",
    "diff-check",
)
_APPROVAL_STATUSES = frozenset(
    {"PENDING_OWNER_APPROVAL", "OWNER_APPROVED", "OWNER_REJECTED"}
)
_EVIDENCE_SCOPES = frozenset({"CAMPAIGN_STATE", "LIVE_CAMPAIGN", "OFFLINE_FIXTURE"})


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical_bytes(payload: Mapping[str, object]) -> bytes:
    return canonical_json(dict(payload)).encode("utf-8")


def _hashed_payload(payload: Mapping[str, object]) -> dict[str, object]:
    body = dict(payload)
    body["canonical_sha256"] = campaign_sha256(body)
    return body


@dataclass(frozen=True, slots=True)
class VerificationCommandEvidenceV4:
    """One closed verification outcome; no raw command or log text is accepted."""

    command_id: str
    outcome: Literal["PASSED", "FAILED", "NOT_RUN"]
    passed_count: int
    failed_count: int
    skipped_count: int

    def __post_init__(self) -> None:
        if (
            type(self.command_id) is not str
            or self.command_id not in _VERIFICATION_COMMAND_IDS
        ):
            raise ValueError("verification command_id is not canonical")
        if type(self.outcome) is not str or self.outcome not in _VERIFICATION_OUTCOMES:
            raise ValueError("verification outcome is invalid")
        counts = (self.passed_count, self.failed_count, self.skipped_count)
        if any(type(count) is not int or count < 0 for count in counts):
            raise ValueError("verification counts must be non-negative integers")
        if self.outcome == "PASSED" and (
            self.passed_count < 1 or self.failed_count != 0
        ):
            raise ValueError("PASSED verification counts are inconsistent")
        if self.outcome == "FAILED" and self.failed_count < 1:
            raise ValueError("FAILED verification counts are inconsistent")
        if self.outcome == "NOT_RUN" and any(counts):
            raise ValueError("NOT_RUN verification counts are inconsistent")

    @classmethod
    def from_mapping(
        cls, payload: Mapping[str, object]
    ) -> "VerificationCommandEvidenceV4":
        if not isinstance(payload, Mapping) or set(payload) != {
            "command_id",
            "outcome",
            "passed_count",
            "failed_count",
            "skipped_count",
        }:
            raise ValueError("verification command evidence has an invalid shape")
        return cls(
            command_id=payload["command_id"],
            outcome=payload["outcome"],
            passed_count=payload["passed_count"],
            failed_count=payload["failed_count"],
            skipped_count=payload["skipped_count"],
        )


@dataclass(frozen=True, slots=True)
class VerificationEvidenceV4:
    """Operator-recorded verification bound to one tested source tree."""

    source_tree_id: str
    origin: Literal["OPERATOR_RECORDED"]
    commands: tuple[VerificationCommandEvidenceV4, ...]

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if (
            type(self.source_tree_id) is not str
            or not _SOURCE_TREE_ID_RE.fullmatch(self.source_tree_id)
        ):
            raise ValueError("verification source_tree_id must be a Git tree identity")
        if type(self.origin) is not str or self.origin not in _VERIFICATION_ORIGINS:
            raise ValueError("verification origin is invalid")
        if type(self.commands) is not tuple or not self.commands:
            raise ValueError("verification commands must be a non-empty tuple")
        if any(
            not isinstance(command, VerificationCommandEvidenceV4)
            for command in self.commands
        ):
            raise ValueError("verification commands contain an invalid record")
        command_ids = tuple(command.command_id for command in self.commands)
        if len(set(command_ids)) != len(command_ids):
            raise ValueError("verification command_id values must be unique")

    @classmethod
    def from_mapping(cls, payload: Mapping[str, object]) -> "VerificationEvidenceV4":
        if not isinstance(payload, Mapping) or set(payload) != {
            "source_tree_id",
            "origin",
            "commands",
        }:
            raise ValueError("verification evidence has an invalid shape")
        commands = payload["commands"]
        if not isinstance(commands, list):
            raise ValueError("verification evidence commands must be a JSON array")
        return cls(
            source_tree_id=payload["source_tree_id"],
            origin=payload["origin"],
            commands=tuple(
                VerificationCommandEvidenceV4.from_mapping(command)
                for command in commands
            ),
        )

    @property
    def status(self) -> Literal["PASSED", "FAILED", "INCOMPLETE"]:
        if any(command.outcome == "FAILED" for command in self.commands):
            return "FAILED"
        by_id = {command.command_id: command for command in self.commands}
        if set(by_id) != set(_VERIFICATION_COMMAND_IDS) or any(
            by_id[command_id].outcome != "PASSED"
            for command_id in _VERIFICATION_COMMAND_IDS
            if command_id in by_id
        ):
            return "INCOMPLETE"
        return "PASSED"


def _safe_report_token(value: str, *, label: str) -> str:
    if type(value) is not str or not _SAFE_REPORT_TOKEN_RE.fullmatch(value):
        raise ValueError(f"{label} must be one sanitized identifier")
    return value


def _read_below(root: Path, relative: str, *, label: str) -> bytes:
    """Read a regular file without following any path-component symlink."""

    try:
        root_info = root.lstat()
    except OSError as error:
        raise ValueError(f"{label} root is missing") from error
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise ValueError(f"{label} root must be a real directory")
    path = PurePosixPath(relative)
    if path.is_absolute() or not path.parts or any(
        part in {"", ".", ".."} or "\\" in part for part in path.parts
    ):
        raise ValueError(f"{label} path escapes its root")
    current = root
    for index, part in enumerate(path.parts):
        current = current / part
        try:
            info = current.lstat()
        except OSError as error:
            raise ValueError(f"{label} is missing") from error
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(f"{label} cannot traverse a symlink")
        if index < len(path.parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"{label} has a non-directory parent")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{label} must be a real regular file")
    before = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    raw = current.read_bytes()
    after_info = current.lstat()
    after = (
        after_info.st_dev,
        after_info.st_ino,
        after_info.st_size,
        after_info.st_mtime_ns,
    )
    if before != after or stat.S_ISLNK(after_info.st_mode):
        raise ValueError(f"{label} changed while being verified")
    return raw


def _exclusive_json(path: Path, payload: Mapping[str, object], *, private: bool) -> None:
    raw = _canonical_bytes(payload)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600 if private else 0o644)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())


def _json_object(raw: bytes, *, label: str) -> dict[str, object]:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{label} must be readable UTF-8 JSON") from error
    if not isinstance(payload, dict):
        raise ValueError(f"{label} must contain one JSON object")
    return payload


def _source_descriptor(bundle: VariantBundle) -> dict[str, object]:
    pages = []
    seen_page_ids: set[str] = set()
    for page in bundle.pages:
        if type(page.page_id) is not str or not page.page_id or page.page_id in seen_page_ids:
            raise ValueError("comparison source page IDs must be non-empty and unique")
        seen_page_ids.add(page.page_id)
        _raw, digest = _verified_png_bytes(page.image_path)
        pages.append({"page_id": page.page_id, "sha256": digest})
    if not pages:
        raise ValueError("comparison source must contain at least one page")
    return {
        "pages": pages,
        "contact_sheet_sha256": _verified_png_bytes(bundle.contact_sheet_path)[1],
    }


def _validate_baseline_bundle(case, bundle: VariantBundle) -> None:
    baseline_root = Path(case.baseline_bundle_path)
    manifest_raw = _read_below(
        baseline_root, "baseline-manifest.json", label="baseline manifest"
    )
    if _sha256(manifest_raw) != case.baseline_manifest_sha256:
        raise ValueError("baseline manifest sha256 does not match the frozen campaign")
    manifest = _json_object(manifest_raw, label="baseline manifest")
    contact = manifest.get("contact_sheet")
    if (
        not isinstance(contact, dict)
        or set(contact) != {"path", "sha256"}
        or not isinstance(contact["path"], str)
        or not isinstance(contact["sha256"], str)
        or not _SHA256_RE.fullmatch(contact["sha256"])
    ):
        raise ValueError("baseline contact sheet binding is invalid")
    contact_raw = _read_below(
        baseline_root, contact["path"], label="baseline contact sheet"
    )
    try:
        bound_contact_path = (baseline_root / contact["path"]).resolve(strict=True)
        supplied_contact_path = bundle.contact_sheet_path.resolve(strict=True)
    except OSError as error:
        raise ValueError("baseline contact sheet is missing") from error
    if (
        _sha256(contact_raw) != contact["sha256"]
        or supplied_contact_path != bound_contact_path
    ):
        raise ValueError("baseline contact sheet does not match the frozen manifest")
    expected = tuple((page.page_id, page.sha256, Path(page.path)) for page in case.baseline_pages)
    observed = []
    for page in bundle.pages:
        try:
            same_path = page.image_path.resolve(strict=True) == Path(
                next(item[2] for item in expected if item[0] == page.page_id)
            ).resolve(strict=True)
        except (OSError, StopIteration) as error:
            raise ValueError("baseline comparison pages do not match the frozen campaign") from error
        raw = page.image_path.read_bytes()
        observed.append((page.page_id, _sha256(raw), same_path))
    if tuple((page_id, digest) for page_id, digest, _path in expected) != tuple(
        (page_id, digest) for page_id, digest, _same in observed
    ) or not all(same for _page_id, _digest, same in observed):
        raise ValueError("baseline comparison pages do not match the frozen campaign")


def _case_public_payload(
    public_root: Path,
    case_id: str,
    expected_sha256: str,
) -> dict[str, object]:
    try:
        raw = _read_below(
            public_root, f"{case_id}/blind-payload.json", label="public blind package"
        )
        if _sha256(raw) != expected_sha256:
            raise ValueError("public blind package payload sha256 mismatch")
        payload = _json_object(raw, label="public blind package payload")
        if set(payload) != {"variants"} or not isinstance(payload["variants"], dict):
            raise ValueError("public blind package payload shape is invalid")
        variants = payload["variants"]
        if set(variants) != {"A", "B"}:
            raise ValueError("public blind package variants must be exactly A and B")
        expected_files = {"blind-payload.json"}
        for side in ("A", "B"):
            variant = variants[side]
            if not isinstance(variant, dict) or set(variant) != {
                "page_count",
                "pages",
                "contact_sheet",
            }:
                raise ValueError("public blind package variant shape is invalid")
            pages = variant["pages"]
            if (
                type(variant["page_count"]) is not int
                or not isinstance(pages, list)
                or variant["page_count"] != len(pages)
                or not pages
            ):
                raise ValueError("public blind package page count is invalid")
            for ordinal, page in enumerate(pages, start=1):
                if (
                    not isinstance(page, dict)
                    or set(page) != {"ordinal", "sha256"}
                    or page["ordinal"] != ordinal
                    or not isinstance(page["sha256"], str)
                    or not _SHA256_RE.fullmatch(page["sha256"])
                ):
                    raise ValueError("public blind package page descriptor is invalid")
                relative = f"{case_id}/{side}/pages/{ordinal:02d}.png"
                if _sha256(_read_below(public_root, relative, label="public blind package")) != page["sha256"]:
                    raise ValueError("public blind package page sha256 mismatch")
                expected_files.add(f"{side}/pages/{ordinal:02d}.png")
            contact = variant["contact_sheet"]
            if (
                not isinstance(contact, dict)
                or set(contact) != {"sha256"}
                or not isinstance(contact["sha256"], str)
                or not _SHA256_RE.fullmatch(contact["sha256"])
            ):
                raise ValueError("public blind package contact descriptor is invalid")
            if _sha256(
                _read_below(
                    public_root,
                    f"{case_id}/{side}/contact-sheet.png",
                    label="public blind package",
                )
            ) != contact["sha256"]:
                raise ValueError("public blind package contact sha256 mismatch")
            expected_files.add(f"{side}/contact-sheet.png")
        case_root = public_root / case_id
        observed_files: set[str] = set()
        for directory, directory_names, file_names in os.walk(case_root, followlinks=False):
            directory_path = Path(directory)
            for name in tuple(directory_names):
                if (directory_path / name).is_symlink():
                    raise ValueError("public blind package cannot contain symlink directories")
            for name in file_names:
                file_path = directory_path / name
                if file_path.is_symlink():
                    raise ValueError("public blind package cannot contain symlink files")
                observed_files.add(file_path.relative_to(case_root).as_posix())
        if observed_files != expected_files:
            raise ValueError("public blind package files do not exactly match its payload")
        return payload
    except (OSError, RuntimeError, ValueError) as error:
        if isinstance(error, ValueError) and "public blind package" in str(error):
            raise
        raise ValueError("public blind package verification failed") from error


@dataclass(frozen=True, slots=True)
class BlindCampaignWorkspaceV4:
    """A reopened campaign workspace; private identities remain sealed by default."""

    manifest: CampaignManifestV4
    root: Path

    @property
    def public_root(self) -> Path:
        return self.root / "public"

    @property
    def private_root(self) -> Path:
        return self.root / "private"

    @property
    def decisions_root(self) -> Path:
        return self.root / "decisions"

    @property
    def case_ids(self) -> tuple[str, ...]:
        return tuple(case.case_id for case in self.manifest.cases)

    def _workspace_manifest(self) -> dict[str, object]:
        raw = _read_below(
            self.private_root,
            "workspace-manifest.json",
            label="private workspace manifest",
        )
        payload = _json_object(raw, label="private workspace manifest")
        canonical = payload.get("canonical_sha256")
        if not isinstance(canonical, str) or canonical != campaign_sha256(
            payload, exclude={"canonical_sha256"}
        ):
            raise ValueError("private workspace manifest canonical_sha256 mismatch")
        if (
            payload.get("campaign_id") != self.manifest.campaign_id
            or payload.get("campaign_manifest_sha256") != self.manifest.canonical_sha256
        ):
            raise ValueError("workspace campaign binding does not match the requested manifest")
        cases = payload.get("cases")
        if not isinstance(cases, list) or tuple(
            item.get("case_id") if isinstance(item, dict) else None for item in cases
        ) != self.case_ids:
            raise ValueError("workspace case set does not exactly match the campaign manifest")
        return payload

    def _case_binding(self, case_id: str) -> dict[str, object]:
        _validate_case_id_component(case_id)
        for item in self._workspace_manifest()["cases"]:
            if item["case_id"] == case_id:
                return item
        raise ValueError("case_id is not in the blind campaign workspace")

    def blind_payload_sha256(self, case_id: str) -> str:
        binding = self._case_binding(case_id)
        digest = binding.get("blind_payload_sha256")
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise ValueError("workspace blind payload binding is invalid")
        _case_public_payload(self.public_root, case_id, digest)
        return digest

    def write_decision(self, decision: BlindDecisionV4) -> Path:
        decision.validate_integrity()
        binding = self._case_binding(decision.case_id)
        if decision.blind_payload_sha256 != binding["blind_payload_sha256"]:
            raise ValueError("blind decision payload hash does not match the campaign workspace")
        payload = _case_public_payload(
            self.public_root, decision.case_id, decision.blind_payload_sha256
        )
        variants = payload["variants"]
        for issue in decision.critical_page_issues:
            match = _ANONYMOUS_PAGE_RE.fullmatch(issue)
            if match is None:
                raise ValueError("critical page issue must use anonymous side and ordinal")
            side, raw_ordinal = match.groups()
            if int(raw_ordinal) > variants[side]["page_count"]:
                raise ValueError("critical page issue is not in the blind payload")
        destination = self.decisions_root / f"{decision.case_id}.json"
        try:
            _exclusive_json(destination, decision.model_dump(mode="json"), private=True)
        except FileExistsError as error:
            raise FileExistsError(
                f"blind decision already exists for {decision.case_id}"
            ) from error
        return destination

    def _identity_record(self, case_id: str) -> dict[str, object]:
        binding = self._case_binding(case_id)
        raw = _read_below(
            self.private_root,
            f"identities/{case_id}.json",
            label="private identity mapping",
        )
        if _sha256(raw) != binding.get("identity_record_sha256"):
            raise ValueError("private identity mapping bytes do not match workspace manifest")
        record = _json_object(raw, label="private identity mapping")
        if record.get("canonical_sha256") != campaign_sha256(
            record, exclude={"canonical_sha256"}
        ):
            raise ValueError("private identity mapping canonical_sha256 mismatch")
        if (
            record.get("campaign_id") != self.manifest.campaign_id
            or record.get("campaign_manifest_sha256") != self.manifest.canonical_sha256
            or record.get("case_id") != case_id
            or record.get("blind_payload_sha256") != binding["blind_payload_sha256"]
        ):
            raise ValueError("private identity mapping campaign binding mismatch")
        return record

    def _validated_identity(self, case_id: str) -> BlindVariantIdentityV4:
        binding = self._case_binding(case_id)
        payload = _case_public_payload(
            self.public_root, case_id, binding["blind_payload_sha256"]
        )
        record = self._identity_record(case_id)
        identity_raw = record.get("identity")
        sources = record.get("sources")
        if not isinstance(identity_raw, dict) or set(identity_raw) != {"A", "B"}:
            raise ValueError("private identity mapping is invalid")
        if (
            set(identity_raw.values()) != _VERSIONS
            or not isinstance(sources, dict)
            or set(sources) != _VERSIONS
        ):
            raise ValueError("private identity mapping must bind exact v3/v4 sources")
        case = next(item for item in self.manifest.cases if item.case_id == case_id)
        baseline = sources["llm_scene_v3"]
        expected_baseline = [
            {"page_id": page.page_id, "sha256": page.sha256}
            for page in case.baseline_pages
        ]
        if not isinstance(baseline, dict) or baseline.get("pages") != expected_baseline:
            raise ValueError("private identity baseline bytes do not match the campaign")
        for side in ("A", "B"):
            source = sources[identity_raw[side]]
            variant = payload["variants"][side]
            if not isinstance(source, dict):
                raise ValueError("private identity source descriptor is invalid")
            source_hashes = [
                item.get("sha256")
                for item in source.get("pages", ())
                if isinstance(item, dict)
            ]
            public_hashes = [item["sha256"] for item in variant["pages"]]
            if (
                source_hashes != public_hashes
                or source.get("contact_sheet_sha256")
                != variant["contact_sheet"]["sha256"]
            ):
                raise ValueError(
                    "private identity source bytes do not match the public payload"
                )
        return BlindVariantIdentityV4.create(identity_raw)

    def unseal_identities(self) -> dict[str, BlindVariantIdentityV4]:
        decisions = load_blind_decisions(self)
        if tuple(decision.case_id for decision in decisions) != self.case_ids:
            raise ValueError("all campaign decisions must be locked before identities can be unsealed")
        identities: dict[str, BlindVariantIdentityV4] = {}
        for decision in decisions:
            case_id = decision.case_id
            identities[case_id] = self._validated_identity(case_id)
        return identities


def write_blind_workspace(
    manifest: CampaignManifestV4,
    bundles: Mapping[str, tuple[VariantBundle, VariantBundle]],
    output_root: Path,
) -> BlindCampaignWorkspaceV4:
    """Write all anonymous packages and private bindings as one immutable stage."""

    manifest.validate_integrity()
    _safe_report_token(manifest.campaign_id, label="campaign_id")
    for case in manifest.cases:
        _validate_case_id_component(case.case_id)
    expected_case_ids = tuple(case.case_id for case in manifest.cases)
    if set(bundles) != set(expected_case_ids) or len(bundles) != len(expected_case_ids):
        raise ValueError("comparison bundles must exactly match campaign case IDs")
    output_root = validate_campaign_artifact_path(
        output_root, label="blind campaign workspace"
    )
    if output_root.exists() or output_root.is_symlink():
        raise FileExistsError(f"blind campaign workspace already exists: {output_root}")
    output_root.parent.mkdir(parents=True, exist_ok=True)
    output_root = validate_campaign_artifact_path(
        output_root, label="blind campaign workspace"
    )
    staging = output_root.parent / f".{output_root.name}.{uuid.uuid4().hex}.staging"
    try:
        staging.mkdir(mode=0o700)
        public_root = staging / "public"
        private_root = staging / "private"
        decisions_root = staging / "decisions"
        public_root.mkdir()
        private_root.mkdir(mode=0o700)
        (private_root / "identities").mkdir(mode=0o700)
        decisions_root.mkdir(mode=0o700)
        workspace_cases: list[dict[str, object]] = []
        public_cases: list[dict[str, object]] = []
        manifest_cases = {case.case_id: case for case in manifest.cases}
        for case_id in expected_case_ids:
            pair = bundles[case_id]
            if type(pair) is not tuple or len(pair) != 2:
                raise ValueError("each campaign case requires exactly two comparison bundles")
            by_version = {bundle.workflow_version: bundle for bundle in pair}
            if set(by_version) != _VERSIONS:
                raise ValueError("comparison bundles must be exact llm_scene_v3/v4 versions")
            _validate_baseline_bundle(manifest_cases[case_id], by_version["llm_scene_v3"])
            source_descriptors = {
                version: _source_descriptor(by_version[version])
                for version in ("llm_scene_v3", "llm_scene_v4")
            }
            private_seed = secrets.token_hex(32)
            report = build_blind_report(pair[0], pair[1], seed=private_seed)
            package = compose_blind_package(report, public_root / case_id)
            payload_raw = package.payload_path.read_bytes()
            payload_sha256 = _sha256(payload_raw)
            identity_record = _hashed_payload(
                {
                    "campaign_id": manifest.campaign_id,
                    "campaign_manifest_sha256": manifest.canonical_sha256,
                    "case_id": case_id,
                    "blind_payload_sha256": payload_sha256,
                    "private_seed": private_seed,
                    "identity": dict(report.identity),
                    "sources": source_descriptors,
                }
            )
            identity_path = private_root / "identities" / f"{case_id}.json"
            _exclusive_json(identity_path, identity_record, private=True)
            identity_sha256 = _sha256(identity_path.read_bytes())
            workspace_cases.append(
                {
                    "case_id": case_id,
                    "blind_payload_sha256": payload_sha256,
                    "identity_record_sha256": identity_sha256,
                }
            )
            public_cases.append(
                {"case_id": case_id, "blind_payload_sha256": payload_sha256}
            )
        public_index = {
            "campaign_id": manifest.campaign_id,
            "campaign_manifest_sha256": manifest.canonical_sha256,
            "cases": public_cases,
        }
        _exclusive_json(public_root / "campaign-index.json", public_index, private=False)
        workspace_manifest = _hashed_payload(
            {
                "campaign_id": manifest.campaign_id,
                "campaign_manifest_sha256": manifest.canonical_sha256,
                "public_index_sha256": _sha256(
                    (public_root / "campaign-index.json").read_bytes()
                ),
                "cases": workspace_cases,
            }
        )
        _exclusive_json(
            private_root / "workspace-manifest.json",
            workspace_manifest,
            private=True,
        )
        load_blind_workspace(manifest, staging)
        _rename_no_replace(staging, output_root)
    except BaseException:
        if staging.exists() and not staging.is_symlink():
            shutil.rmtree(staging, ignore_errors=True)
        raise
    return BlindCampaignWorkspaceV4(manifest=manifest, root=output_root)


def load_blind_workspace(
    manifest: CampaignManifestV4, root: Path
) -> BlindCampaignWorkspaceV4:
    manifest.validate_integrity()
    workspace = BlindCampaignWorkspaceV4(manifest=manifest, root=Path(root))
    workspace_manifest = workspace._workspace_manifest()
    public_index_raw = _read_below(
        workspace.public_root, "campaign-index.json", label="public campaign index"
    )
    if _sha256(public_index_raw) != workspace_manifest.get("public_index_sha256"):
        raise ValueError("public campaign index sha256 does not match workspace binding")
    public_index = _json_object(public_index_raw, label="public campaign index")
    if (
        public_index.get("campaign_id") != manifest.campaign_id
        or public_index.get("campaign_manifest_sha256") != manifest.canonical_sha256
        or public_index.get("cases")
        != [
            {
                "case_id": item["case_id"],
                "blind_payload_sha256": item["blind_payload_sha256"],
            }
            for item in workspace_manifest["cases"]
        ]
    ):
        raise ValueError("public campaign index does not match workspace binding")
    for case_id in workspace.case_ids:
        workspace._validated_identity(case_id)
    return workspace


def load_blind_decisions(
    workspace: BlindCampaignWorkspaceV4,
) -> tuple[BlindDecisionV4, ...]:
    workspace._workspace_manifest()
    try:
        entries = tuple(workspace.decisions_root.iterdir())
    except OSError as error:
        raise ValueError("blind decisions directory is unreadable") from error
    if any(entry.is_symlink() or not entry.is_file() for entry in entries):
        raise ValueError("blind decision files must be real regular files")
    observed = {entry.name for entry in entries}
    expected = {f"{case_id}.json" for case_id in workspace.case_ids}
    if observed != expected:
        if observed - expected:
            raise ValueError("blind decision files must exactly match campaign case IDs")
        raise ValueError("all campaign decisions must be locked before identities can be unsealed")
    decisions = []
    for case_id in workspace.case_ids:
        raw = _read_below(
            workspace.decisions_root,
            f"{case_id}.json",
            label="blind decision",
        )
        try:
            decision = BlindDecisionV4.model_validate_json(raw)
            decision.validate_integrity()
        except Exception as error:
            raise ValueError("blind decision hash or schema is invalid") from error
        if decision.case_id != case_id:
            raise ValueError("blind decision case_id does not match its locked filename")
        binding = workspace._case_binding(case_id)
        if decision.blind_payload_sha256 != binding["blind_payload_sha256"]:
            raise ValueError("blind decision payload hash does not match workspace")
        # Reuse the write boundary's closed anonymous-reference validation.
        payload = _case_public_payload(
            workspace.public_root, case_id, decision.blind_payload_sha256
        )
        for issue in decision.critical_page_issues:
            match = _ANONYMOUS_PAGE_RE.fullmatch(issue)
            if match is None:
                raise ValueError("critical page issue must use anonymous side and ordinal")
            side, raw_ordinal = match.groups()
            if int(raw_ordinal) > payload["variants"][side]["page_count"]:
                raise ValueError("critical page issue is not in the blind payload")
        decisions.append(decision)
    return tuple(decisions)


def bind_blind_review_evidence(
    workspace: BlindCampaignWorkspaceV4,
    evidence: CampaignEvidenceV4,
    *,
    bundles: Mapping[str, tuple[VariantBundle, VariantBundle]],
) -> CampaignEvidenceV4:
    """Join locked decisions/private mappings to freshly revalidated runner evidence."""

    evidence.validate_integrity(workspace.manifest)
    if set(bundles) != set(workspace.case_ids) or len(bundles) != len(workspace.case_ids):
        raise ValueError("fresh completed bundles must exactly match campaign case IDs")
    decisions = {item.case_id: item for item in load_blind_decisions(workspace)}
    identities = workspace.unseal_identities()
    cases = []
    for case in evidence.cases:
        record = workspace._identity_record(case.case_id)
        pair = bundles[case.case_id]
        if type(pair) is not tuple or len(pair) != 2:
            raise ValueError("fresh completed bundle pair is invalid")
        by_version = {bundle.workflow_version: bundle for bundle in pair}
        if set(by_version) != _VERSIONS:
            raise ValueError("fresh completed bundle versions are invalid")
        try:
            fresh_sources = {
                version: _source_descriptor(by_version[version])
                for version in ("llm_scene_v3", "llm_scene_v4")
            }
        except Exception as error:
            raise ValueError("fresh completed bundle verification failed") from error
        if record.get("sources") != fresh_sources:
            raise ValueError(
                "fresh completed bundle page/contact bytes do not match the locked workspace"
            )
        v4_source = record["sources"]["llm_scene_v4"]
        observed_pages = [
            {"page_id": page.page_id, "sha256": page.sha256} for page in case.v4_pages
        ]
        if v4_source.get("pages") != observed_pages:
            raise ValueError("completed v4 evidence bytes do not match the blind workspace")
        cases.append(
            CampaignCaseEvidenceV4.create(
                {
                    **case.model_dump(mode="python", exclude={"canonical_sha256"}),
                    "decision": decisions[case.case_id].model_dump(mode="json"),
                    "blind_variant_identity": identities[case.case_id].model_dump(
                        mode="json"
                    ),
                }
            ).model_dump(mode="json")
        )
    result = CampaignEvidenceV4.create(
        {
            "campaign_id": evidence.campaign_id,
            "campaign_manifest_sha256": evidence.campaign_manifest_sha256,
            "cases": cases,
        }
    )
    result.validate_integrity(workspace.manifest)
    return result


@dataclass(frozen=True, slots=True)
class CampaignReportResultV4:
    """Only closed metadata and verified numeric results accepted by the renderer."""

    campaign_id: str
    report_date: str
    reviewer_role: str
    case_ids: tuple[str, ...]
    thresholds: CampaignThresholdsV4
    release_gate: ReleaseGateResult
    calibration: CalibrationResult | None
    verification_evidence: VerificationEvidenceV4 | None = None
    approval_status: Literal[
        "PENDING_OWNER_APPROVAL", "OWNER_APPROVED", "OWNER_REJECTED"
    ] = "PENDING_OWNER_APPROVAL"
    evidence_scope: Literal[
        "CAMPAIGN_STATE", "LIVE_CAMPAIGN", "OFFLINE_FIXTURE"
    ] = "CAMPAIGN_STATE"


def _release_failure_categories(result: CampaignReportResultV4) -> tuple[str, ...]:
    metrics = result.release_gate.metrics
    thresholds = result.thresholds
    reasons = []
    if metrics.topic_count < thresholds.min_topics:
        reasons.append("insufficient_topics")
    if metrics.v4_page_count < thresholds.min_pages:
        reasons.append("insufficient_v4_pages")
    if metrics.better_or_equal_ratio < thresholds.min_better_or_equal_ratio:
        reasons.append("better_or_equal_below_threshold")
    if metrics.critical_regression_count:
        reasons.append("critical_regressions_present")
    if metrics.max_attempts_per_candidate > thresholds.max_attempts_per_candidate:
        reasons.append("attempt_budget_exceeded")
    if metrics.max_aesthetic_revisions > thresholds.max_aesthetic_revisions:
        reasons.append("aesthetic_revision_budget_exceeded")
    if metrics.max_request_ms > thresholds.max_request_ms:
        reasons.append("request_deadline_exceeded")
    if metrics.integrity_failures:
        reasons.append("evidence_integrity_failed")
    if not result.release_gate.gate_passed:
        reasons.append("release_gate_failed")
    return tuple(dict.fromkeys(reasons))


def _calibration_failure_categories(calibration: CalibrationResult | None) -> tuple[str, ...]:
    if calibration is None:
        return ("calibration_missing",)
    reasons = []
    if calibration.missed_positive_pages:
        reasons.append("calibration_missed_positive")
    if calibration.false_passed_negative_pages:
        reasons.append("calibration_false_passed_negative")
    if calibration.critical_regressions:
        reasons.append("calibration_critical_regression")
    if calibration.unstable_pages:
        reasons.append("calibration_unstable")
    if not calibration.gate_passed:
        reasons.append("calibration_failed")
    return tuple(dict.fromkeys(reasons))


def write_sanitized_report(result: CampaignReportResultV4, path: Path) -> Path:
    """Write deterministic Markdown without rendering any untrusted reason string."""

    _safe_report_token(result.campaign_id, label="campaign_id")
    try:
        date.fromisoformat(result.report_date)
    except (TypeError, ValueError) as error:
        raise ValueError("report_date must be an ISO calendar date") from error
    if result.reviewer_role not in _REVIEWER_ROLES:
        raise ValueError("reviewer_role is not an approved sanitized role")
    if result.verification_evidence is not None:
        result.verification_evidence.validate()
    if result.approval_status not in _APPROVAL_STATUSES:
        raise ValueError("approval_status is invalid")
    if result.evidence_scope not in _EVIDENCE_SCOPES:
        raise ValueError("evidence_scope is invalid")
    for case_id in result.case_ids:
        _safe_report_token(case_id, label="case_id")
    if len(set(result.case_ids)) != len(result.case_ids):
        raise ValueError("report case_ids must be unique")

    metrics = result.release_gate.metrics
    thresholds = result.thresholds
    release_status = "PASS" if result.release_gate.gate_passed else "FAIL"
    calibration_status = (
        "MISSING"
        if result.calibration is None
        else "PASS" if result.calibration.gate_passed else "FAIL"
    )
    verification_status = (
        "NOT_RECORDED"
        if result.verification_evidence is None
        else result.verification_evidence.status
    )
    rows = (
        ("topics", f">={thresholds.min_topics}", str(metrics.topic_count), metrics.topic_count >= thresholds.min_topics),
        ("v4 pages", f">={thresholds.min_pages}", str(metrics.v4_page_count), metrics.v4_page_count >= thresholds.min_pages),
        ("better-or-equal", f">={thresholds.min_better_or_equal_ratio:.3f}", f"{metrics.better_or_equal_ratio:.3f}", metrics.better_or_equal_ratio >= thresholds.min_better_or_equal_ratio),
        ("critical regressions", "0", str(metrics.critical_regression_count), metrics.critical_regression_count == 0),
        ("attempts per candidate", f"<={thresholds.max_attempts_per_candidate}", str(metrics.max_attempts_per_candidate), metrics.max_attempts_per_candidate <= thresholds.max_attempts_per_candidate),
        ("aesthetic revisions", f"<={thresholds.max_aesthetic_revisions}", str(metrics.max_aesthetic_revisions), metrics.max_aesthetic_revisions <= thresholds.max_aesthetic_revisions),
        ("request latency ms", f"<={thresholds.max_request_ms}", str(metrics.max_request_ms), metrics.max_request_ms <= thresholds.max_request_ms),
    )
    categories = _release_failure_categories(result) + _calibration_failure_categories(
        result.calibration
    )
    overall = (
        "PASS"
        if result.release_gate.gate_passed
        and result.calibration is not None
        and result.calibration.gate_passed
        and verification_status == "PASSED"
        else "FAIL"
    )
    if result.verification_evidence is None:
        verification_lines = [
            "- Verification result: `NOT_RECORDED`",
            "- Tested source tree: `NOT_RECORDED`",
            "- Evidence origin: `NOT_RECORDED`",
        ]
    else:
        commands = {command.command_id: command for command in result.verification_evidence.commands}
        verification_lines = [
            f"- Verification result: `{verification_status}`",
            f"- Tested source tree: `{result.verification_evidence.source_tree_id}`",
            f"- Evidence origin: `{result.verification_evidence.origin}`",
            "",
            "| Command ID | Outcome | Passed | Failed | Skipped |",
            "| --- | --- | ---: | ---: | ---: |",
            *(
                f"| `{command_id}` | {commands[command_id].outcome} | "
                f"{commands[command_id].passed_count} | "
                f"{commands[command_id].failed_count} | "
                f"{commands[command_id].skipped_count} |"
                for command_id in _VERIFICATION_COMMAND_IDS
                if command_id in commands
            ),
        ]
    lines = [
        "# G4 Campaign Evaluation",
        "",
        f"- Campaign ID: `{result.campaign_id}`",
        f"- Report date: `{result.report_date}`",
        f"- Reviewer role: `{result.reviewer_role}`",
        f"- Evidence scope: `{result.evidence_scope}`",
        f"- Case IDs: {', '.join(f'`{case_id}`' for case_id in result.case_ids)}",
        "",
        "## Checked thresholds and observations",
        "",
        "| Metric | Required | Observed | Status |",
        "| --- | ---: | ---: | --- |",
        *(
            f"| {name} | {required} | {observed} | {'PASS' if passed else 'FAIL'} |"
            for name, required, observed, passed in rows
        ),
        "",
        "## Gate status",
        "",
        f"| Release Gate | {release_status} |",
        f"| Calibration | {calibration_status} |",
        f"| Combined G4 result | {overall} |",
        "",
        "Safe failure categories: "
        + (", ".join(f"`{category}`" for category in categories) if categories else "none"),
        "",
        "## Command and test evidence",
        "",
        *verification_lines,
        "- Trust boundary: this is an operator-supplied closed record; the report does not independently prove command execution.",
        "",
        "## Approval",
        "",
        f"- Approval status: `{result.approval_status}`",
        "- Offline fixtures and automated checks do not constitute a live G4 run or owner approval.",
        "",
    ]
    destination = validate_campaign_artifact_path(
        path, label="sanitized report destination"
    )
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"sanitized report already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination = validate_campaign_artifact_path(
        destination, label="sanitized report destination"
    )
    descriptor = os.open(
        destination,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o644,
    )
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines))
        handle.flush()
        os.fsync(handle.fileno())
    return destination


__all__ = [
    "BlindCampaignWorkspaceV4",
    "CampaignReportResultV4",
    "VerificationCommandEvidenceV4",
    "VerificationEvidenceV4",
    "bind_blind_review_evidence",
    "load_blind_decisions",
    "load_blind_workspace",
    "write_blind_workspace",
    "write_sanitized_report",
]
