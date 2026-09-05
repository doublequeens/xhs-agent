"""Credential-backed, append-only execution of the G4 v4 shadow corpus.

The runner deliberately has no production publish or memory surface.  It
starts only the visual-only v4 entry point, records an append-only local case
history, and derives later Gate evidence from the same durable attempt ledger
that the injected gateway used at runtime.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from langgraph.types import Command

from src.evaluation.v4_campaign import (
    AttemptEvidenceV4,
    BaselinePageV4,
    CampaignCaseEvidenceV4,
    CampaignCaseV4,
    CampaignEvidenceV4,
    CampaignManifestV4,
)
from src.run_registry import AgentRun, RunRegistry
from src.schemas.v4.publishing import ShadowManifestV4
from src.schemas.v4.runtime import AttemptStarted, canonical_json
from src.visual_runtime.attempt_ledger import AttemptLedger


_TERMINAL = frozenset({"COMPLETED", "FAILED_FATAL", "INTERRUPTED_EXHAUSTED"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class CampaignProgressV4:
    campaign_id: str
    started: int
    waiting_human: int
    completed: int
    failed: int

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)


@dataclass(frozen=True, slots=True)
class _CaseRecord:
    case_id: str
    run_id: str
    candidate_id: str
    status: str
    shadow_bundle_path: str | None = None
    error: str | None = None


class _CampaignCaseStore:
    """Append-only case transitions; a rerun can never erase campaign evidence."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.path = self.root / "case-events.jsonl"

    def latest(self) -> dict[str, _CaseRecord]:
        if not self.path.exists():
            return {}
        records: dict[str, _CaseRecord] = {}
        for line in self.path.read_text(encoding="utf-8").splitlines():
            raw = json.loads(line)
            record = _CaseRecord(
                case_id=raw["case_id"], run_id=raw["run_id"], candidate_id=raw["candidate_id"],
                status=raw["status"], shadow_bundle_path=raw.get("shadow_bundle_path"),
                error=raw.get("error"),
            )
            records[record.case_id] = record
        return records

    def append(self, record: _CaseRecord) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = {**asdict(record), "recorded_at": _utc_now()}
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")


class LangGraphCampaignDriver:
    """Small adapter around the real compiled graph, including Command resume."""

    def __init__(self, graph: Any) -> None:
        self.graph = graph

    @staticmethod
    def _config(run: AgentRun) -> dict[str, Any]:
        return {"configurable": {"thread_id": run.thread_id}, "recursion_limit": 240}

    def _outcome(self, run: AgentRun) -> Mapping[str, Any]:
        snapshot = self.graph.get_state(self._config(run))
        values = dict(snapshot.values)
        if "human_review" in tuple(snapshot.next):
            return {"status": "WAITING_HUMAN", "values": values}
        if not snapshot.next and values.get("shadow_bundle_path"):
            return {"status": "COMPLETED", "values": values}
        return {"status": "RUNNING", "values": values}

    def start(self, run: AgentRun, initial_state: Mapping[str, Any]) -> Mapping[str, Any]:
        self.graph.invoke(dict(initial_state), self._config(run))
        return self._outcome(run)

    def resume(self, run: AgentRun, intent: Mapping[str, Any]) -> Mapping[str, Any]:
        self.graph.invoke(Command(resume={"intent": dict(intent)}), self._config(run))
        return self._outcome(run)


