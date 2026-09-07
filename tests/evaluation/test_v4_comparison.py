"""Blind A/B comparison: anonymized complete-carousel review packages."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src.evaluation.v4_comparison import (
    BlindComparisonReport,
    VariantBundle,
    VariantPage,
    build_blind_report,
    compose_blind_package,
)


def _image_bundle(tmp_path: Path, version: str, *, pages: int, topic: str = "早C晚A") -> VariantBundle:
    from PIL import Image

    image_dir = tmp_path / version
    image_dir.mkdir()
    page_paths = []
    for ordinal in range(1, pages + 1):
        path = image_dir / f"private-{version}-{ordinal}.png"
        Image.new("RGB", (60, 80), (ordinal, 0, 0)).save(path, format="PNG")
        page_paths.append(
            VariantPage(
                page_id=f"{version}-source-{ordinal}",
                image_path=path,
                hard_qa_passed=True,
                evidence={"private_source": str(path)},
            )
        )
    contact_sheet_path = image_dir / f"private-{version}-contact.png"
    Image.new("RGB", (120, 80), "#FFFFFF").save(contact_sheet_path, format="PNG")
    return VariantBundle(
        workflow_version=version,
        topic=topic,
        pages=tuple(page_paths),
        contact_sheet_path=contact_sheet_path,
        attempts=2,
        latency_ms=1200,
        revision_rounds=1,
    )


def _pair(tmp_path: Path) -> tuple[VariantBundle, VariantBundle]:
    return (
        _image_bundle(tmp_path, "llm_scene_v3", pages=1),
        _image_bundle(tmp_path, "llm_scene_v4", pages=1),
    )


def test_blind_report_hides_variant_identity(tmp_path):
    v3, v4 = _pair(tmp_path)
    report = build_blind_report(v3, v4, seed="case-1")
    assert set(report.variants) == {"A", "B"}
    public = report.public_payload_json()
    assert "llm_scene_v3" not in public
    assert "llm_scene_v4" not in public
    assert "早C晚A" not in public  # topic stays private too
    parsed = json.loads(public)
    for payload in parsed["variants"].values():
        assert payload["page_count"] == 1
        assert payload["pages"] == [{"ordinal": 1}]


def test_identity_is_private_and_seed_deterministic(tmp_path):
    v3, v4 = _pair(tmp_path)
    first = build_blind_report(v3, v4, seed="case-1")
    second = build_blind_report(v3, v4, seed="case-1")
    assert first.identity == second.identity
    assert set(first.identity.values()) == {"llm_scene_v3", "llm_scene_v4"}
    flipped = build_blind_report(v3, v4, seed="case-2")
    swapped = {"A": first.identity["B"], "B": first.identity["A"]}
    assert flipped.identity in (first.identity, swapped)
    # The identity mapping lives on a separate object, never in the payload.
    assert "llm_scene_v3" not in first.public_payload_json()


def test_blind_package_preserves_every_page_when_counts_differ(tmp_path):
    baseline = _image_bundle(tmp_path, "baseline", pages=5)
    candidate = _image_bundle(tmp_path, "candidate", pages=7)
    report = build_blind_report(baseline, candidate, seed="case-01")

    package = compose_blind_package(report, tmp_path / "blind")

    assert len(package.variant_page_paths["A"]) + len(package.variant_page_paths["B"]) == 12
    assert sorted(report.variants[label]["page_count"] for label in ("A", "B")) == [5, 7]
    assert {path.name for path in package.contact_sheet_paths.values()} == {"contact-sheet.png"}
    assert all(
        path.parent.name == "pages"
        for paths in package.variant_page_paths.values()
        for path in paths
    )
    for label, source_paths in report.image_paths.items():
        for copied, source in zip(package.variant_page_paths[label], source_paths, strict=True):
            assert copied.read_bytes() == source.read_bytes()
            assert hashlib.sha256(copied.read_bytes()).hexdigest() == hashlib.sha256(
                source.read_bytes()
            ).hexdigest()


def test_public_tree_contains_no_private_identity_or_source_path(tmp_path):
    baseline = _image_bundle(tmp_path, "baseline", pages=1, topic="private topic")
    candidate = _image_bundle(tmp_path, "candidate", pages=1, topic="private topic")
    report = build_blind_report(baseline, candidate, seed="run-private-01")

    package = compose_blind_package(report, tmp_path / "blind")

    public_text = "\n".join(
        path.read_text("utf-8") for path in package.root.rglob("*.json")
    )
    assert "llm_scene" not in public_text
    assert "private topic" not in public_text
    assert str(tmp_path) not in public_text
    assert "run-" not in public_text
    assert "baseline" not in public_text
    assert "candidate" not in public_text
    assert all("identity" not in path.name for path in package.root.rglob("*"))


def test_blind_package_rejects_symlinked_source_image(tmp_path):
    baseline = _image_bundle(tmp_path, "baseline", pages=1)
    candidate = _image_bundle(tmp_path, "candidate", pages=1)
    symlink = tmp_path / "baseline" / "linked-page.png"
    symlink.symlink_to(baseline.pages[0].image_path)
    baseline = VariantBundle(
        **{**baseline.__dict__, "pages": (VariantPage("linked", symlink, True),)}
    )
    report = build_blind_report(baseline, candidate, seed="case-01")

    with pytest.raises(ValueError, match="symlink"):
        compose_blind_package(report, tmp_path / "blind")


def test_blind_package_rejects_existing_public_root(tmp_path):
    report = build_blind_report(*_pair(tmp_path), seed="case-01")
    public_root = tmp_path / "blind"
    public_root.mkdir()
    (public_root / "payload.json").write_text("existing", encoding="utf-8")

    with pytest.raises(FileExistsError, match="already exists"):
        compose_blind_package(report, public_root)
