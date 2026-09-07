"""Offline lifecycle coverage for the credential-backed G4 runner."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace
from pathlib import Path

import pytest

from src.evaluation.v4_campaign import load_campaign_manifest
from src.run_registry import RunRegistry
from src.visual_runtime.attempt_ledger import AttemptLedger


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


def test_production_sets_the_g4_sixty_second_gateway_policy(monkeypatch, valid_manifest, tmp_path):
    from src.evaluation.v4_campaign_runner import CampaignRunner

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    observed = {}
    monkeypatch.setattr("src.visual_ai.factory.get_v4_visual_llm_gateway", lambda **kwargs: observed.update(kwargs) or object())
    monkeypatch.setattr("src.graph_v4.create_graph_v4", lambda **_kwargs: object())

    runner = CampaignRunner.production(
        valid_manifest, output_root=tmp_path / "campaign", registry_path=tmp_path / "runs.sqlite",
        checkpoint_path=tmp_path / "checkpoints.sqlite",
    )

    assert observed["ledger"] is runner.attempt_ledger
    assert observed["default_policy"].deadline_seconds == 60
    assert observed["default_policy"].max_attempts == 3
    runner.attempt_ledger.close()
    runner.registry.close()


def test_existing_reopens_campaign_state_without_credentials_or_live_gateway(monkeypatch, valid_manifest, tmp_path):
    from src.evaluation.v4_campaign_runner import CampaignRunner

    state_root = tmp_path / "campaign"
    registry_path = tmp_path / "runs.sqlite"
    writer = CampaignRunner(
        valid_manifest,
        registry=RunRegistry(registry_path),
        graph_driver=FakeCampaignGraphDriver(waiting=True),
        output_root=state_root,
    )
    writer.start_pending_cases()
    writer.registry.close()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(
        "src.visual_ai.factory.get_v4_visual_llm_gateway",
        lambda **_kwargs: pytest.fail("report-only state must not construct a live gateway"),
    )

    reopened = CampaignRunner.existing(
        valid_manifest,
        output_root=state_root,
        registry_path=registry_path,
    )

    assert reopened.progress().waiting_human == 10
    assert reopened.graph_driver is None
    assert reopened.attempt_ledger is not None
    reopened.close()


def test_same_store_runner_reopens_and_resumes_existing_campaign(
    valid_manifest, tmp_path
):
    from src.evaluation.v4_campaign_runner import CampaignRunner

    state_root = tmp_path / "campaign"
    registry_path = tmp_path / "runs.sqlite"
    writer = CampaignRunner(
        valid_manifest,
        registry=RunRegistry(registry_path),
        graph_driver=FakeCampaignGraphDriver(waiting=True),
        output_root=state_root,
    )
    writer.start_pending_cases()
    writer.close()

    class ResumeDriver:
        def resume(self, _run, _intent, *, candidate_id):
            return {
                "status": "COMPLETED",
                "values": {"candidate_id": candidate_id},
            }

    reopened = CampaignRunner(
        valid_manifest,
        registry=RunRegistry(registry_path),
        graph_driver=ResumeDriver(),
        output_root=state_root,
    )
    try:
        progress = reopened.resume_case("case-01", {"action": "APPROVE"})
        assert progress.completed == 1
        assert progress.waiting_human == 9
    finally:
        reopened.close()


def test_injected_runner_rejects_registry_and_ledger_from_different_stores(
    valid_manifest, tmp_path
):
    from src.evaluation.v4_campaign_runner import CampaignRunner

    registry = RunRegistry(tmp_path / "runs.sqlite")
    ledger = AttemptLedger(tmp_path / "unrelated.sqlite")
    try:
        with pytest.raises(ValueError, match="same SQLite store"):
            CampaignRunner(
                valid_manifest,
                registry=registry,
                graph_driver=FakeCampaignGraphDriver(waiting=True),
                output_root=tmp_path / "campaign",
                attempt_ledger=ledger,
            )
    finally:
        ledger.close()
        registry.close()


def test_existing_output_with_unbound_store_fails_without_manufacturing_binding(
    valid_manifest, tmp_path
):
    from src.evaluation.v4_campaign_runner import CampaignRunner

    state_root = tmp_path / "campaign"
    writer = CampaignRunner(
        valid_manifest,
        registry=RunRegistry(tmp_path / "execution.sqlite"),
        graph_driver=FakeCampaignGraphDriver(waiting=True),
        output_root=state_root,
    )
    writer.start_pending_cases()
    root_before = (state_root / "campaign-binding.json").read_bytes()
    writer.close()

    wrong_registry = RunRegistry(tmp_path / "wrong.sqlite")
    wrong_ledger = AttemptLedger(tmp_path / "wrong.sqlite")
    wrong = CampaignRunner(
        valid_manifest,
        registry=wrong_registry,
        graph_driver=FakeCampaignGraphDriver(waiting=True),
        output_root=state_root,
        attempt_ledger=wrong_ledger,
    )
    try:
        with pytest.raises(ValueError, match="binding evidence is missing"):
            wrong.start_pending_cases()
        assert (
            wrong_ledger.connection.execute(
                "SELECT COUNT(*) FROM visual_campaign_bindings"
            ).fetchone()[0]
            == 0
        )
        assert (state_root / "campaign-binding.json").read_bytes() == root_before
    finally:
        wrong.close()


def test_existing_rejects_copied_registry_before_mutating_it(
    valid_manifest, tmp_path
):
    from src.evaluation.v4_campaign_runner import CampaignRunner

    state_root = tmp_path / "campaign"
    registry_path = tmp_path / "runs.sqlite"
    writer = CampaignRunner(
        valid_manifest,
        registry=RunRegistry(registry_path),
        graph_driver=FakeCampaignGraphDriver(waiting=True),
        output_root=state_root,
    )
    writer.start_pending_cases()
    binding = writer.attempt_ledger.require_campaign_binding(
        valid_manifest.campaign_id, valid_manifest.canonical_sha256
    )
    assert json.loads((state_root / "campaign-binding.json").read_text()) == (
        binding.to_json_dict()
    )
    writer.close()

    copied_path = tmp_path / "copied.sqlite"
    shutil.copy2(registry_path, copied_path)
    before = copied_path.read_bytes()
    with pytest.raises(ValueError, match="store identity"):
        CampaignRunner.existing(
            valid_manifest,
            output_root=state_root,
            registry_path=copied_path,
        )
    assert copied_path.read_bytes() == before


def test_existing_rejects_stale_registry_replacement_at_bound_path(
    valid_manifest, tmp_path
):
    from src.evaluation.v4_campaign_runner import CampaignRunner

    state_root = tmp_path / "campaign"
    registry_path = tmp_path / "runs.sqlite"
    writer = CampaignRunner(
        valid_manifest,
        registry=RunRegistry(registry_path),
        graph_driver=FakeCampaignGraphDriver(waiting=True),
        output_root=state_root,
    )
    writer.start_pending_cases()
    writer.close()
    stale_path = tmp_path / "stale.sqlite"
    shutil.copy2(registry_path, stale_path)
    os.replace(stale_path, registry_path)

    with pytest.raises(ValueError, match="store identity"):
        CampaignRunner.existing(
            valid_manifest,
            output_root=state_root,
            registry_path=registry_path,
        )


def test_existing_rejects_unrelated_campaign_registry_row(valid_manifest, tmp_path):
    from src.evaluation.v4_campaign_runner import CampaignRunner

    state_root = tmp_path / "campaign"
    registry_path = tmp_path / "runs.sqlite"
    writer = CampaignRunner(
        valid_manifest,
        registry=RunRegistry(registry_path),
        graph_driver=FakeCampaignGraphDriver(waiting=True),
        output_root=state_root,
    )
    writer.start_pending_cases()
    writer.close()
    registry = RunRegistry(registry_path)
    registry.create_run(
        f"g4-{valid_manifest.campaign_id}-unrelated",
        "unrelated",
        workflow_version="llm_scene_v4",
        run_mode="shadow",
    )
    registry.close()

    with pytest.raises(ValueError, match="exactly match"):
        CampaignRunner.existing(
            valid_manifest,
            output_root=state_root,
            registry_path=registry_path,
        )


def test_existing_refuses_to_fabricate_missing_campaign_state(valid_manifest, tmp_path):
    from src.evaluation.v4_campaign_runner import CampaignRunner

    with pytest.raises(ValueError, match="existing campaign state"):
        CampaignRunner.existing(
            valid_manifest,
            output_root=tmp_path / "missing-campaign",
            registry_path=tmp_path / "missing.sqlite",
        )


@pytest.mark.parametrize(
    ("registry_relative", "checkpoint_relative"),
    [
        (Path("data/xhs_memory.db"), Path("isolated/checkpoints.sqlite")),
        (Path("data/chroma/campaign.sqlite"), Path("isolated/checkpoints.sqlite")),
        (Path("data/agent_runs.sqlite"), Path("outputs/publish/campaign-checkpoint.sqlite")),
    ],
)
def test_production_rejects_forbidden_registry_or_checkpoint_before_live_construction(
    monkeypatch, valid_manifest, tmp_path, registry_relative, checkpoint_relative
):
    import src.evaluation.v4_campaign_runner as runner_module

    CampaignRunner = runner_module.CampaignRunner
    protected_root = tmp_path / "protected-repository"
    registry_path = (protected_root / registry_relative).absolute()
    checkpoint_path = (protected_root / checkpoint_relative).absolute()

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(
        CampaignRunner,
        "_repository_root",
        staticmethod(lambda: protected_root),
    )
    # Every mutating production constructor must remain unreachable: this test
    # exercises only path validation against an entirely temporary tree.
    monkeypatch.setattr(
        runner_module,
        "AttemptLedger",
        lambda *_args, **_kwargs: pytest.fail("forbidden state path reached AttemptLedger"),
    )
    monkeypatch.setattr(
        runner_module,
        "RunRegistry",
        lambda *_args, **_kwargs: pytest.fail("forbidden state path reached RunRegistry"),
    )
    monkeypatch.setattr(
        "src.visual_ai.factory.get_v4_visual_llm_gateway",
        lambda **_kwargs: pytest.fail("forbidden state path must fail before gateway construction"),
    )
    monkeypatch.setattr(
        "src.graph_v4.create_graph_v4",
        lambda **_kwargs: pytest.fail("forbidden state path must fail before graph construction"),
    )
    with pytest.raises(ValueError, match="forbidden production store"):
        CampaignRunner.production(
            valid_manifest,
            output_root=tmp_path / "campaign",
            registry_path=registry_path,
            checkpoint_path=checkpoint_path,
        )


@pytest.mark.parametrize(
    "forbidden_relative",
    ["outputs/publish/nested", "data/chroma/nested", "data/xhs_memory.db/nested"],
)
def test_production_rejects_forbidden_output_before_creating_state(
    monkeypatch, valid_manifest, tmp_path, forbidden_relative
):
    import src.evaluation.v4_campaign_runner as runner_module

    CampaignRunner = runner_module.CampaignRunner
    protected_root = tmp_path / "protected-repository"
    forbidden_root = (protected_root / forbidden_relative).absolute()

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(
        CampaignRunner,
        "_repository_root",
        staticmethod(lambda: protected_root),
    )
    monkeypatch.setattr(
        runner_module,
        "AttemptLedger",
        lambda *_args, **_kwargs: pytest.fail("forbidden output path reached AttemptLedger"),
    )
    monkeypatch.setattr(
        runner_module,
        "RunRegistry",
        lambda *_args, **_kwargs: pytest.fail("forbidden output path reached RunRegistry"),
    )
    monkeypatch.setattr(
        "src.visual_ai.factory.get_v4_visual_llm_gateway",
        lambda **_kwargs: pytest.fail("forbidden output path reached gateway construction"),
    )
    monkeypatch.setattr(
        "src.graph_v4.create_graph_v4",
        lambda **_kwargs: pytest.fail("forbidden output path reached graph construction"),
    )
    registry_path = tmp_path / "runs.sqlite"
    with pytest.raises(ValueError, match="forbidden"):
        CampaignRunner.production(
            valid_manifest, output_root=forbidden_root, registry_path=registry_path,
            checkpoint_path=tmp_path / "checkpoints.sqlite",
        )
    assert not registry_path.exists()


def test_runner_rejects_changed_manifest_at_an_existing_campaign_root(valid_manifest, tmp_path):
    from src.evaluation.v4_campaign_runner import CampaignRunner
    from src.evaluation.v4_campaign import CampaignManifestV4

    root = tmp_path / "campaign"
    registry = RunRegistry(tmp_path / "runs.sqlite")
    CampaignRunner(valid_manifest, registry=registry, graph_driver=FakeCampaignGraphDriver(waiting=True), output_root=root).start_pending_cases()
    changed = CampaignManifestV4.create({
        **valid_manifest.model_dump(mode="python", exclude={"canonical_sha256"}),
        "campaign_id": "another-campaign",
    })
    with pytest.raises(ValueError, match="binding"):
        CampaignRunner(changed, registry=registry, graph_driver=FakeCampaignGraphDriver(waiting=True), output_root=root).start_pending_cases()


def test_driver_rejects_a_preexisting_checkpoint_before_start():
    from src.evaluation.v4_campaign_runner import LangGraphCampaignDriver

    class Graph:
        def get_state(self, _config):
            return SimpleNamespace(values={"workflow_version": "llm_scene_v3"}, next=())

        def invoke(self, *_args, **_kwargs):
            pytest.fail("must not invoke a preexisting checkpoint")

    run = SimpleNamespace(thread_id="g4-campaign-case", workflow_version="llm_scene_v4", run_mode="shadow")
    with pytest.raises(ValueError, match="checkpoint"):
        LangGraphCampaignDriver(Graph()).start(run, {"run_id": run.thread_id})


def _write_shadow_bundle(root: Path, *, run_id: str, candidate_id: str, source_run_id: str) -> Path:
    from src.schemas.v4.publishing import ShadowManifestV4

    root.mkdir(parents=True)
    page = b"shadow-page"
    contact = b"shadow-contact"
    (root / "pages").mkdir()
    (root / "pages" / "01-page-1.png").write_bytes(page)
    (root / "contact-sheet.png").write_bytes(contact)
    manifest = ShadowManifestV4.create(
        run_id=run_id, candidate_id=candidate_id, revision_id="revision-1", source_run_id=source_run_id,
        contract_sha256={"content_atom_set.json": "a" * 64},
        page_sha256={
            "pages/01-page-1.png": _sha256(page),
            "contact-sheet.png": _sha256(contact),
        }, page_count=1,
    )
    (root / "shadow-manifest.json").write_text(
        json.dumps(manifest.model_dump(mode="json")), encoding="utf-8"
    )
    return root


def _terminal_runner(valid_manifest, tmp_path):
    from src.evaluation.v4_campaign_runner import CampaignRunner, _CaseRecord
    from src.visual_runtime.attempt_ledger import AttemptLedger

    database = tmp_path / "runs.sqlite"
    registry = RunRegistry(database)
    ledger = AttemptLedger(database)
    runner = CampaignRunner(valid_manifest, registry=registry, graph_driver=object(), output_root=tmp_path / "campaign", attempt_ledger=ledger)
    runner._ensure_campaign_binding()
    for case in valid_manifest.cases:
        run_id = runner.thread_id(case)
        registry.create_run(
            run_id,
            case.case_id,
            workflow_version="llm_scene_v4",
            run_mode="shadow",
            execution_state="COMPLETED",
            domain=case.domain,
            subdomain=case.subdomain,
        )
        bundle = _write_shadow_bundle(tmp_path / "shadows" / case.case_id, run_id=run_id, candidate_id="candidate-1", source_run_id=case.case_id)
        runner.case_store.append(_CaseRecord(case.case_id, run_id, "candidate-1", "COMPLETED", str(bundle)))
    return runner, ledger


def test_collect_evidence_uses_the_terminal_projection_for_open_attempts(valid_manifest, tmp_path):
    from src.schemas.v4.runtime import AttemptStarted, canonical_json

    runner, ledger = _terminal_runner(valid_manifest, tmp_path)
    first = valid_manifest.cases[0]
    started = ledger.start(AttemptStarted(
        run_id=runner.thread_id(first), workflow_version="llm_scene_v4", run_mode="shadow",
        candidate_id="candidate-1", revision_id="revision-1", parent_revision_id=None,
        node="visual_critic", page_ids=("page-1",), operation_kind="critic", attempt_number=1,
        request_fingerprint="b" * 64, started_at=datetime(2026, 9, 5, tzinfo=UTC),
        deadline_at=datetime(2026, 9, 5, 0, 1, tzinfo=UTC),
    ))

    evidence = runner.collect_evidence()

    attempt = evidence.cases[0].attempts[0]
    assert attempt.attempt_id == started.attempt_id
    assert attempt.projection_sha256 == _sha256(canonical_json(ledger.projection(started.attempt_id).model_dump(mode="json")).encode())
    ledger.close()


@pytest.mark.parametrize("target", ["contact-sheet.png", "shadow-manifest.json"])
def test_collect_evidence_rejects_tampered_terminal_shadow_files(valid_manifest, tmp_path, target):
    runner, ledger = _terminal_runner(valid_manifest, tmp_path)
    record = runner.case_store.latest()[valid_manifest.cases[0].case_id]
    Path(record.shadow_bundle_path, target).write_bytes(b"tampered")

    with pytest.raises(Exception):
        runner.collect_evidence()
    ledger.close()


def test_runner_rejects_visible_copy_edit_before_resuming_graph(valid_manifest, tmp_path):
    from src.evaluation.v4_campaign_runner import CampaignRunner, _CaseRecord

    class Driver:
        def resume(self, *_args, **_kwargs):
            pytest.fail("campaign graph must not resume a visible-copy edit")

    registry = RunRegistry(tmp_path / "runs.sqlite")
    runner = CampaignRunner(valid_manifest, registry=registry, graph_driver=Driver(), output_root=tmp_path / "campaign")
    case = valid_manifest.cases[0]
    run = registry.create_run(
        runner.thread_id(case), workflow_version="llm_scene_v4", run_mode="shadow", execution_state="WAITING_HUMAN"
    )
    runner.case_store.append(_CaseRecord(case.case_id, run.thread_id, "candidate-1", "WAITING_HUMAN"))

    with pytest.raises(ValueError, match="campaign review action"):
        runner.resume_case(case.case_id, {"action": "VISIBLE_COPY_EDIT"})


def test_runner_records_then_reraises_process_control_exception(valid_manifest, tmp_path):
    from src.evaluation.v4_campaign_runner import CampaignRunner

    class Driver:
        def start(self, *_args):
            raise KeyboardInterrupt("stop")

    runner = CampaignRunner(
        valid_manifest, registry=RunRegistry(tmp_path / "runs.sqlite"), graph_driver=Driver(), output_root=tmp_path / "campaign"
    )
    with pytest.raises(KeyboardInterrupt):
        runner.start_pending_cases()
    records = runner.case_store.latest()
    assert records["case-01"].status == "FAILED_FATAL"
    assert set(records) == {"case-01"}


@pytest.mark.filterwarnings("ignore:Pydantic serializer warnings:UserWarning")
def test_runner_real_sqlite_driver_waits_then_terminates_as_shadow(monkeypatch, valid_manifest, tmp_path):
    """The runner itself crosses a real SQLite Human Review checkpoint hop."""

    from langgraph.checkpoint.sqlite import SqliteSaver

    from src.checkpoint_serde import checkpoint_serializer
    from src.evaluation.v4_campaign_runner import CampaignRunner, LangGraphCampaignDriver
    from src.graph_v4 import create_graph_v4
    from tests.integration.v4_harness import V4Harness

    thread_id = f"g4-{valid_manifest.campaign_id}-case-01"
    harness = V4Harness(
        monkeypatch, tmp_path, thread_id=thread_id, candidate_id="candidate-1"
    )
    harness._install_stubs(critic_passes=True)
    connection = sqlite3.connect(tmp_path / "checkpoints.sqlite", check_same_thread=False)
    saver = SqliteSaver(connection, serde=checkpoint_serializer())
    saver.setup()
    # This graph crosses visual nodes below; an injected inert gateway prevents
    # the lazy default factory from constructing a real data/agent_runs ledger.
    graph = create_graph_v4(checkpointer=saver, gateway=object())
    monkeypatch.setattr(
        "src.graph_v4.build_campaign_initial_state",
        lambda case, *, thread_id: {
            **harness.initial_state("shadow"),
            "run_id": thread_id,
            "workflow_version": "llm_scene_v4",
            "source_run_id": case.case_id,
            "candidate_id": "candidate-1",
        },
    )

    real = LangGraphCampaignDriver(graph)

    class Driver:
        def start(self, run, initial_state):
            return real.start(run, initial_state) if initial_state["source_run_id"] == "case-01" else {"status": "WAITING_HUMAN"}

        def resume(self, run, intent, *, candidate_id):
            return real.resume(run, intent, candidate_id=candidate_id)

    runner = CampaignRunner(
        valid_manifest, registry=RunRegistry(tmp_path / "runs.sqlite"), graph_driver=Driver(), output_root=tmp_path / "campaign"
    )
    progress = runner.start_pending_cases()
    assert progress.waiting_human == 10, runner.registry.get_by_thread_id(thread_id)
    assert graph.get_state(harness.config()).next == ("human_review",)
    assert runner.resume_case("case-01", {"action": "APPROVE"}).completed == 1
    values = graph.get_state(harness.config()).values
    assert graph.get_state(harness.config()).next == ()
    assert values["current_node"] == "SHADOW_ARTIFACT_WRITER"
    assert Path(values["shadow_bundle_path"]).is_dir()
    connection.close()
