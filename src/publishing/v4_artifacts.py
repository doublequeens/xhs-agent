"""The v4 publish exporter: the exact reviewed bytes, ten contracts, attested.

Everything the package contains is re-verified at export time through the
public review seams: the Final Guard recompute (append-only decision record,
anchored workspace, fresh Q0-Q3, every page/contact/asset byte), then the same
ten canonical contract filenames as v3 plus ``publish-attestation.json``.
Unlike v3, a pre-review ``AssetManifest.human_decision=pending`` is accepted
exactly when the terminal review decision carries a byte-bound approved
decision for every rendered asset.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
import unicodedata
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

from src.nodes.v4.final_guard import verify_v4_final_policy
from src.publishing.artifacts import _decode_png
from src.review.v4_workspace import validate_review_workspace_inputs
from src.schemas.v4.publishing import (
    V4_CANONICAL_CONTRACT_FILES,
    FinalPolicyAttestationV4,
    PublishAttestationV4,
)
from src.visual_runtime.artifact_identity import (
    _rename_noreplace, _remove_tree_at, _fsync_staged_tree_fd,
    fingerprint_directory_at, read_verified_artifact_snapshot,
)

V4_PUBLISH_ROOT = Path(__file__).resolve().parents[2] / "outputs" / "publish"

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class PublishArtifactsV4:
    """The exported, attested v4 package."""

    package_directory: Path
    publish_attestation: PublishAttestationV4
    final_policy_attestation: FinalPolicyAttestationV4
    contract_paths: Mapping[str, Path]
    page_paths: tuple[Path, ...]
    contact_sheet_path: Path
    publish_attestation_path: Path


def _contract_payload(result) -> dict[str, Any]:
    """The ten canonical contract payloads, keyed by filename."""

    inputs = result.inputs
    attestation_payload = dict(result.attestation.model_dump(mode="json"))
    return {
        "content_atom_set.json": inputs.content_atom_set.model_dump(mode="json"),
        "visual_direction_plan.json": inputs.visual_direction_plan.model_dump(
            mode="json"
        ),
        "asset_manifest.json": inputs.asset_manifest.model_dump(mode="json"),
        "carousel_design_plan.json": inputs.carousel_design_plan.model_dump(
            mode="json"
        ),
        "design_plan_qa.json": inputs.design_plan_qa.model_dump(mode="json"),
        "render_manifest.json": inputs.render_manifest.model_dump(mode="json"),
        "render_qa.json": inputs.render_qa.model_dump(mode="json"),
        "visual_critique.json": inputs.visual_critique.model_dump(mode="json"),
        "content_lock.json": inputs.content_lock.model_dump(mode="json"),
        "final_policy_attestation.json": attestation_payload,
    }


def _verified_png(
    revision_root: Path, relative: str, digest: str, *, label: str, size=None
) -> bytes:
    snapshot = read_verified_artifact_snapshot(
        revision_root / relative, digest, containment_root=revision_root
    )
    raw = snapshot.raw
    if raw[: len(PNG_SIGNATURE)] != PNG_SIGNATURE:
        raise ValueError(f"{label} must be a PNG file")
    _decode_png(raw, label=label, required_size=size)
    return raw


def _validate_title_component(title: Any) -> str:
    if not isinstance(title, str) or not title:
        raise ValueError("publish title must be a non-empty filename component")
    if title.startswith(".") or "/" in title or "\\" in title:
        raise ValueError("publish title must be one safe filename component")
    if any(unicodedata.category(character).startswith("C") for character in title):
        raise ValueError("publish title must not contain control characters")
    return title


def _package_directory(state: Mapping[str, Any], result) -> Path:
    package = state.get("publish_package")
    title_source = package.get("title") if isinstance(package, Mapping) else None
    title = _validate_title_component(
        title_source or result.decision.decision_id
    )
    date = datetime.fromisoformat(result.decision.decided_at.replace("Z", "+00:00")).strftime("%Y%m%d")
    identity = result.inputs.artifact_paths.identity
    # v4 packages are namespaced by run identity so a v3 and a v4 package of
    # the same day/domain/title can never collide or overwrite each other.
    return f"{date}-{identity.run_id}-{title}"


def _json_bytes(payload: Any) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _write_json(path: Path, payload: Any) -> None:
    path.write_bytes(_json_bytes(payload))


@contextmanager
def _closing_fd(fd: int):
    primary = None
    try:
        yield fd
    except BaseException as error:
        primary = error
        raise
    finally:
        try:
            os.close(fd)
        except OSError as error:
            if primary is None:
                raise
            primary.add_note(f"descriptor close failed: {error}")


def _stable_file_stat(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@contextmanager
def _root_lease(root: Path):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    paths = [Path("/")]
    fds = [os.open("/", flags)]
    identities = [(os.fstat(fds[0]).st_dev, os.fstat(fds[0]).st_ino)]
    primary = None
    try:
        components = root.absolute().parts[1:]
        for component in components:
            try:
                os.mkdir(component, dir_fd=fds[-1])
            except FileExistsError:
                pass
            fd = os.open(component, flags, dir_fd=fds[-1])
            fds.append(fd)
            paths.append(paths[-1] / component)
            info = os.fstat(fd)
            identities.append((info.st_dev, info.st_ino))
        def assert_intact():
            for path, fd, identity in zip(paths, fds, identities):
                info = path.lstat()
                pinned = os.fstat(fd)
                if stat.S_ISLNK(info.st_mode) or (info.st_dev, info.st_ino) != identity or (pinned.st_dev, pinned.st_ino) != identity:
                    raise ValueError("publish root changed during export")
        assert_intact()
        yield fds[-1], assert_intact
    except BaseException as error:
        primary = error
        raise
    finally:
        close_errors = []
        for fd in reversed(fds):
            try:
                os.close(fd)
            except OSError as error:
                close_errors.append(error)
        if close_errors:
            if primary is not None:
                primary.add_note(f"publish root close failed: {close_errors[0]}")
            else:
                raise close_errors[0]


def _verify_existing(root_fd: int, name: str, expected: Mapping[str, bytes], assert_intact) -> None:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    assert_intact()
    package_fd = os.open(name, flags, dir_fd=root_fd)
    with _closing_fd(package_fd):
        package_stat = os.fstat(package_fd)
        pages_fd = os.open("pages", flags, dir_fd=package_fd)
        with _closing_fd(pages_fd):
            pages_stat = os.fstat(pages_fd)
            expected_top = {key for key in expected if "/" not in key} | {"pages"}
            expected_pages = {key.split("/", 1)[1] for key in expected if key.startswith("pages/")}
            if set(os.listdir(package_fd)) != expected_top or set(os.listdir(pages_fd)) != expected_pages:
                raise ValueError("publish package tree differs from approved export")
            for key, raw in expected.items():
                parent, leaf = (pages_fd, key.split("/", 1)[1]) if key.startswith("pages/") else (package_fd, key)
                fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent)
                with _closing_fd(fd):
                    before = os.fstat(fd)
                    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                        raise ValueError("unsafe publish package file")
                    with os.fdopen(fd, "rb", closefd=False) as stream:
                        found = stream.read()
                    after = os.fstat(fd)
                    entry = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
                    if _stable_file_stat(before) != _stable_file_stat(after) or (entry.st_dev, entry.st_ino) != (before.st_dev, before.st_ino) or found != raw:
                        raise ValueError("publish package bytes differ from approved export")
            current_pages = os.stat("pages", dir_fd=package_fd, follow_symlinks=False)
            current_package = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
            if (current_pages.st_dev, current_pages.st_ino) != (pages_stat.st_dev, pages_stat.st_ino) or (current_package.st_dev, current_package.st_ino) != (package_stat.st_dev, package_stat.st_ino):
                raise ValueError("publish package directories changed during verification")
            assert_intact()


def _candidates(root_fd: int, canonical_name: str) -> list[str]:
    suffix = canonical_name[8:]
    return [name for name in os.listdir(root_fd) if len(name) > 8 and name[:8].isdigit() and name[8:] == suffix]


def export_v4_publish_package(
    state: Mapping[str, Any],
    *,
    publish_root: Path | None = None,
) -> PublishArtifactsV4:
    """Re-verify one approved terminal v4 state and export the package."""

    result = verify_v4_final_policy(state)
    inputs = result.inputs
    paths = inputs.artifact_paths
    # The public source seam recomputes the exact contract hashes to bind.
    _, hashes = validate_review_workspace_inputs(inputs)

    page_bytes: dict[str, bytes] = {}
    for page in inputs.render_manifest.pages:
        name = f"pages/{page.sequence:02d}-{page.page_id}.png"
        page_bytes[name] = _verified_png(
            paths.revision_root,
            page.path,
            page.sha256,
            label=f"rendered page {page.page_id}",
            size=(page.width, page.height),
        )
    contact = _verified_png(
        paths.revision_root,
        inputs.render_manifest.contact_sheet_path,
        inputs.render_manifest.contact_sheet_sha256,
        label="contact sheet",
    )

    page_sha256: dict[str, str] = {
        name: hashlib.sha256(raw).hexdigest() for name, raw in page_bytes.items()
    }
    page_sha256["contact-sheet.png"] = hashlib.sha256(contact).hexdigest()

    publish_attestation = PublishAttestationV4(
        workflow_version="llm_scene_v4",
        content_atom_set_sha256=hashes["content_atom_set_sha256"],
        visual_direction_plan_sha256=hashes["visual_direction_plan_sha256"],
        asset_manifest_sha256=hashes["asset_manifest_sha256"],
        carousel_design_plan_sha256=hashes["carousel_design_plan_sha256"],
        design_plan_qa_sha256=hashes["design_plan_qa_sha256"],
        render_manifest_sha256=hashes["render_manifest_sha256"],
        render_qa_sha256=hashes["render_qa_sha256"],
        visual_critique_sha256=hashes["visual_critique_sha256"],
        content_lock_sha256=hashes["content_lock_sha256"],
        final_policy_attestation_sha256=result.attestation.canonical_sha256,
        page_sha256=page_sha256,
    )

    root = Path(publish_root) if publish_root is not None else V4_PUBLISH_ROOT
    canonical = root / _package_directory(state, result)
    contract_payloads = _contract_payload(result)
    expected = {name: _json_bytes(contract_payloads[name]) for name in V4_CANONICAL_CONTRACT_FILES}
    expected.update(page_bytes)
    expected["contact-sheet.png"] = contact
    expected["publish-attestation.json"] = _json_bytes(publish_attestation.model_dump(mode="json"))
    with _root_lease(root) as (root_fd, assert_intact):
        candidates = _candidates(root_fd, canonical.name)
        if len(candidates) > 1:
            raise ValueError("ambiguous existing publish packages")
        if candidates:
            canonical = root / candidates[0]
            _verify_existing(root_fd, canonical.name, expected, assert_intact)
        else:
            staging = f".{uuid.uuid4().hex}-staging"
            os.mkdir(staging, 0o700, dir_fd=root_fd)
            created = os.stat(staging, dir_fd=root_fd, follow_symlinks=False)
            primary = None
            try:
                stage_fd = os.open(staging, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
                with _closing_fd(stage_fd):
                    source_info = os.fstat(stage_fd)
                    os.mkdir("pages", dir_fd=stage_fd)
                    pages_fd = os.open("pages", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=stage_fd)
                    with _closing_fd(pages_fd):
                        for name, raw in expected.items():
                            parent, leaf = (pages_fd, name.split("/", 1)[1]) if name.startswith("pages/") else (stage_fd, name)
                            fd = os.open(leaf, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                            with _closing_fd(fd):
                                remaining = memoryview(raw)
                                while remaining:
                                    count = os.write(fd, remaining)
                                    if count <= 0:
                                        raise OSError("publish file write made no progress")
                                    remaining = remaining[count:]
                    fingerprint = fingerprint_directory_at(stage_fd)
                    _fsync_staged_tree_fd(stage_fd)
                    assert_intact()
                    entry = os.stat(staging, dir_fd=root_fd, follow_symlinks=False)
                    if (entry.st_dev, entry.st_ino) != (source_info.st_dev, source_info.st_ino) or fingerprint_directory_at(stage_fd) != fingerprint:
                        raise ValueError("publish staging tree changed")
                    try:
                        _rename_noreplace(staging, canonical.name, root_fd, root_fd)
                    except OSError as error:
                        if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                            raise
                        _verify_existing(root_fd, canonical.name, expected, assert_intact)
                    else:
                        entry = os.stat(canonical.name, dir_fd=root_fd, follow_symlinks=False)
                        if (entry.st_dev, entry.st_ino) != (source_info.st_dev, source_info.st_ino):
                            raise ValueError("published package identity changed")
                        os.fsync(root_fd)
                    _verify_existing(root_fd, canonical.name, expected, assert_intact)
            except BaseException as error:
                primary = error
                raise
            finally:
                try:
                    current = os.stat(staging, dir_fd=root_fd, follow_symlinks=False)
                    if (current.st_dev, current.st_ino) != (created.st_dev, created.st_ino):
                        raise ValueError("staging entry changed; cleanup refused")
                    _remove_tree_at(root_fd, staging)
                except FileNotFoundError:
                    pass
                except BaseException as cleanup_error:
                    if primary is None:
                        raise
                    primary.add_note(f"publish staging cleanup failed: {cleanup_error}")

    return PublishArtifactsV4(
        package_directory=canonical,
        publish_attestation=publish_attestation,
        final_policy_attestation=result.attestation,
        contract_paths={
            name: canonical / name for name in V4_CANONICAL_CONTRACT_FILES
        },
        page_paths=tuple(
            canonical / name for name in sorted(page_bytes)
        ),
        contact_sheet_path=canonical / "contact-sheet.png",
        publish_attestation_path=canonical / "publish-attestation.json",
    )


__all__ = [
    "PublishArtifactsV4",
    "V4_PUBLISH_ROOT",
    "export_v4_publish_package",
]
