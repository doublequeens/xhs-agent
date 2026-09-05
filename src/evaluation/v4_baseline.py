"""One-time, graph-free freezing of attested v3 bundles for G4.

The campaign runner consumes only the resulting immutable case directories.
This module deliberately has no checkpoint or graph dependency.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import shutil
import stat
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from src.editorial_carousel.publish_profile import resolve_publish_package_profile
from src.evaluation.v4_campaign import (
    CampaignCaseV4,
    CampaignManifestV4,
    campaign_page_key,
)
from src.publishing.artifacts import CANONICAL_CONTRACT_FILES, PublishAttestation
from src.schemas.assets import AssetManifest
from src.schemas.content_atoms import ContentAtomSet, canonical_sha256
from src.schemas.content_lock import ContentLock
from src.schemas.design_qa import DesignPlanQAResult
from src.schemas.render_manifest import RenderManifest
from src.schemas.render_qa import RenderQAResult
from src.schemas.scene_graph import CarouselDesignPlan
from src.schemas.visual_critique import VisualCritique
from src.schemas.visual_director import VisualDirectionPlan


_CONTRACTS: tuple[tuple[str, str, type | None], ...] = (
    ("content_atom_set.json", "content_atom_set_sha256", ContentAtomSet),
    ("visual_direction_plan.json", "visual_direction_plan_sha256", VisualDirectionPlan),
    ("asset_manifest.json", "asset_manifest_sha256", AssetManifest),
    ("carousel_design_plan.json", "carousel_design_plan_sha256", CarouselDesignPlan),
    ("design_plan_qa.json", "design_plan_qa_sha256", DesignPlanQAResult),
    ("render_manifest.json", "render_manifest_sha256", RenderManifest),
    ("render_qa.json", "render_qa_sha256", RenderQAResult),
    ("visual_critique.json", "visual_critique_sha256", VisualCritique),
    ("content_lock.json", "content_lock_sha256", ContentLock),
    ("final_policy_attestation.json", "final_policy_attestation_sha256", None),
)


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _json(raw: bytes, label: str) -> dict[str, Any]:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{label} must be UTF-8 JSON") from error
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return value


def _validate_case_id_component(case_id: str) -> str:
    """Validate the case identity before it can become a directory name."""

    if type(case_id) is not str or not case_id:
        raise ValueError("case_id must be one non-empty filename component")
    if (
        case_id in {".", ".."}
        or Path(case_id).is_absolute()
        or "/" in case_id
        or "\\" in case_id
    ):
        raise ValueError("case_id must be one safe filename component")
    campaign_page_key(case_id, "page")
    return case_id


def _regular_file(root: Path, relative: str, *, label: str) -> tuple[Path, bytes]:
    """Read beneath a bundle through retained descriptor-relative no-follow opens."""

    candidate = Path(relative)
    if (
        candidate.is_absolute()
        or not candidate.parts
        or any(part in {"", ".", ".."} or "\\" in part for part in candidate.parts)
    ):
        raise ValueError(f"{label} escapes the publish bundle")
    root = Path(os.path.abspath(os.fspath(root)))
    directory_flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    owned_fds: list[int] = []
    file_fd: int | None = None
    primary: BaseException | None = None
    try:
        root_fd = os.open(os.path.sep, directory_flags)
        owned_fds.append(root_fd)
        current_fd = root_fd
        for component in root.parts[1:]:
            child_fd = os.open(component, directory_flags, dir_fd=current_fd)
            if not stat.S_ISDIR(os.fstat(child_fd).st_mode):
                os.close(child_fd)
                raise ValueError("publish bundle must be a real directory")
            owned_fds.append(child_fd)
            current_fd = child_fd
        for component in candidate.parts[:-1]:
            child_fd = os.open(component, directory_flags, dir_fd=current_fd)
            if not stat.S_ISDIR(os.fstat(child_fd).st_mode):
                os.close(child_fd)
                raise ValueError(f"{label} has a non-directory parent")
            owned_fds.append(child_fd)
            current_fd = child_fd

        leaf = candidate.parts[-1]
        file_fd = os.open(leaf, file_flags, dir_fd=current_fd)
        before = os.fstat(file_fd)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(f"{label} must be a regular file")
        chunks: list[bytes] = []
        while True:
            chunk = os.read(file_fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        after = os.fstat(file_fd)
        entry = os.stat(leaf, dir_fd=current_fd, follow_symlinks=False)
        if (
            (before.st_dev, before.st_ino, before.st_size)
            != (after.st_dev, after.st_ino, after.st_size)
            or (entry.st_dev, entry.st_ino) != (after.st_dev, after.st_ino)
            or not stat.S_ISREG(entry.st_mode)
        ):
            raise ValueError(f"{label} changed during descriptor read")
        raw = b"".join(chunks)
        if len(raw) != after.st_size:
            raise ValueError(f"{label} changed size during descriptor read")
        return root / candidate, raw
    except BaseException as error:
        primary = error
        if isinstance(error, OSError):
            if error.errno == errno.ELOOP:
                raise ValueError(f"{label} cannot traverse a symlink") from error
            raise ValueError(f"{label} is missing, unreadable, or unstable") from error
        raise
    finally:
        close_errors: list[OSError] = []
        if file_fd is not None:
            try:
                os.close(file_fd)
            except OSError as error:
                close_errors.append(error)
        for descriptor in reversed(owned_fds):
            try:
                os.close(descriptor)
            except OSError as error:
                close_errors.append(error)
        if close_errors:
            if primary is not None:
                primary.add_note(f"descriptor cleanup failed: {close_errors[0]}")
            else:
                raise ValueError(f"{label} descriptor cleanup failed") from close_errors[0]


def _validate_content_lock(lock_raw: dict[str, Any], source: Mapping[str, Any]) -> ContentLock:
    try:
        lock = ContentLock.model_validate(lock_raw)
    except Exception as error:
        raise ValueError("content lock is not a valid v3 contract") from error
    without_hash = dict(lock_raw)
    without_hash.pop("canonical_sha256", None)
    if canonical_sha256(without_hash) != lock.canonical_sha256:
        raise ValueError("content lock canonical sha256 mismatch")
    contract = source.get("content_contract")
    promise = (
        contract.get("first_screen_promise")
        if isinstance(contract, Mapping)
        else source.get("first_screen_promise")
    )
    expected = {
        "focus_keyword": source.get("focus_keyword"), "topic": source.get("topic"),
        "topic_id": source.get("topic_id"), "angle": source.get("angle"),
        "angle_id": source.get("angle_id"), "target_group": source.get("target_group"),
        "core_pain": source.get("core_pain"), "title": source.get("title"),
        "cover_copy": source.get("cover_copy"), "first_screen_promise": promise or "",
        "content": source.get("content"), "hashtags": list(source.get("hashtags") or []),
    }
    actual = lock.model_dump(mode="json", exclude={"content_atom_set_sha256", "canonical_sha256"})
    if actual != expected:
        raise ValueError("source package does not match the attested ContentLock locked text")
    return lock


def _validate_v3_bundle(bundle: Path, source: Mapping[str, Any]) -> tuple[RenderManifest, list[tuple[str, bytes]], bytes]:
    """Recompute all v3 attestation bindings before copying a single byte."""

    bundle = Path(bundle)
    _, attestation_raw = _regular_file(bundle, "publish-attestation.json", label="publish attestation")
    try:
        attestation = PublishAttestation.model_validate(_json(attestation_raw, "publish attestation"))
    except Exception as error:
        raise ValueError("publish attestation is not a valid v3 attestation") from error
    if attestation.workflow_version != "llm_scene_v3":
        raise ValueError("publish attestation must declare llm_scene_v3")

    parsed: dict[str, Any] = {}
    for filename, attestation_field, model in _CONTRACTS:
        _, raw = _regular_file(bundle, filename, label=filename)
        payload = _json(raw, filename)
        try:
            parsed[filename] = payload if model is None else model.model_validate(payload)
        except Exception as error:
            raise ValueError(f"{filename} is not a valid v3 contract") from error
        actual = (
            canonical_sha256({key: value for key, value in payload.items() if key != "canonical_sha256"})
            if filename == "content_lock.json"
            else canonical_sha256(payload)
        )
        if actual != getattr(attestation, attestation_field):
            raise ValueError(f"{filename} does not match publish attestation")
    if set(name for name, _, _ in _CONTRACTS) != set(CANONICAL_CONTRACT_FILES):
        raise RuntimeError("v3 baseline contract inventory drifted")
    _validate_content_lock(_json(_regular_file(bundle, "content_lock.json", label="content lock")[1], "content lock"), source)

    final = parsed["final_policy_attestation.json"]
    if final != {"workflow_version": "llm_scene_v3", "passed": True, "final_policy_issues": [], "review_status": "approved"}:
        raise ValueError("final policy attestation is not an approved completed v3 export")
    render = parsed["render_manifest.json"]
    if not isinstance(render, RenderManifest):  # defensive for type checkers
        raise ValueError("render manifest is invalid")
    expected_paths = [f"pages/{page.sequence:02d}-{page.page_id}.png" for page in render.pages]
    expected_paths.append("contact-sheet.png")
    if set(attestation.page_sha256) != set(expected_paths):
        raise ValueError("publish attestation does not bind exactly the rendered pages and contact sheet")
    pages: list[tuple[str, bytes]] = []
    for relative in expected_paths[:-1]:
        _, raw = _regular_file(bundle, relative, label="attested page")
        if _sha256(raw) != attestation.page_sha256[relative]:
            raise ValueError(f"attested page bytes drifted: {relative}")
        pages.append((relative, raw))
    _, contact = _regular_file(bundle, "contact-sheet.png", label="contact sheet")
    if _sha256(contact) != attestation.page_sha256["contact-sheet.png"]:
        raise ValueError("contact sheet bytes drifted")
    return render, pages, contact


def _topic_fingerprint(source: Mapping[str, Any]) -> str:
    """Stable source-topic identity; changing a case label cannot evade duplicates."""

    identity = {
        key: source.get(key)
        for key in ("domain", "profile_version", "focus_keyword", "topic_id", "topic", "angle_id", "angle")
    }
    return _sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def _rename_no_replace(staging: Path, destination: Path) -> None:
    """Promote with the platform no-replace primitive; fail closed if absent."""

    if destination.exists():
        raise ValueError(f"baseline destination already exists: {destination}")
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        if hasattr(libc, "renamex_np"):
            result = libc.renamex_np(os.fsencode(staging), os.fsencode(destination), 0x00000004)  # RENAME_EXCL
        elif hasattr(libc, "renameat2"):
            result = libc.renameat2(-100, os.fsencode(staging), -100, os.fsencode(destination), 1)  # RENAME_NOREPLACE
        else:
            raise ValueError("platform lacks an atomic no-overwrite rename")
    except ValueError:
        raise
    if result != 0:
        error = ctypes.get_errno()
        if error in {errno.EEXIST, errno.ENOTEMPTY}:
            raise ValueError(f"baseline destination already exists: {destination}")
        raise OSError(error, os.strerror(error), destination)


def freeze_baseline_case(*, case_id: str, source_package: Mapping[str, Any], publish_bundle: Path, destination: Path) -> CampaignCaseV4:
    """Freeze one verified v3 package into an independent G4 baseline directory."""

    if not isinstance(source_package, Mapping):
        raise TypeError("source_package must be a mapping")
    _validate_case_id_component(case_id)
    source = dict(source_package)
    try:
        profile = resolve_publish_package_profile(source)
    except (TypeError, ValueError) as error:
        raise ValueError("source package failed profile validation") from error
    source_subdomain = source.get("subdomain") or profile.default_subdomain
    if source.get("domain") != "beauty" or source_subdomain != "skincare":
        raise ValueError("G4 baselines require the beauty/skincare profile")
    render, pages, contact = _validate_v3_bundle(Path(publish_bundle), source)
    destination = Path(destination)
    if destination.exists():
        raise ValueError(f"baseline destination already exists: {destination}")
    source_bytes = json.dumps(source, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    baseline_pages: list[dict[str, str]] = []
    for page, (relative, data) in zip(render.pages, pages, strict=True):
        baseline_pages.append(
            {
                "page_id": page.page_id,
                "path": f"pages/{Path(relative).name}",
                "sha256": _sha256(data),
            }
        )
    manifest = {
        "case_id": case_id,
        "workflow_version": "llm_scene_v3",
        "domain": "beauty",
        "subdomain": "skincare",
        "profile_version": source["profile_version"],
        "source_contract_sha256": _sha256(source_bytes),
        "contact_sheet": {"path": "contact-sheet.png", "sha256": _sha256(contact)},
        "pages": baseline_pages,
    }
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    case = CampaignCaseV4.create({
        "case_id": case_id, "domain": "beauty", "subdomain": "skincare",
        "topic_fingerprint": _topic_fingerprint(source),
        "source_contract_path": str(destination / "source-contract.json"),
        "source_contract_sha256": _sha256(source_bytes),
        "baseline_bundle_path": str(destination),
        "baseline_manifest_sha256": _sha256(manifest_bytes),
        "baseline_pages": [
            {"page_id": page["page_id"], "path": str(destination / page["path"]), "sha256": page["sha256"]}
            for page in baseline_pages
        ],
    })
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = destination.parent / f".{destination.name}.{uuid.uuid4().hex}.staging"
    try:
        staging.mkdir()
        source_path = staging / "source-contract.json"
        source_path.write_bytes(source_bytes)
        pages_root = staging / "pages"
        pages_root.mkdir()
        for baseline_page, (_, data) in zip(baseline_pages, pages, strict=True):
            target = staging / baseline_page["path"]
            target.write_bytes(data)
        contact_path = staging / "contact-sheet.png"
        contact_path.write_bytes(contact)
        (staging / "baseline-manifest.json").write_bytes(manifest_bytes)
        _rename_no_replace(staging, destination)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise
    return case


def write_campaign_manifest(campaign_id: str, cases: Sequence[CampaignCaseV4], destination: Path) -> Path:
    """Write a draft campaign manifest only after all immutable cases exist."""

    from src.evaluation.v4_campaign import _TRUSTED_QUALITY_MANIFEST_SHA256

    manifest = CampaignManifestV4.create({
        "campaign_id": campaign_id, "thresholds_sha256": _TRUSTED_QUALITY_MANIFEST_SHA256,
        "cases": [case.model_dump(mode="json") for case in cases],
    })
    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"campaign manifest already exists: {destination}")
    manifest_bytes = json.dumps(manifest.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = destination.parent / f".{destination.name}.{uuid.uuid4().hex}.staging"
    try:
        descriptor = os.open(
            staging,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(manifest_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        _rename_no_replace(staging, destination)
    except BaseException:
        if staging.exists() or staging.is_symlink():
            staging.unlink()
        raise
    return destination


__all__ = ["freeze_baseline_case", "write_campaign_manifest"]
