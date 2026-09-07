#!/usr/bin/env python
"""Freeze completed v3 publish bundles into one immutable G4 corpus.

This is the sole one-time checkpoint boundary for baseline preparation.  The
campaign runtime imports neither this script nor the v3 graph.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import stat
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.evaluation.v4_baseline import (  # noqa: E402
    _rename_no_replace,
    _validate_case_id_component,
    freeze_baseline_case,
    write_campaign_manifest,
)
from src.evaluation.v4_campaign import CampaignCaseV4  # noqa: E402
from src.evaluation.v4_campaign_runner import CampaignRunner  # noqa: E402


def _read_json(path: Path, *, label: str) -> Any:
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise ValueError(f"{label} must be a real regular file")
        return json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{label} must be readable UTF-8 JSON") from error


def load_v3_source_package(run_id: str, checkpoint_path: Path) -> dict[str, Any]:
    """Read one exact, approved v3 terminal package without importing a graph."""

    if type(run_id) is not str or not run_id:
        raise ValueError("run_id must be one exact non-empty checkpoint thread id")
    checkpoint_path = Path(checkpoint_path).expanduser()
    try:
        info = checkpoint_path.lstat()
    except OSError as error:
        raise ValueError("v3 checkpoint database is missing") from error
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ValueError("v3 checkpoint database must be a real regular file")

    try:
        from langgraph.checkpoint.sqlite import SqliteSaver
    except ModuleNotFoundError as error:  # pragma: no cover - dependency guard
        raise ValueError("langgraph SQLite checkpoint support is unavailable") from error
    from src.checkpoint_serde import checkpoint_serializer

    connection = sqlite3.connect(checkpoint_path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        saver = SqliteSaver(connection, serde=checkpoint_serializer())
        try:
            checkpoint_tuple = saver.get_tuple(
                {"configurable": {"thread_id": run_id}}
            )
        except sqlite3.Error as error:
            raise ValueError("v3 checkpoint database is unreadable") from error
        checkpoint = (
            getattr(checkpoint_tuple, "checkpoint", None)
            if checkpoint_tuple is not None
            else None
        )
        returned_config = (
            getattr(checkpoint_tuple, "config", None)
            if checkpoint_tuple is not None
            else None
        )
        returned_id = (
            returned_config.get("configurable", {}).get("thread_id")
            if isinstance(returned_config, Mapping)
            else None
        )
        if returned_id != run_id:
            raise ValueError("v3 checkpoint identity does not exactly match run_id")
        if not isinstance(checkpoint, Mapping):
            raise ValueError("v3 checkpoint has no state for run_id")
        channels = checkpoint.get("channel_values")
        if not isinstance(channels, Mapping):
            raise ValueError("v3 checkpoint has no channel values")
    finally:
        connection.close()

    if channels.get("editorial_workflow_version") != "llm_scene_v3":
        raise ValueError("baseline run must be exactly llm_scene_v3")
    if channels.get("review_status") != "approved" or channels.get("data_writed") is not True:
        raise ValueError("baseline run must be a completed approved v3 checkpoint")
    package = channels.get("publish_package")
    if not isinstance(package, Mapping):
        raise ValueError("completed v3 checkpoint lacks an exact publish package")
    return dict(package)


def _validated_entries(input_path: Path, parser: argparse.ArgumentParser) -> list[dict[str, Any]]:
    try:
        payload = _read_json(input_path, label="--input")
    except ValueError as error:
        parser.error(str(error))
    if not isinstance(payload, list):
        parser.error("--input must contain one JSON array")
    if len(payload) < 10:
        parser.error("--input must contain at least 10 baseline cases")

    validated: list[dict[str, Any]] = []
    seen_case_ids: set[str] = set()
    run_keys = {"case_id", "run_id", "publish_bundle"}
    explicit_keys = {"case_id", "source_package", "publish_bundle"}
    for index, entry in enumerate(payload):
        if not isinstance(entry, dict) or set(entry) not in (run_keys, explicit_keys):
            parser.error(
                f"entry {index} must use exactly case_id/publish_bundle and one of run_id/source_package"
            )
        if any(type(entry[key]) is not str or not entry[key] for key in entry):
            parser.error(f"entry {index} values must be non-empty strings")
        try:
            _validate_case_id_component(entry["case_id"])
        except ValueError as error:
            parser.error(str(error))
        if entry["case_id"] in seen_case_ids:
            parser.error(f"duplicate case_id: {entry['case_id']}")
        seen_case_ids.add(entry["case_id"])
        validated.append(dict(entry))
    return validated


def _finalized_case(case: CampaignCaseV4, *, staging: Path, output: Path) -> CampaignCaseV4:
    """Replace outer staging paths with their immutable post-promotion paths."""

    payload = case.model_dump(mode="json", exclude={"canonical_sha256"})
    for field in ("source_contract_path", "baseline_bundle_path"):
        payload[field] = str(output / Path(payload[field]).relative_to(staging))
    payload["baseline_pages"] = [
        {
            **page,
            "path": str(output / Path(page["path"]).relative_to(staging)),
        }
        for page in payload["baseline_pages"]
    ]
    return CampaignCaseV4.create(payload)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Freeze v3 evidence for a G4 campaign")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--checkpoint-path", type=Path, default=ROOT / "checkpoints.sqlite")
    args = parser.parse_args(argv)

    input_path = args.input.resolve()
    entries = _validated_entries(input_path, parser)
    try:
        output = CampaignRunner._validated_output_root(args.output)
    except ValueError as error:
        parser.error(str(error))
    if output.exists() or output.is_symlink():
        parser.error(f"--output already exists: {output}")
    input_root = input_path.parent
    prepared: list[tuple[str, dict[str, Any], Path]] = []
    for entry in entries:
        if "run_id" in entry:
            try:
                source = load_v3_source_package(entry["run_id"], args.checkpoint_path)
            except ValueError as error:
                parser.error(f"{entry['case_id']}: {error}")
        else:
            source_path = Path(entry["source_package"])
            if not source_path.is_absolute():
                source_path = input_root / source_path
            try:
                source = _read_json(source_path, label=f"{entry['case_id']} source_package")
            except ValueError as error:
                parser.error(str(error))
            if not isinstance(source, dict):
                parser.error(f"{entry['case_id']} source_package must contain one JSON object")
        bundle = Path(entry["publish_bundle"])
        if not bundle.is_absolute():
            bundle = input_root / bundle
        prepared.append((entry["case_id"], source, bundle))

    output.parent.mkdir(parents=True, exist_ok=True)
    staging = output.parent / f".{output.name}.{uuid.uuid4().hex}.staging"
    try:
        staging.mkdir()
        cases = []
        for case_id, source, bundle in prepared:
            staged_case = freeze_baseline_case(
                case_id=case_id,
                source_package=source,
                publish_bundle=bundle,
                destination=staging / "baseline" / case_id,
            )
            cases.append(_finalized_case(staged_case, staging=staging, output=output))
        write_campaign_manifest(output.name, cases, staging / "campaign-manifest.json")
        _rename_no_replace(staging, output)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise

    print(f"wrote {len(cases)} frozen baseline cases under {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
