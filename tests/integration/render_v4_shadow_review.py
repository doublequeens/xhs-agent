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
import hashlib
import json
import os
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.evaluation.v4_calibration import evaluate_calibration, load_quality_manifest  # noqa: E402
from src.evaluation.v4_campaign import BlindDecisionV4, load_campaign_manifest  # noqa: E402
from src.evaluation.v4_campaign_gate import (  # noqa: E402
    CampaignThresholdsV4,
    evaluate_release_gate,
)
from src.evaluation.v4_campaign_report import (  # noqa: E402
    CampaignReportResultV4,
    VerificationEvidenceV4,
    bind_blind_review_evidence,
    load_blind_workspace,
    write_blind_workspace,
    write_sanitized_report,
)
from src.evaluation.v4_campaign_runner import CampaignRunner  # noqa: E402
from src.evaluation.v4_comparison import (  # noqa: E402
    VariantBundle,
    VariantPage,
    build_blind_report,
    compose_contact_sheets,
)
from src.schemas.v4.publishing import ShadowManifestV4  # noqa: E402

MANIFEST_PATH = ROOT / "tests" / "fixtures" / "llm_scene_v4" / "quality_manifest.json"
COMPARISON_DIR = "comparison"


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _read_json_file(path: Path, *, label: str):
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise ValueError(f"{label} must be a real regular file")
        payload = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{label} must be readable UTF-8 JSON") from error
    return payload


