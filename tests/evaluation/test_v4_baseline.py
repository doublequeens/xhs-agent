"""Regression tests for the one-time, byte-bound v3 baseline freezer."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

from src.evaluation.v4_campaign import CampaignCaseV4, load_campaign_manifest


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _artifact_helpers():
    path = Path(__file__).parents[1] / "publishing" / "test_artifacts.py"
    spec = importlib.util.spec_from_file_location("baseline_artifact_helpers", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _campaign_cases(tmp_path: Path, count: int = 10) -> list[CampaignCaseV4]:
    cases = []
    for number in range(1, count + 1):
        cases.append(
            CampaignCaseV4.create(
                {
                    "case_id": f"case-{number:02d}",
                    "domain": "beauty",
                    "subdomain": "skincare",
                    "topic_fingerprint": f"{number:064x}",
                    "source_contract_path": str(tmp_path / f"case-{number:02d}" / "source.json"),
                    "source_contract_sha256": "a" * 64,
                    "baseline_bundle_path": str(tmp_path / f"case-{number:02d}"),
                    "baseline_manifest_sha256": "b" * 64,
                    "baseline_pages": [
                        {
                            "page_id": "page-1",
                            "path": str(tmp_path / f"case-{number:02d}" / "page.png"),
                            "sha256": "c" * 64,
                        }
                    ],
                }
            )
        )
    return cases


@pytest.fixture
def v3_source(tmp_path: Path):
    """Build a real, attested v3 bundle from the publish-artifact fixtures."""

    helpers = _artifact_helpers()
    helpers.artifacts_module.PUBLISH_ROOT = tmp_path / "publish"
    contracts = helpers._contracts(tmp_path)
    package = helpers._publish_package(profile_version="beauty-v1")
    state = helpers._completed_state(contracts, package, render_dir=tmp_path / "run-output")
    artifacts = helpers.export_publish_package(state)
    return type(
        "V3Source",
        (),
        {
            "publish_package": package,
            "publish_bundle": artifacts.package_directory,
            "page_count": len(artifacts.page_paths),
        },
    )()


def test_freeze_baseline_copies_source_and_every_page_with_hashes(v3_source, tmp_path):
    from src.evaluation.v4_baseline import freeze_baseline_case

    case = freeze_baseline_case(
        case_id="case-01",
        source_package=v3_source.publish_package,
        publish_bundle=v3_source.publish_bundle,
        destination=tmp_path / "baseline" / "case-01",
    )

    assert case.source_contract_sha256 == _sha256_file(Path(case.source_contract_path))
    assert len(case.baseline_pages) == v3_source.page_count
    assert all(page.sha256 == _sha256_file(Path(page.path)) for page in case.baseline_pages)
    assert Path(case.baseline_bundle_path) == tmp_path / "baseline" / "case-01"
    bundle = Path(case.baseline_bundle_path)
    contact_sheet = bundle / "contact-sheet.png"
    assert contact_sheet.is_file()
    baseline_manifest = json.loads((bundle / "baseline-manifest.json").read_text(encoding="utf-8"))
    assert baseline_manifest["contact_sheet"] == {
        "path": "contact-sheet.png",
        "sha256": _sha256_file(contact_sheet),
    }
    assert [entry["page_id"] for entry in baseline_manifest["pages"]] == [
        page.page_id for page in case.baseline_pages
    ]
    assert [entry["path"] for entry in baseline_manifest["pages"]] == [
        Path(page.path).relative_to(bundle).as_posix() for page in case.baseline_pages
    ]


def test_campaign_loader_uses_frozen_case_after_checkpoint_is_unavailable(v3_source, monkeypatch, tmp_path):
    from src.evaluation.v4_baseline import freeze_baseline_case
    from src.graph_v4 import _read_verified_source_contract

    case = freeze_baseline_case(
        case_id="case-01",
        source_package=v3_source.publish_package,
        publish_bundle=v3_source.publish_bundle,
        destination=tmp_path / "baseline" / "case-01",
    )
    monkeypatch.setattr("src.graph.create_graph", lambda *args, **kwargs: pytest.fail("v3 graph loaded"))

    assert _read_verified_source_contract(case)["title"] == "分区护肤指南"


def test_freezer_rejects_publish_package_that_is_not_the_attested_content_lock(v3_source, tmp_path):
    from src.evaluation.v4_baseline import freeze_baseline_case

    source = dict(v3_source.publish_package)
    source["title"] = "被篡改的标题"
    with pytest.raises(ValueError, match="ContentLock|content lock|locked"):
        freeze_baseline_case(
            case_id="case-01",
            source_package=source,
            publish_bundle=v3_source.publish_bundle,
            destination=tmp_path / "baseline" / "case-01",
        )


def test_freezer_output_can_be_used_by_campaign_loader(v3_source, tmp_path):
    from src.evaluation.v4_baseline import freeze_baseline_case, write_campaign_manifest

    helpers = _artifact_helpers()
    helpers.artifacts_module.PUBLISH_ROOT = tmp_path / "packages"
    cases = []
    for number in range(1, 11):
        package = helpers._publish_package(
            profile_version="beauty-v1",
            topic_id=f"topic-{number}",
            topic=f"独立主题{number}",
            title=f"独立标题{number}",
        )
        state = helpers._completed_state(
            helpers._contracts(tmp_path / f"run-{number}"),
            package,
            render_dir=tmp_path / f"run-{number}" / "run-output",
        )
        bundle = helpers.export_publish_package(state).package_directory
        cases.append(
            freeze_baseline_case(
                case_id=f"case-{number:02d}",
                source_package=package,
                publish_bundle=bundle,
                destination=tmp_path / "baseline" / f"case-{number:02d}",
            )
        )

    manifest_path = write_campaign_manifest("g4-baseline", cases, tmp_path / "campaign.json")
    loaded = load_campaign_manifest(
        manifest_path,
        quality_manifest_path=Path(__file__).parents[1]
        / "fixtures"
        / "llm_scene_v4"
        / "quality_manifest.json",
    )
    assert len(loaded.cases) == 10


@pytest.mark.parametrize(
    "unsafe_case_id",
    [".", "..", "/absolute-case", "nested/case", r"nested\case"],
)
def test_freezer_rejects_unsafe_case_id_before_creating_destination(
    unsafe_case_id, v3_source, tmp_path
):
    from src.evaluation.v4_baseline import freeze_baseline_case

    destination = tmp_path / "baseline" / "case"
    with pytest.raises(ValueError, match="case_id"):
        freeze_baseline_case(
            case_id=unsafe_case_id,
            source_package=v3_source.publish_package,
            publish_bundle=v3_source.publish_bundle,
            destination=destination,
        )

    assert not destination.exists()


def test_freezer_rejects_static_symlink_inside_publish_bundle(v3_source, tmp_path):
    from src.evaluation.v4_baseline import freeze_baseline_case

    contact = v3_source.publish_bundle / "contact-sheet.png"
    outside = tmp_path / "outside-contact.png"
    outside.write_bytes(contact.read_bytes())
    contact.unlink()
    contact.symlink_to(outside)
    destination = tmp_path / "baseline" / "case-01"

    with pytest.raises(ValueError, match="symlink|unreadable|unstable"):
        freeze_baseline_case(
            case_id="case-01",
            source_package=v3_source.publish_package,
            publish_bundle=v3_source.publish_bundle,
            destination=destination,
        )

    assert not destination.exists()


def test_freezer_rejects_file_substitution_during_descriptor_read(
    v3_source, monkeypatch, tmp_path
):
    from src.evaluation import v4_baseline as baseline_module

    attestation = v3_source.publish_bundle / "publish-attestation.json"
    original_entry = tmp_path / "original-attestation.json"
    substitute = tmp_path / "substitute-attestation.json"
    substitute.write_bytes(attestation.read_bytes())
    original_read = baseline_module.os.read
    swapped = False

    def racing_read(descriptor: int, size: int) -> bytes:
        nonlocal swapped
        if not swapped:
            swapped = True
            attestation.rename(original_entry)
            attestation.symlink_to(substitute)
        return original_read(descriptor, size)

    monkeypatch.setattr(baseline_module.os, "read", racing_read)
    destination = tmp_path / "baseline" / "case-01"
    with pytest.raises(ValueError, match="changed|symlink|unreadable|unstable"):
        baseline_module.freeze_baseline_case(
            case_id="case-01",
            source_package=v3_source.publish_package,
            publish_bundle=v3_source.publish_bundle,
            destination=destination,
        )

    assert swapped is True
    assert not destination.exists()


def test_freezer_validates_campaign_case_before_promoting_colon_page_id(
    v3_source, monkeypatch, tmp_path
):
    from src.evaluation import v4_baseline as baseline_module

    helpers = _artifact_helpers()
    render = helpers._contracts(tmp_path / "render")["render_manifest"]
    first_page = render.pages[0].model_copy(update={"page_id": "page:1"})
    invalid_render = render.model_copy(update={"pages": (first_page, *render.pages[1:])})
    pages = [
        (f"pages/{page.sequence:02d}-{page.page_id}.png", f"page-{page.sequence}".encode())
        for page in invalid_render.pages
    ]
    monkeypatch.setattr(
        baseline_module,
        "_validate_v3_bundle",
        lambda *_args, **_kwargs: (invalid_render, pages, b"contact"),
    )
    destination = tmp_path / "baseline" / "case-01"

    with pytest.raises(ValueError, match="cannot contain ':'"):
        baseline_module.freeze_baseline_case(
            case_id="case-01",
            source_package=v3_source.publish_package,
            publish_bundle=v3_source.publish_bundle,
            destination=destination,
        )

    assert not destination.exists()


def test_campaign_manifest_competing_writer_is_never_overwritten(monkeypatch, tmp_path):
    from src.evaluation import v4_baseline as baseline_module

    destination = tmp_path / "campaign" / "campaign-manifest.json"
    competitor = b"competing writer"
    real_promote = baseline_module._rename_no_replace

    def competing_promote(staging: Path, target: Path) -> None:
        target.write_bytes(competitor)
        real_promote(staging, target)

    monkeypatch.setattr(baseline_module, "_rename_no_replace", competing_promote)
    with pytest.raises(ValueError, match="already exists"):
        baseline_module.write_campaign_manifest(
            "campaign", _campaign_cases(tmp_path), destination
        )

    assert destination.read_bytes() == competitor
    assert not tuple(destination.parent.glob(".*.staging"))


def test_invalid_campaign_manifest_does_not_create_destination_parent(tmp_path):
    from src.evaluation.v4_baseline import write_campaign_manifest

    destination = tmp_path / "not-created" / "campaign-manifest.json"
    with pytest.raises(ValueError, match="at least 10"):
        write_campaign_manifest("campaign", _campaign_cases(tmp_path, count=9), destination)

    assert not destination.parent.exists()
