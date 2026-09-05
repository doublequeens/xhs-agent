#!/usr/bin/env python
"""Render blind v4-vs-v3 shadow review evidence from the quality corpus.

Offline mode (default) composes the blind A/B contact sheets for the two
immutable quality-manifest cases and writes the anonymized blind payload
plus the private identity mapping side-by-side for the local reviewer.

The full G4 campaign (--campaign) additionally drives real shadow runs and
requires explicit credentials/approval; it is intentionally manual and is
not exercised by the offline test suite.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.evaluation.v4_calibration import load_quality_manifest  # noqa: E402
from src.evaluation.v4_campaign import load_campaign_manifest  # noqa: E402
from src.evaluation.v4_campaign_runner import CampaignRunner  # noqa: E402
from src.evaluation.v4_comparison import (  # noqa: E402
    VariantBundle,
    VariantPage,
    build_blind_report,
    compose_contact_sheets,
)

MANIFEST_PATH = ROOT / "tests" / "fixtures" / "llm_scene_v4" / "quality_manifest.json"


def _write_complete_contact_sheet(pages: tuple[VariantPage, ...], destination: Path) -> Path:
    """Render every source page into one private staging contact sheet."""

    from PIL import Image

    if not pages:
        raise ValueError("offline review contact sheet requires at least one page")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"offline review contact sheet already exists: {destination}")

    images = []
    for page in pages:
        with Image.open(page.image_path) as source:
            if source.format != "PNG":
                raise ValueError(f"offline review source page must be a PNG: {page.image_path}")
            images.append(source.convert("RGB"))

    columns = min(3, len(images))
    rows = (len(images) + columns - 1) // columns
    cell_width = max(image.width for image in images)
    cell_height = max(image.height for image in images)
    contact_sheet = Image.new("RGB", (columns * cell_width, rows * cell_height), "#FFFFFF")
    for ordinal, image in enumerate(images):
        contact_sheet.paste(image, ((ordinal % columns) * cell_width, (ordinal // columns) * cell_height))

    destination.parent.mkdir(parents=True, exist_ok=True)
    contact_sheet.save(destination, format="PNG")
    with Image.open(destination) as saved_sheet:
        if saved_sheet.format != "PNG":
            raise ValueError(f"offline review contact sheet is not a PNG: {destination}")
        saved_sheet.verify()
    return destination


def build_case_bundles(
    manifest: dict,
    case: dict,
    *,
    staging_dir: Path,
) -> tuple[VariantBundle, VariantBundle]:
    corpus_root = MANIFEST_PATH.parent
    v3_pages = []
    v4_pages = []
    for page in case["pages"]:
        path = corpus_root / case["case_id"] / page["path"]
        # Offline corpus pages are the historical v3 renders; the v4 side of
        # the offline sheet is the same reviewed page served as the blind
        # counterpart placeholder until a real shadow run replaces it.
        passed = page["label"] == "positive"
        v3_pages.append(
            VariantPage(
                page_id=page["page_id"],
                image_path=path,
                hard_qa_passed=passed,
                evidence={"corpus_label": page["label"], "human_issues": page["human_issues"]},
            )
        )
        v4_pages.append(
            VariantPage(
                page_id=page["page_id"],
                image_path=path,
                hard_qa_passed=passed,
                evidence={"corpus_label": page["label"], "human_issues": page["human_issues"]},
            )
        )
    critic = case["critic"]
    v3_page_tuple = tuple(v3_pages)
    v4_page_tuple = tuple(v4_pages)
    return (
        VariantBundle(
            workflow_version="llm_scene_v3",
            topic=case["case_id"],
            pages=v3_page_tuple,
            contact_sheet_path=_write_complete_contact_sheet(
                v3_page_tuple,
                staging_dir / "baseline-contact-sheet.png",
            ),
            attempts=int(critic.get("revision_round", 0)) + 1,
            latency_ms=0,
            revision_rounds=int(critic.get("revision_round", 0)),
        ),
        VariantBundle(
            workflow_version="llm_scene_v4",
            topic=case["case_id"],
            pages=v4_page_tuple,
            contact_sheet_path=_write_complete_contact_sheet(
                v4_page_tuple,
                staging_dir / "candidate-contact-sheet.png",
            ),
            attempts=int(critic.get("revision_round", 0)) + 1,
            latency_ms=0,
            revision_rounds=int(critic.get("revision_round", 0)),
        ),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render blind v4 shadow review evidence")
    parser.add_argument("--cases", type=int, default=None, help="number of campaign cases (offline mode only)")
    parser.add_argument("--output", type=Path, default=Path("outputs/review/llm_scene_v4"))
    parser.add_argument("--campaign", action="store_true", help="run the credential-backed G4 campaign (manual)")
    parser.add_argument("--manifest", type=Path, help="frozen G4 campaign manifest (required with --campaign)")
    parser.add_argument("--resume-case", help="resume exactly one campaign case at Human Review")
    parser.add_argument("--intent", type=Path, help="bounded Human Review intent JSON for --resume-case")
    args = parser.parse_args(argv)

    if args.campaign:
        if args.manifest is None:
            parser.error("--campaign requires --manifest")
        if args.cases is not None:
            parser.error("--cases is not valid with --campaign; manifest membership is authoritative")
        if (args.resume_case is None) != (args.intent is None):
            parser.error("--resume-case and --intent must be supplied together")
        if not os.environ.get("GEMINI_API_KEY"):
            parser.error("--campaign requires GEMINI_API_KEY before creating campaign state")
        output_root = CampaignRunner._validated_output_root(args.output)
        campaign = load_campaign_manifest(args.manifest, quality_manifest_path=MANIFEST_PATH)
        runner = CampaignRunner.production(campaign, output_root=output_root)
        if args.resume_case is None:
            progress = runner.start_pending_cases()
        else:
            try:
                intent = json.loads(args.intent.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                parser.error(f"--intent must be readable JSON: {error}")
            if not isinstance(intent, dict):
                parser.error("--intent must contain one JSON object")
            progress = runner.resume_case(args.resume_case, intent)
        print(progress.to_json())
        return 0 if progress.failed == 0 else 1

    if args.resume_case is not None or args.intent is not None:
        parser.error("--resume-case/--intent require --campaign")

    manifest = load_quality_manifest(MANIFEST_PATH)
    output = args.output
    output.mkdir(parents=True, exist_ok=True)

    index = []
    for case in manifest["cases"]:
        v3, v4 = build_case_bundles(
            manifest,
            case,
            staging_dir=output / case["case_id"] / "staging",
        )
        report = build_blind_report(v3, v4, seed=case["case_id"])
        sheets = compose_contact_sheets(report, output / case["case_id"] / "sheets")
        (output / case["case_id"] / "blind-payload.json").write_text(
            report.public_payload_json(), encoding="utf-8"
        )
        # The identity mapping is review-local evidence; it never enters the
        # blind payload handed to a reviewer.
        (output / case["case_id"] / "identity.private.json").write_text(
            json.dumps(dict(report.identity), ensure_ascii=False, sort_keys=True, indent=2),
            encoding="utf-8",
        )
        index.append(
            {
                "case_id": case["case_id"],
                "sheets": len(sheets),
                "labels": dict(report.identity),
            }
        )
    (output / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"wrote {len(index)} blind case packages under {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
