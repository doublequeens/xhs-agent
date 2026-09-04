"""Blind A/B shadow comparison with a private identity mapping.

The public blind-review payload carries only anonymized variants ("A"/"B"
assigned deterministically from a seed), page ordinals, page counts, and image
digests. Workflow versions and topics stay in a separate identity object that
never serializes into the public payload, so a blind reviewer can never learn
which variant is which. Image paths are private for the same reason: a path
can name the workflow through its location.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping


@dataclass(frozen=True)
class VariantPage:
    page_id: str
    image_path: Path
    hard_qa_passed: bool
    evidence: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class VariantBundle:
    workflow_version: str
    topic: str
    pages: tuple[VariantPage, ...]
    contact_sheet_path: Path
    attempts: int
    latency_ms: int
    revision_rounds: int


@dataclass(frozen=True)
class BlindComparisonReport:
    """Public anonymized payload plus the deliberately separate identity."""

    variants: Mapping[str, dict[str, Any]]
    identity: Mapping[str, str]  # private: label -> workflow_version
    seed: str
    image_paths: Mapping[str, tuple[Path, ...]] = field(default_factory=dict)
    contact_sheet_paths: Mapping[str, Path] = field(default_factory=dict)

    def public_payload_json(self) -> str:
        payload = {"variants": {label: dict(value) for label, value in self.variants.items()}}
        return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class BlindPackagePaths:
    """Paths in an anonymous, reviewer-safe complete-carousel package."""

    root: Path
    payload_path: Path
    contact_sheet_paths: Mapping[str, Path]
    variant_page_paths: Mapping[str, tuple[Path, ...]]
    json_paths: tuple[Path, ...]


def _assign_labels(seed: str, versions: tuple[str, str]) -> dict[str, str]:
    digest = hashlib.sha256(
        f"{seed}:{'/'.join(sorted(versions))}".encode("utf-8")
    ).hexdigest()
    first, second = versions
    if int(digest[:8], 16) % 2 == 0:
        return {"A": first, "B": second}
    return {"A": second, "B": first}


def _public_variant(bundle: VariantBundle) -> dict[str, Any]:
    return {
        "page_count": len(bundle.pages),
        "pages": [{"ordinal": index + 1} for index, _page in enumerate(bundle.pages)],
    }


def build_blind_report(
    v3_bundle: VariantBundle,
    v4_bundle: VariantBundle,
    *,
    seed: str,
) -> BlindComparisonReport:
    if not seed:
        raise ValueError("blind comparison requires a non-empty seed")
    if v3_bundle.workflow_version == v4_bundle.workflow_version:
        raise ValueError("blind comparison requires two distinct workflow versions")
    identity = _assign_labels(seed, (v3_bundle.workflow_version, v4_bundle.workflow_version))
    by_version = {
        v3_bundle.workflow_version: v3_bundle,
        v4_bundle.workflow_version: v4_bundle,
    }
    variants = {
        label: _public_variant(by_version[version]) for label, version in identity.items()
    }
    image_paths = {
        label: tuple(page.image_path for page in by_version[version].pages)
        for label, version in identity.items()
    }
    contact_sheet_paths = {
        label: by_version[version].contact_sheet_path
        for label, version in identity.items()
    }
    return BlindComparisonReport(
        variants=variants,
        identity=identity,
        seed=seed,
        image_paths=image_paths,
        contact_sheet_paths=contact_sheet_paths,
    )


def _verified_png_bytes(path: Path) -> tuple[bytes, str]:
    """Read a regular PNG once and return its bytes plus their digest."""

    try:
        metadata = os.lstat(path)
    except FileNotFoundError as exc:
        raise ValueError(f"source image does not exist: {path}") from exc
    if stat.S_ISLNK(metadata.st_mode):
        raise ValueError(f"source image must not be a symlink: {path}")
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"source image must be a regular file: {path}")

    image_bytes = path.read_bytes()
    after = os.lstat(path)
    if (metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    ):
        raise ValueError(f"source image changed while being verified: {path}")

    from PIL import Image

    with Image.open(io.BytesIO(image_bytes)) as image:
        if image.format != "PNG":
            raise ValueError(f"source image must be a PNG: {path}")
        image.verify()
    return image_bytes, hashlib.sha256(image_bytes).hexdigest()


def _write_verified_file(root: Path, destination: Path, image_bytes: bytes, digest: str) -> Path:
    """Write one verified byte sequence below a freshly created package root."""

    try:
        destination.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"public package path escapes its root: {destination}") from exc
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"public package collision: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("xb") as output:
        output.write(image_bytes)
    copied = destination.read_bytes()
    if hashlib.sha256(copied).hexdigest() != digest:
        raise ValueError(f"copied image digest changed: {destination}")
    return destination


def compose_blind_package(report: BlindComparisonReport, out_dir: Path) -> BlindPackagePaths:
    """Copy two complete carousels into a label-only public review package.

    The caller keeps ``report.identity`` and all source paths private.  This
    function creates a new root instead of merging into an existing tree, so
    anonymous destination names cannot overwrite an earlier review package.
    """

    out_dir = Path(out_dir)
    if out_dir.exists() or out_dir.is_symlink():
        raise FileExistsError(f"public package root already exists: {out_dir}")

    verified_pages = {
        label: tuple(_verified_png_bytes(path) for path in report.image_paths.get(label, ()))
        for label in ("A", "B")
    }
    verified_contacts = {
        label: _verified_png_bytes(report.contact_sheet_paths[label]) for label in ("A", "B")
    }

    out_dir.mkdir(parents=True, exist_ok=False)
    root = out_dir.resolve()
    variant_page_paths: dict[str, tuple[Path, ...]] = {}
    contact_sheet_paths: dict[str, Path] = {}
    public_variants: dict[str, dict[str, Any]] = {}
    for label in ("A", "B"):
        copied_pages = tuple(
            _write_verified_file(
                root,
                root / label / "pages" / f"{ordinal:02d}.png",
                image_bytes,
                digest,
            )
            for ordinal, (image_bytes, digest) in enumerate(verified_pages[label], start=1)
        )
        contact_bytes, contact_digest = verified_contacts[label]
        contact_sheet_paths[label] = _write_verified_file(
            root,
            root / label / "contact-sheet.png",
            contact_bytes,
            contact_digest,
        )
        variant_page_paths[label] = copied_pages
        public_variants[label] = {
            "page_count": len(copied_pages),
            "pages": [
                {"ordinal": ordinal, "sha256": digest}
                for ordinal, (_image_bytes, digest) in enumerate(verified_pages[label], start=1)
            ],
            "contact_sheet": {"sha256": contact_digest},
        }

    payload_path = root / "blind-payload.json"
    with payload_path.open("x", encoding="utf-8") as payload_file:
        payload_file.write(
            json.dumps({"variants": public_variants}, sort_keys=True, separators=(",", ":"))
        )
    return BlindPackagePaths(
        root=root,
        payload_path=payload_path,
        contact_sheet_paths=contact_sheet_paths,
        variant_page_paths=variant_page_paths,
        json_paths=(payload_path,),
    )


def compose_contact_sheets(report: BlindComparisonReport, out_dir: Path) -> tuple[Path, ...]:
    """Compatibility wrapper returning the two copied carousel contact sheets.

    It intentionally does not pair pages by index; callers receive a complete
    anonymous package with one contact sheet per variant.
    """

    package = compose_blind_package(report, out_dir)
    return tuple(package.contact_sheet_paths[label] for label in ("A", "B"))
