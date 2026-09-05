"""Offline lifecycle coverage for the credential-backed G4 runner."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from src.evaluation.v4_campaign import load_campaign_manifest
from src.run_registry import RunRegistry


QUALITY_MANIFEST = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "llm_scene_v4"
    / "quality_manifest.json"
)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _hashed(payload: dict) -> dict:
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return {**payload, "canonical_sha256": _sha256(body)}


@pytest.fixture
def valid_manifest(tmp_path: Path):
    cases = []
    for ordinal in range(10):
        case_id = f"case-{ordinal + 1:02d}"
        root = tmp_path / "baseline" / case_id
        root.mkdir(parents=True)
        source = {
            "domain": "beauty", "profile_version": "beauty-v1",
            "focus_keyword": case_id, "topic": case_id, "topic_id": case_id,
            "angle": "angle", "angle_id": "angle-1", "target_group": "target",
            "core_pain": "pain", "title": "Frozen title", "cover_copy": "cover",
            "first_screen_promise": "promise", "content": "content", "hashtags": ["#frozen"],
        }
        source_path = root / "source-contract.json"
        source_bytes = json.dumps(source, sort_keys=True, separators=(",", ":")).encode()
        source_path.write_bytes(source_bytes)
        page_path = root / "page-1.png"
        page_bytes = f"page-{ordinal}".encode()
        page_path.write_bytes(page_bytes)
        baseline = {
            "case_id": case_id,
            "source_contract_sha256": _sha256(source_bytes),
            "pages": [{"page_id": "page-1", "path": "page-1.png", "sha256": _sha256(page_bytes)}],
        }
        baseline_bytes = json.dumps(baseline, sort_keys=True, separators=(",", ":")).encode()
        (root / "baseline-manifest.json").write_bytes(baseline_bytes)
        page = _hashed({"page_id": "page-1", "path": str(page_path), "sha256": _sha256(page_bytes)})
        cases.append(_hashed({
            "case_id": case_id, "domain": "beauty", "subdomain": "skincare",
            "topic_fingerprint": _sha256(case_id.encode()), "source_contract_path": str(source_path),
            "source_contract_sha256": _sha256(source_bytes), "baseline_bundle_path": str(root),
            "baseline_manifest_sha256": _sha256(baseline_bytes), "baseline_pages": [page],
        }))
    payload = _hashed({
        "campaign_id": "g4-runner-test",
        "thresholds_sha256": _sha256(QUALITY_MANIFEST.read_bytes()),
        "cases": cases,
    })
    path = tmp_path / "campaign.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return load_campaign_manifest(path, quality_manifest_path=QUALITY_MANIFEST)


class FakeCampaignGraphDriver:
    def __init__(self, *, waiting: bool) -> None:
        self.waiting = waiting
        self.started: list[tuple[object, dict]] = []

    def start(self, run, initial_state):
        self.started.append((run, initial_state))
        return {"status": "WAITING_HUMAN" if self.waiting else "COMPLETED"}

    def starts_for(self, case_id: str) -> int:
        return sum(initial["source_run_id"] == case_id for _, initial in self.started)


def test_runner_creates_only_v4_shadow_runs(valid_manifest, tmp_path):
    from src.evaluation.v4_campaign_runner import CampaignRunner

    registry = RunRegistry(tmp_path / "runs.sqlite")
    driver = FakeCampaignGraphDriver(waiting=True)
    progress = CampaignRunner(
        valid_manifest, registry=registry, graph_driver=driver, output_root=tmp_path / "campaign"
    ).start_pending_cases()

    assert progress.waiting_human == 10
    assert {run.workflow_version for run in registry.list_recent(20)} == {"llm_scene_v4"}
    assert {run.run_mode for run in registry.list_recent(20)} == {"shadow"}


def test_runner_resume_does_not_duplicate_finished_case(valid_manifest, tmp_path):
    from src.evaluation.v4_campaign_runner import CampaignRunner

    registry = RunRegistry(tmp_path / "runs.sqlite")
    driver = FakeCampaignGraphDriver(waiting=False)
    runner = CampaignRunner(valid_manifest, registry=registry, graph_driver=driver, output_root=tmp_path / "campaign")
    runner.start_pending_cases()
    runner.start_pending_cases()

    assert driver.starts_for("case-01") == 1


def test_real_v4_sqlite_graph_waits_then_terminates_as_shadow(monkeypatch, tmp_path):
    """The campaign's review boundary survives a real SQLite checkpoint hop."""

    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.types import Command

    from src.checkpoint_serde import checkpoint_serializer
    from src.graph_v4 import create_graph_v4
    from tests.integration.v4_harness import V4Harness

    harness = V4Harness(monkeypatch, tmp_path, thread_id="campaign-sqlite-run")
    harness._install_stubs(critic_passes=True)
    connection = sqlite3.connect(tmp_path / "checkpoints.sqlite", check_same_thread=False)
    saver = SqliteSaver(connection, serde=checkpoint_serializer())
    saver.setup()
    graph = create_graph_v4(checkpointer=saver)
    config = harness.config()

    graph.invoke(harness.initial_state("shadow"), config)
    assert graph.get_state(config).next == ("human_review",)
    graph.invoke(Command(resume={"intent": {"action": "APPROVE"}}), config)
    values = graph.get_state(config).values
    assert graph.get_state(config).next == ()
    assert values["current_node"] == "SHADOW_ARTIFACT_WRITER"
    assert Path(values["shadow_bundle_path"]).is_dir()
    connection.close()