def _build_completed_bundles(manifest, evidence, runner) -> dict[str, tuple[VariantBundle, VariantBundle]]:
    """Reopen frozen baseline and completed shadow bytes for every case."""

    evidence.validate_integrity(manifest)
    evidence_cases = {case.case_id: case for case in evidence.cases}
    bundles = {}
    for case in manifest.cases:
        baseline_root = Path(case.baseline_bundle_path)
        baseline_manifest_raw = runner._read_hashed_file(
            baseline_root,
            "baseline-manifest.json",
            case.baseline_manifest_sha256,
        )
        try:
            baseline_manifest = json.loads(baseline_manifest_raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("baseline manifest is not readable UTF-8 JSON") from error
        contact = baseline_manifest.get("contact_sheet") if isinstance(baseline_manifest, dict) else None
        if (
            not isinstance(contact, dict)
            or set(contact) != {"path", "sha256"}
            or not isinstance(contact["path"], str)
            or not isinstance(contact["sha256"], str)
        ):
            raise ValueError("baseline manifest must bind one exact contact sheet")
        runner._read_hashed_file(baseline_root, contact["path"], contact["sha256"])
        baseline_pages = []
        for page in case.baseline_pages:
            page_path = Path(page.path)
            try:
                relative_page = page_path.relative_to(baseline_root).as_posix()
            except ValueError as error:
                raise ValueError("frozen baseline page escapes its case root") from error
            runner._read_hashed_file(baseline_root, relative_page, page.sha256)
            baseline_pages.append(VariantPage(page.page_id, page_path, True))

        shadow_root = runner.shadow_bundle_for_case(case.case_id)
        shadow = ShadowManifestV4.model_validate_json(
            runner._read_regular_file(shadow_root, "shadow-manifest.json")
        )
        evidence_case = evidence_cases[case.case_id]
        shadow_pages = []
        for page in evidence_case.v4_pages:
            runner._read_hashed_file(shadow_root, page.path, page.sha256)
            shadow_pages.append(
                VariantPage(page.page_id, shadow_root / page.path, True)
            )
        contact_sha256 = shadow.page_sha256.get("contact-sheet.png")
        if contact_sha256 is None:
            raise ValueError("completed shadow manifest does not bind its contact sheet")
        runner._read_hashed_file(shadow_root, "contact-sheet.png", contact_sha256)
        bundles[case.case_id] = (
            VariantBundle(
                "llm_scene_v3",
                case.case_id,
                tuple(baseline_pages),
                baseline_root / contact["path"],
                0,
                0,
                0,
            ),
            VariantBundle(
                "llm_scene_v4",
                case.case_id,
                tuple(shadow_pages),
                shadow_root / "contact-sheet.png",
                0,
                0,
                0,
            ),
        )
    return bundles


def _prepare_blind_workspace(manifest, output_root: Path, *, registry_path: Path) -> None:
    runner = CampaignRunner.existing(
        manifest, output_root=output_root, registry_path=registry_path
    )
    try:
        evidence = runner.collect_evidence()
        bundles = _build_completed_bundles(manifest, evidence, runner)
        workspace = write_blind_workspace(
            manifest, bundles, output_root / COMPARISON_DIR
        )
        print(
            json.dumps(
                {"campaign_id": manifest.campaign_id, "blind_cases": len(workspace.case_ids)},
                sort_keys=True,
            )
        )
    finally:
        runner.close()


def _submit_blind_decision(manifest, output_root: Path, decision_path: Path) -> None:
    payload = _read_json_file(decision_path, label="--blind-decision")
    if not isinstance(payload, dict) or set(payload) != {
        "case_id",
        "decision",
        "critical_pages",
    }:
        raise ValueError(
            "--blind-decision requires exactly case_id, decision and critical_pages"
        )
    if not isinstance(payload["critical_pages"], list) or any(
        not isinstance(item, str) for item in payload["critical_pages"]
    ):
        raise ValueError("critical_pages must contain anonymous side:ordinal strings")
    workspace = load_blind_workspace(manifest, output_root / COMPARISON_DIR)
    decision = BlindDecisionV4.create(
        {
            "case_id": payload["case_id"],
            "decision": payload["decision"],
            "blind_payload_sha256": workspace.blind_payload_sha256(payload["case_id"]),
            "critical_page_issues": payload["critical_pages"],
        }
    )
    workspace.write_decision(decision)
    print(json.dumps({"case_id": decision.case_id, "decision_locked": True}, sort_keys=True))


def _write_campaign_report(
    manifest,
    output_root: Path,
    *,
    registry_path: Path,
    calibration_runs_path: Path,
    report_path: Path,
    report_date: str,
    verification_evidence_path: Path | None,
) -> bool:
    verification_evidence = None
    if verification_evidence_path is not None:
        raw_verification = _read_json_file(
            verification_evidence_path, label="--verification-evidence"
        )
        if not isinstance(raw_verification, dict):
            raise ValueError("--verification-evidence must contain one JSON object")
        verification_evidence = VerificationEvidenceV4.from_mapping(raw_verification)
    runs = _read_json_file(calibration_runs_path, label="--calibration-runs")
    if not isinstance(runs, list) or not runs or any(not isinstance(run, dict) for run in runs):
        raise ValueError("--calibration-runs must contain a non-empty JSON array of objects")
    quality = load_quality_manifest(MANIFEST_PATH)
    calibration = evaluate_calibration(quality, runs)
    runner = CampaignRunner.existing(
        manifest, output_root=output_root, registry_path=registry_path
    )
    try:
        evidence = runner.collect_evidence()
        bundles = _build_completed_bundles(manifest, evidence, runner)
        workspace = load_blind_workspace(manifest, output_root / COMPARISON_DIR)
        reviewed = bind_blind_review_evidence(
            workspace, evidence, bundles=bundles
        )
        gate = evaluate_release_gate(
            quality,
            manifest,
            reviewed,
            attempt_ledger=runner.attempt_ledger,
        )
        report = CampaignReportResultV4(
            campaign_id=manifest.campaign_id,
            report_date=report_date,
            reviewer_role="independent-blind-reviewer",
            case_ids=tuple(case.case_id for case in manifest.cases),
            thresholds=CampaignThresholdsV4.model_validate(quality["campaign"]),
            release_gate=gate,
            calibration=calibration,
            verification_evidence=verification_evidence,
            approval_status="PENDING_OWNER_APPROVAL",
            evidence_scope="CAMPAIGN_STATE",
        )
        write_sanitized_report(report, report_path)
        return (
            gate.gate_passed
            and calibration.gate_passed
            and verification_evidence is not None
            and verification_evidence.status == "PASSED"
        )
    finally:
        runner.close()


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
    parser.add_argument("--registry-path", type=Path, default=ROOT / "data" / "agent_runs.sqlite")
    parser.add_argument("--prepare-blind", action="store_true", help="build all anonymous packages from completed campaign state")
    parser.add_argument("--blind-decision", type=Path, help="append one carousel-level anonymous blind decision")
    parser.add_argument("--report", type=Path, help="write the sanitized Gate and calibration report")
    parser.add_argument("--calibration-runs", type=Path, help="case-qualified repeated critic decisions for --report")
    parser.add_argument(
        "--report-date",
        default=datetime.now(timezone.utc).date().isoformat(),
        help="ISO date recorded in the deterministic report",
    )
    parser.add_argument(
        "--verification-evidence",
        type=Path,
        help="operator-recorded tested-tree identity and closed verification outcomes",
    )
    args = parser.parse_args(argv)

    if args.campaign:
        if args.manifest is None:
            parser.error("--campaign requires --manifest")
        if args.cases is not None:
            parser.error("--cases is not valid with --campaign; manifest membership is authoritative")
        if (args.resume_case is None) != (args.intent is None):
            parser.error("--resume-case and --intent must be supplied together")
        postprocess_actions = sum(
            (args.prepare_blind, args.blind_decision is not None, args.report is not None)
        )
        if postprocess_actions > 1:
            parser.error("choose only one of --prepare-blind, --blind-decision or --report")
        if postprocess_actions and (args.resume_case is not None or args.intent is not None):
            parser.error("campaign postprocessing cannot be combined with --resume-case/--intent")
        if args.report is not None and args.calibration_runs is None:
            parser.error("--report requires --calibration-runs")
        if args.report is None and args.calibration_runs is not None:
            parser.error("--calibration-runs requires --report")
        if args.report is None and args.verification_evidence is not None:
            parser.error("--verification-evidence requires --report")
        output_root = CampaignRunner._validated_output_root(args.output)
        report_path = (
            CampaignRunner._validated_campaign_state_path(
                args.report, label="campaign report destination"
            )
            if args.report is not None
            else None
        )
        campaign = load_campaign_manifest(args.manifest, quality_manifest_path=MANIFEST_PATH)
        if args.prepare_blind:
            _prepare_blind_workspace(
                campaign, output_root, registry_path=args.registry_path
            )
            return 0
        if args.blind_decision is not None:
            _submit_blind_decision(campaign, output_root, args.blind_decision)
            return 0
        if args.report is not None:
            passed = _write_campaign_report(
                campaign,
                output_root,
                registry_path=args.registry_path,
                calibration_runs_path=args.calibration_runs,
                report_path=report_path,
                report_date=args.report_date,
                verification_evidence_path=args.verification_evidence,
            )
            return 0 if passed else 1
        if not os.environ.get("GEMINI_API_KEY"):
            parser.error("campaign start/resume requires GEMINI_API_KEY before creating live state")
        runner = CampaignRunner.production(
            campaign, output_root=output_root, registry_path=args.registry_path
        )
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

    if (
        args.resume_case is not None
        or args.intent is not None
        or args.prepare_blind
        or args.blind_decision is not None
        or args.report is not None
        or args.calibration_runs is not None
    ):
        parser.error("campaign execution and postprocessing actions require --campaign")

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
