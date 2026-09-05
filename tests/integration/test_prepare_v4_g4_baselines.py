"""Regression tests for the one-time v3 baseline preparation boundary."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from src.evaluation.v4_campaign import load_campaign_manifest


SCRIPT_PATH = Path(__file__).with_name("prepare_v4_g4_baselines.py")


def _load_script():
    spec = importlib.util.spec_from_file_location("prepare_v4_g4_baselines", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _artifact_helpers():
    path = Path(__file__).parents[1] / "publishing" / "test_artifacts.py"
    spec = importlib.util.spec_from_file_location("prepare_baseline_artifact_helpers", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_checkpoint(path: Path, thread_id: str, channels: dict) -> None:
    from langgraph.checkpoint.sqlite import SqliteSaver

    from src.checkpoint_serde import checkpoint_serializer

    connection = sqlite3.connect(path)
    try:
        saver = SqliteSaver(connection, serde=checkpoint_serializer())
        saver.setup()
        saver.put(
            {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}},
            {
                "v": 4,
                "id": "c" * 31 + "1",
                "ts": "2026-09-06T00:00:00+00:00",
                "channel_values": channels,
                "channel_versions": {name: "1" for name in channels},
                "versions_seen": {},
            },
            {"source": "loop", "step": 1, "writes": None, "parents": {}},
            [],
        )
    finally:
        connection.close()


def _package() -> dict:
    return {
        "focus_keyword": "分区护肤",
        "topic_id": "topic-1",
        "topic": "冻结主题",
        "angle_id": "angle-1",
        "angle": "冻结角度",
        "target_group": "通勤护肤人群",
        "core_pain": "分区不清",
        "title": "冻结标题",
        "cover_copy": "冻结封面",
        "content": "冻结正文",
        "hashtags": ["#护肤"],
        "domain": "beauty",
        "profile_version": "beauty-v1",
        "content_contract": {"first_screen_promise": "冻结承诺"},
    }


def test_run_id_loader_reads_exact_completed_v3_checkpoint_without_mutating_database(tmp_path):
    script = _load_script()
    checkpoint = tmp_path / "checkpoints.sqlite"
    package = _package()
    _write_checkpoint(
        checkpoint,
        "v3-thread-1",
        {
            "editorial_workflow_version": "llm_scene_v3",
            "review_status": "approved",
            "data_writed": True,
            "publish_package": package,
        },
    )
    before = hashlib.sha256(checkpoint.read_bytes()).hexdigest()

    loaded = script.load_v3_source_package("v3-thread-1", checkpoint)

    assert loaded == package
    assert hashlib.sha256(checkpoint.read_bytes()).hexdigest() == before


@pytest.mark.parametrize(
    "channels, message",
    [
        (
            {
                "editorial_workflow_version": "llm_scene_v4",
                "review_status": "approved",
                "data_writed": True,
                "publish_package": _package(),
            },
            "llm_scene_v3",
        ),
        (
            {
                "editorial_workflow_version": "llm_scene_v3",
                "review_status": "approved",
                "data_writed": False,
                "publish_package": _package(),
            },
            "completed",
        ),
    ],
)
def test_run_id_loader_rejects_wrong_version_or_incomplete_checkpoint(tmp_path, channels, message):
    script = _load_script()
    checkpoint = tmp_path / "checkpoints.sqlite"
    _write_checkpoint(checkpoint, "v3-thread-1", channels)

    with pytest.raises(ValueError, match=message):
        script.load_v3_source_package("v3-thread-1", checkpoint)


def test_cli_rejects_mixed_source_forms_before_creating_output(tmp_path):
    script = _load_script()
    input_path = tmp_path / "baseline-sources.json"
    input_path.write_text(
        json.dumps(
            [
                {
                    "case_id": "case-01",
                    "run_id": "v3-thread-1",
                    "source_package": "source.json",
                    "publish_bundle": "publish/case-01",
                },
                *[
                    {
                        "case_id": f"case-{number:02d}",
                        "source_package": f"source-{number}.json",
                        "publish_bundle": f"publish/case-{number:02d}",
                    }
                    for number in range(2, 11)
                ],
            ]
        ),
        encoding="utf-8",
    )
    output = tmp_path / "campaign"

    with pytest.raises(SystemExit):
        script.main(["--input", str(input_path), "--output", str(output)])

    assert not output.exists()


def test_cli_explicit_source_json_atomically_writes_loader_compatible_campaign(tmp_path):
    script = _load_script()
    helpers = _artifact_helpers()
    helpers.artifacts_module.PUBLISH_ROOT = tmp_path / "publish"
    entries = []
    for number in range(1, 11):
        package = helpers._publish_package(
            profile_version="beauty-v1",
            topic_id=f"topic-{number}",
            topic=f"冻结主题{number}",
            title=f"冻结标题{number}",
        )
        source_path = tmp_path / "sources" / f"case-{number:02d}.json"
        source_path.parent.mkdir(exist_ok=True)
        source_path.write_text(json.dumps(package, ensure_ascii=False), encoding="utf-8")
        state = helpers._completed_state(
            helpers._contracts(tmp_path / f"run-{number}"),
            package,
            render_dir=tmp_path / f"run-{number}" / "run-output",
        )
        bundle = helpers.export_publish_package(state).package_directory
        entries.append(
            {
                "case_id": f"case-{number:02d}",
                "source_package": str(source_path.relative_to(tmp_path)),
                "publish_bundle": str(bundle),
            }
        )
    input_path = tmp_path / "baseline-sources.json"
    input_path.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    output = tmp_path / "campaign"

    assert script.main(["--input", str(input_path), "--output", str(output)]) == 0

    manifest_path = output / "campaign-manifest.json"
    loaded = load_campaign_manifest(
        manifest_path,
        quality_manifest_path=Path(__file__).parents[1]
        / "fixtures"
        / "llm_scene_v4"
        / "quality_manifest.json",
    )
    assert len(loaded.cases) == 10
    assert all(Path(case.baseline_bundle_path).is_relative_to(output) for case in loaded.cases)


def test_cli_rejects_fewer_than_ten_cases_before_reading_sources_or_creating_output(tmp_path):
    script = _load_script()
    input_path = tmp_path / "baseline-sources.json"
    input_path.write_text(
        json.dumps(
            [
                {
                    "case_id": f"case-{number:02d}",
                    "source_package": f"missing-source-{number}.json",
                    "publish_bundle": f"missing-bundle-{number}",
                }
                for number in range(1, 10)
            ]
        ),
        encoding="utf-8",
    )
    output = tmp_path / "campaign"

    with pytest.raises(SystemExit):
        script.main(["--input", str(input_path), "--output", str(output)])

    assert not output.exists()


def test_cli_rejects_forbidden_production_output_before_reading_sources(tmp_path, capsys):
    script = _load_script()
    input_path = tmp_path / "baseline-sources.json"
    input_path.write_text(
        json.dumps(
            [
                {
                    "case_id": f"case-{number:02d}",
                    "source_package": f"missing-source-{number}.json",
                    "publish_bundle": f"missing-bundle-{number}",
                }
                for number in range(1, 11)
            ]
        ),
        encoding="utf-8",
    )
    forbidden = script.ROOT / "outputs" / "publish" / "g4-baseline"

    with pytest.raises(SystemExit):
        script.main(["--input", str(input_path), "--output", str(forbidden)])

    assert "forbidden" in capsys.readouterr().err
    assert not forbidden.exists()


@pytest.mark.parametrize(
    "case_id",
    [".", "..", "<absolute>", "../escaped-case", "nested/case", r"nested\case"],
)
def test_cli_rejects_unsafe_case_id_before_sources_or_filesystem_writes(
    case_id, tmp_path, capsys
):
    script = _load_script()
    escaped = tmp_path / "escaped-case"
    case_id = str(escaped) if case_id == "<absolute>" else case_id
    input_path = tmp_path / "baseline-sources.json"
    input_path.write_text(
        json.dumps(
            [
                {
                    "case_id": case_id if number == 1 else f"case-{number:02d}",
                    "source_package": f"missing-source-{number}.json",
                    "publish_bundle": f"missing-bundle-{number}",
                }
                for number in range(1, 11)
            ]
        ),
        encoding="utf-8",
    )
    output = tmp_path / "campaign"

    with pytest.raises(SystemExit):
        script.main(["--input", str(input_path), "--output", str(output)])

    assert "case_id" in capsys.readouterr().err
    assert not output.exists()
    assert not escaped.exists()