class CampaignRunner:
    """Run a frozen G4 manifest through v4 shadow execution exactly once/case."""

    def __init__(
        self,
        manifest: CampaignManifestV4,
        *,
        registry: RunRegistry,
        graph_driver: Any,
        output_root: Path,
        attempt_ledger: AttemptLedger | None = None,
    ) -> None:
        self.manifest = manifest
        self.registry = registry
        self.graph_driver = graph_driver
        self.output_root = Path(output_root)
        self.case_store = _CampaignCaseStore(self.output_root)
        self.attempt_ledger = attempt_ledger

    @classmethod
    def production(
        cls,
        manifest: CampaignManifestV4,
        *,
        output_root: Path,
        registry_path: Path = Path("data/agent_runs.sqlite"),
        checkpoint_path: Path = Path("checkpoints.sqlite"),
    ) -> "CampaignRunner":
        """Build the real v4-only runner after validating the required secret."""

        if not os.environ.get("GEMINI_API_KEY"):
            raise ValueError("GEMINI_API_KEY is required before starting a G4 campaign")
        from src.graph_v4 import create_graph_v4
        from src.visual_ai.factory import get_v4_visual_llm_gateway

        root = Path(output_root)
        ledger = AttemptLedger(registry_path, result_root=root / "attempt-results")
        gateway = get_v4_visual_llm_gateway(ledger=ledger)
        graph = create_graph_v4(
            checkpoint_path=checkpoint_path,
            entry_point="content_atomizer",
            gateway=gateway,
            shadow_root=root / "shadow",
        )
        return cls(
            manifest,
            registry=RunRegistry(registry_path),
            graph_driver=LangGraphCampaignDriver(graph),
            output_root=root,
            attempt_ledger=ledger,
        )

    def thread_id(self, case: CampaignCaseV4) -> str:
        return f"g4-{self.manifest.campaign_id}-{case.case_id}"

    @staticmethod
    def _outcome(value: Any) -> tuple[str, Mapping[str, Any]]:
        if isinstance(value, Mapping):
            status = value.get("status")
            if status in {"RUNNING", "WAITING_HUMAN", "COMPLETED"}:
                values = value.get("values", {})
                return status, values if isinstance(values, Mapping) else {}
        raise ValueError("campaign graph driver returned no recognized state")

    def _record_outcome(self, case: CampaignCaseV4, run: AgentRun, outcome: Any) -> None:
        status, values = self._outcome(outcome)
        if status == "WAITING_HUMAN":
            self.registry.update_run(run.thread_id, execution_state="WAITING_HUMAN", last_node="human_review")
        elif status == "COMPLETED":
            self.registry.update_run(run.thread_id, execution_state="COMPLETED", last_node="shadow_artifact_writer")
        else:
            self.registry.update_run(run.thread_id, execution_state="RUNNING")
        bundle = values.get("shadow_bundle_path")
        self.case_store.append(_CaseRecord(
            case.case_id, run.thread_id, str(values.get("candidate_id", "candidate-1")), status,
            None if bundle is None else str(bundle),
        ))

    def start_pending_cases(self) -> CampaignProgressV4:
        self.manifest.validate_integrity()
        latest = self.case_store.latest()
        for case in self.manifest.cases:
            # A candidate identity is immutable campaign evidence.  A rerun must
            # never silently replace a waiting/failed/completed case.
            if case.case_id in latest:
                continue
            thread_id = self.thread_id(case)
            if self.registry.get_by_thread_id(thread_id) is not None:
                raise ValueError(f"campaign case {case.case_id} has a registry row without append-only evidence")
            run = self.registry.create_run(
                thread_id, case.case_id, workflow_version="llm_scene_v4", run_mode="shadow",
                execution_state="RUNNING", domain=case.domain, subdomain=case.subdomain,
            )
            from src.graph_v4 import build_campaign_initial_state

            try:
                outcome = self.graph_driver.start(run, build_campaign_initial_state(case, thread_id=run.thread_id))
                self._record_outcome(case, run, outcome)
            except BaseException as error:
                self.registry.update_run(run.thread_id, execution_state="FAILED_FATAL", error_summary=f"{type(error).__name__}: {error}")
                self.case_store.append(_CaseRecord(case.case_id, run.thread_id, "candidate-1", "FAILED_FATAL", error=f"{type(error).__name__}: {error}"))
        return self.progress()

    def resume_case(self, case_id: str, intent: Mapping[str, Any]) -> CampaignProgressV4:
        """Resume precisely one waiting case through the real Human Review node.

        This intentionally does not call the graph-free review-submit CLI: that
        CLI already appends a terminal record, while the graph node is the only
        boundary that may append it and route the state patch in one operation.
        """

        cases = {case.case_id: case for case in self.manifest.cases}
        if case_id not in cases:
            raise ValueError("campaign case_id is not in the frozen manifest")
        record = self.case_store.latest().get(case_id)
        if record is None or record.status != "WAITING_HUMAN":
            raise ValueError("campaign resume requires an exact WAITING_HUMAN case")
        run = self.registry.get_by_thread_id(record.run_id)
        if run is None or run.execution_state != "WAITING_HUMAN":
            raise ValueError("campaign resume requires a matching WAITING_HUMAN registry run")
        try:
            self._record_outcome(cases[case_id], run, self.graph_driver.resume(run, intent))
        except BaseException as error:
            self.registry.update_run(run.thread_id, execution_state="FAILED_FATAL", error_summary=f"{type(error).__name__}: {error}")
            self.case_store.append(_CaseRecord(case_id, run.thread_id, record.candidate_id, "FAILED_FATAL", error=f"{type(error).__name__}: {error}"))
        return self.progress()

    def progress(self) -> CampaignProgressV4:
        latest = self.case_store.latest().values()
        return CampaignProgressV4(
            campaign_id=self.manifest.campaign_id,
            started=sum(record.status == "RUNNING" for record in latest),
            waiting_human=sum(record.status == "WAITING_HUMAN" for record in latest),
            completed=sum(record.status == "COMPLETED" for record in latest),
            failed=sum(record.status in _TERMINAL - {"COMPLETED"} for record in latest),
        )

    @staticmethod
    def _read_regular_file(root: Path, relative: str) -> bytes:
        root_info = root.lstat()
        if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
            raise ValueError("shadow bundle root must be a real directory")
        path = PurePosixPath(relative)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("shadow manifest page path escapes its bundle")
        candidate = root
        for index, part in enumerate(path.parts):
            candidate = candidate / part
            try:
                info = candidate.lstat()
            except OSError as error:
                raise ValueError("shadow manifest page is missing") from error
            if stat.S_ISLNK(info.st_mode):
                raise ValueError("shadow manifest page path cannot traverse a symlink")
            if index < len(path.parts) - 1 and not stat.S_ISDIR(info.st_mode):
                raise ValueError("shadow manifest page path has a non-directory parent")
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("shadow manifest page must be a regular file")
        return candidate.read_bytes()

    @classmethod
    def _read_hashed_file(cls, root: Path, relative: str, expected: str) -> bytes:
        raw = cls._read_regular_file(root, relative)
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("shadow manifest page sha256 mismatch")
        return raw

    @staticmethod
    def _projection_sha256(ledger: AttemptLedger, attempt_id: str) -> str:
        return hashlib.sha256(canonical_json(ledger.projection(attempt_id).model_dump(mode="json")).encode("utf-8")).hexdigest()

    def collect_evidence(self) -> CampaignEvidenceV4:
        if self.attempt_ledger is None:
            raise ValueError("campaign evidence requires the same AttemptLedger used by the gateway")
        latest = self.case_store.latest()
        cases: list[dict[str, Any]] = []
        for case in self.manifest.cases:
            record = latest.get(case.case_id)
            if record is None or record.status != "COMPLETED" or not record.shadow_bundle_path:
                raise ValueError("campaign evidence requires every case to have a terminal shadow bundle")
            bundle = Path(record.shadow_bundle_path)
            raw_manifest = self._read_regular_file(bundle, "shadow-manifest.json")
            shadow = ShadowManifestV4.model_validate_json(raw_manifest)
            if shadow.run_id != record.run_id or shadow.candidate_id != record.candidate_id or shadow.source_run_id != case.case_id:
                raise ValueError("shadow manifest identity does not match its recorded campaign case")
            page_items = [(name, digest) for name, digest in shadow.page_sha256.items() if name.startswith("pages/")]
            if shadow.page_count != len(page_items) or not page_items:
                raise ValueError("shadow manifest page_count does not match its rendered pages")
            pages = []
            for name, digest in sorted(page_items):
                self._read_hashed_file(bundle, name, digest)
                stem = PurePosixPath(name).name
                try:
                    _sequence, page_id_with_ext = stem.split("-", 1)
                    page_id = page_id_with_ext.removesuffix(".png")
                except ValueError as error:
                    raise ValueError("shadow page filename lacks a v4 page identity") from error
                pages.append(BaselinePageV4.create({"page_id": page_id, "path": name, "sha256": digest}).model_dump(mode="json"))
            attempts = []
            for event in self.attempt_ledger.events():
                if isinstance(event, AttemptStarted) and event.run_id == record.run_id and event.candidate_id == record.candidate_id:
                    attempts.append(AttemptEvidenceV4.create({"attempt_id": event.attempt_id, "projection_sha256": self._projection_sha256(self.attempt_ledger, event.attempt_id)}).model_dump(mode="json"))
            cases.append({
                "case_id": case.case_id, "topic_fingerprint": case.topic_fingerprint,
                "run_id": record.run_id, "candidate_id": record.candidate_id,
                "v4_pages": pages, "attempts": attempts,
            })
        evidence = CampaignEvidenceV4.create({
            "campaign_id": self.manifest.campaign_id,
            "campaign_manifest_sha256": self.manifest.canonical_sha256,
            "cases": cases,
        })
        evidence.validate_integrity(self.manifest)
        return evidence


__all__ = ["CampaignProgressV4", "CampaignRunner", "LangGraphCampaignDriver"]
