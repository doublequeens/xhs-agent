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
from src.visual_ai.protocols import InvocationPolicy
from src.visual_runtime.attempt_ledger import (
    AttemptLedger,
    AttemptLedgerError,
    CampaignLedgerBinding,
)


_TERMINAL = frozenset({"COMPLETED", "FAILED_FATAL", "INTERRUPTED_EXHAUSTED"})
_CAMPAIGN_REVIEW_ACTIONS = frozenset({"APPROVE", "AESTHETIC_OVERRIDE"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def validate_campaign_artifact_path(path: Path, *, label: str) -> Path:
    """Resolve a campaign path without permitting protected roots or symlinks."""

    unresolved = Path(os.path.abspath(os.fspath(path)))
    try:
        for component in (*reversed(unresolved.parents), unresolved):
            try:
                info = component.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode):
                raise ValueError(f"{label} cannot traverse a symlink")
            if component != unresolved and not stat.S_ISDIR(info.st_mode):
                raise ValueError(f"{label} has a non-directory parent")
        resolved = unresolved.resolve(strict=False)
        repository_root = CampaignRunner._repository_root().resolve(strict=False)
        forbidden_roots = tuple(
            (repository_root / relative).resolve(strict=False)
            for relative in (
                "outputs/publish",
                "data/chroma",
                "data/xhs_memory.db",
            )
        )
    except (OSError, RuntimeError) as error:
        raise ValueError(f"{label} is unresolvable") from error
    if any(
        resolved == forbidden or resolved.is_relative_to(forbidden)
        for forbidden in forbidden_roots
    ):
        raise ValueError(f"{label} is a forbidden production store or descendant")
    return resolved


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
        self.binding_path = self.root / "campaign-binding.json"

    def bind(
        self,
        manifest: CampaignManifestV4,
        ledger_binding: CampaignLedgerBinding,
        *,
        create: bool,
    ) -> None:
        """Bind this output root to one immutable campaign before any case use."""

        binding = ledger_binding.to_json_dict()
        if (
            binding["campaign_id"] != manifest.campaign_id
            or binding["campaign_manifest_sha256"] != manifest.canonical_sha256
        ):
            raise ValueError("campaign ledger binding differs from the requested manifest")
        if self.binding_path.exists():
            try:
                existing = json.loads(self.binding_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                raise ValueError("campaign binding is unreadable") from error
            if existing != binding:
                raise ValueError("campaign binding differs from the exact execution ledger")
            return
        if not create or self.path.exists():
            raise ValueError("campaign binding is missing from existing campaign state")
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            with self.binding_path.open("x", encoding="utf-8") as stream:
                json.dump(binding, stream, ensure_ascii=False, sort_keys=True)
        except FileExistsError:
            self.bind(manifest, ledger_binding, create=False)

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
        existing = self.graph.get_state(self._config(run))
        if existing.values or existing.next:
            raise ValueError("campaign checkpoint already exists for this thread")
        self.graph.invoke(dict(initial_state), self._config(run))
        return self._outcome(run)

    def resume(
        self, run: AgentRun, intent: Mapping[str, Any], *, candidate_id: str
    ) -> Mapping[str, Any]:
        if run.workflow_version != "llm_scene_v4" or run.run_mode != "shadow":
            raise ValueError("campaign resume requires an exact v4 shadow registry run")
        snapshot = self.graph.get_state(self._config(run))
        values = dict(snapshot.values)
        if (
            tuple(snapshot.next) != ("human_review",)
            or values.get("workflow_version") != "llm_scene_v4"
            or values.get("run_id") != run.thread_id
            or values.get("candidate_id") != candidate_id
            or values.get("run_mode") != "shadow"
        ):
            raise ValueError("campaign resume checkpoint identity or waiting interrupt is invalid")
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
        self.attempt_ledger = attempt_ledger or AttemptLedger(
            registry.path, result_root=self.output_root / "attempt-results"
        )
        self._validate_shared_store()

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

        manifest.validate_integrity()
        root = cls._validated_output_root(output_root)
        registry_path = cls._validated_campaign_state_path(
            registry_path, label="campaign registry path"
        )
        checkpoint_path = cls._validated_campaign_state_path(
            checkpoint_path, label="campaign checkpoint path"
        )
        if not os.environ.get("GEMINI_API_KEY"):
            raise ValueError("GEMINI_API_KEY is required before starting a G4 campaign")
        from src.graph_v4 import create_graph_v4
        from src.visual_ai.factory import get_v4_visual_llm_gateway

        ledger = AttemptLedger(registry_path, result_root=root / "attempt-results")
        gateway = get_v4_visual_llm_gateway(
            ledger=ledger,
            default_policy=InvocationPolicy(deadline_seconds=60.0, max_attempts=3),
        )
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

    @classmethod
    def existing(
        cls,
        manifest: CampaignManifestV4,
        *,
        output_root: Path,
        registry_path: Path = Path("data/agent_runs.sqlite"),
    ) -> "CampaignRunner":
        """Reopen durable campaign evidence without a graph, gateway, or secret."""

        manifest.validate_integrity()
        root = cls._validated_output_root(output_root)
        registry_path = cls._validated_campaign_state_path(
            registry_path, label="campaign registry path"
        )
        try:
            root_info = root.lstat()
            registry_info = registry_path.lstat()
            binding_info = (root / "campaign-binding.json").lstat()
            events_info = (root / "case-events.jsonl").lstat()
        except OSError as error:
            raise ValueError("existing campaign state is incomplete") from error
        if (
            stat.S_ISLNK(root_info.st_mode)
            or not stat.S_ISDIR(root_info.st_mode)
            or stat.S_ISLNK(registry_info.st_mode)
            or not stat.S_ISREG(registry_info.st_mode)
            or stat.S_ISLNK(binding_info.st_mode)
            or not stat.S_ISREG(binding_info.st_mode)
            or stat.S_ISLNK(events_info.st_mode)
            or not stat.S_ISREG(events_info.st_mode)
        ):
            raise ValueError("existing campaign state must use real files and directories")
        case_store = _CampaignCaseStore(root)
        try:
            inspected_binding = AttemptLedger.inspect_campaign_binding(
                registry_path, manifest.campaign_id, manifest.canonical_sha256
            )
            case_store.bind(manifest, inspected_binding, create=False)
        except AttemptLedgerError as error:
            raise ValueError(str(error)) from error
        registry = RunRegistry(registry_path)
        try:
            ledger = AttemptLedger(registry_path, result_root=root / "attempt-results")
            runner = cls(
                manifest,
                registry=registry,
                graph_driver=None,
                output_root=root,
                attempt_ledger=ledger,
            )
            runner._require_campaign_binding()
            if not runner.case_store.latest():
                raise ValueError("existing campaign state contains no case evidence")
            runner._validate_registry_cases(require_complete=True)
            return runner
        except BaseException:
            registry.close()
            if "ledger" in locals():
                ledger.close()
            raise

    def close(self) -> None:
        """Close the independent registry and ledger handles opened by a runner."""

        errors: list[BaseException] = []
        if self.attempt_ledger is not None:
            try:
                self.attempt_ledger.close()
            except BaseException as error:
                errors.append(error)
        try:
            self.registry.close()
        except BaseException as error:
            errors.append(error)
        if errors:
            primary = RuntimeError("campaign runner resources did not close cleanly")
            for error in errors:
                primary.add_note(str(error))
            raise primary

    @staticmethod
    def _validated_output_root(output_root: Path) -> Path:
        return CampaignRunner._validated_campaign_state_path(
            output_root, label="campaign output root"
        )

    @staticmethod
    def _validated_campaign_state_path(path: Path, *, label: str) -> Path:
        return validate_campaign_artifact_path(path, label=label)

    @staticmethod
    def _repository_root() -> Path:
        """Return the checked-out repository root used for protected-state guards."""

        return Path(__file__).resolve().parents[2]

    @staticmethod
    def _local_store_identity(path: Path) -> tuple[str, int, int]:
        try:
            resolved = Path(path).resolve(strict=True)
            info = resolved.stat()
        except (OSError, RuntimeError) as error:
            raise ValueError("campaign registry/ledger store identity is unavailable") from error
        return str(resolved), int(info.st_dev), int(info.st_ino)

    def _validate_shared_store(self) -> None:
        registry_identity = self._local_store_identity(self.registry.path)
        ledger_identity = self._local_store_identity(self.attempt_ledger.path)
        if registry_identity != ledger_identity:
            raise ValueError("campaign registry and AttemptLedger must use the same SQLite store")

    def _ensure_campaign_binding(self) -> CampaignLedgerBinding:
        """Create a binding only for a genuinely new output root."""

        self._validate_shared_store()
        existing_output = self.case_store.binding_path.exists() or self.case_store.path.exists()
        try:
            if existing_output:
                binding = self.attempt_ledger.require_campaign_binding(
                    self.manifest.campaign_id, self.manifest.canonical_sha256
                )
                self.case_store.bind(self.manifest, binding, create=False)
            else:
                binding = self.attempt_ledger.bind_campaign(
                    self.manifest.campaign_id, self.manifest.canonical_sha256
                )
                self.case_store.bind(self.manifest, binding, create=True)
        except AttemptLedgerError as error:
            raise ValueError(str(error)) from error
        return binding

    def _require_campaign_binding(self) -> CampaignLedgerBinding:
        self._validate_shared_store()
        try:
            binding = self.attempt_ledger.require_campaign_binding(
                self.manifest.campaign_id, self.manifest.canonical_sha256
            )
        except AttemptLedgerError as error:
            raise ValueError(str(error)) from error
        self.case_store.bind(self.manifest, binding, create=False)
        return binding

    def _validate_registry_cases(self, *, require_complete: bool) -> None:
        """Require exact v4/shadow registry rows for recorded campaign cases."""

        latest = self.case_store.latest()
        expected_by_thread = {
            self.thread_id(case): case for case in self.manifest.cases
        }
        prefix = f"g4-{self.manifest.campaign_id}-"
        campaign_rows = {
            run.thread_id: run
            for run in self.registry.list_recent(None)
            if run.thread_id.startswith(prefix)
        }
        recorded_threads = {record.run_id for record in latest.values()}
        if set(campaign_rows) != recorded_threads:
            raise ValueError("campaign registry rows must exactly match recorded cases")
        if require_complete and recorded_threads != set(expected_by_thread):
            raise ValueError("campaign registry rows must exactly match manifest cases")
        if not recorded_threads.issubset(expected_by_thread):
            raise ValueError("campaign registry contains an unrelated campaign case")
        cases_by_id = {case.case_id: case for case in self.manifest.cases}
        for case_id, record in latest.items():
            case = cases_by_id.get(case_id)
            run = campaign_rows.get(record.run_id)
            if (
                case is None
                or run is None
                or record.run_id != self.thread_id(case)
                or record.candidate_id != "candidate-1"
                or run.workflow_version != "llm_scene_v4"
                or run.run_mode != "shadow"
                or run.focus_keyword != case.case_id
                or run.domain != case.domain
                or run.subdomain != case.subdomain
                or run.execution_state != record.status
            ):
                raise ValueError(
                    f"campaign case {case_id} registry identity does not match exact v4/shadow evidence"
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
        candidate_id = values.get("candidate_id", "candidate-1")
        if candidate_id != "candidate-1":
            raise ValueError("campaign graph returned a non-canonical candidate identity")
        if status == "WAITING_HUMAN":
            self.registry.update_run(run.thread_id, execution_state="WAITING_HUMAN", last_node="human_review")
        elif status == "COMPLETED":
            self.registry.update_run(run.thread_id, execution_state="COMPLETED", last_node="shadow_artifact_writer")
        else:
            self.registry.update_run(run.thread_id, execution_state="RUNNING")
        bundle = values.get("shadow_bundle_path")
        self.case_store.append(_CaseRecord(
            case.case_id, run.thread_id, candidate_id, status,
            None if bundle is None else str(bundle),
        ))

    def start_pending_cases(self) -> CampaignProgressV4:
        self.manifest.validate_integrity()
        self._ensure_campaign_binding()
        self._validate_registry_cases(require_complete=False)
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
                if not isinstance(error, Exception):
                    raise
        self._validate_registry_cases(require_complete=True)
        return self.progress()

    def resume_case(self, case_id: str, intent: Mapping[str, Any]) -> CampaignProgressV4:
        """Resume precisely one waiting case through the real Human Review node.

        This intentionally does not call the graph-free review-submit CLI: that
        CLI already appends a terminal record, while the graph node is the only
        boundary that may append it and route the state patch in one operation.
        """

        if not isinstance(intent, Mapping) or intent.get("action") not in _CAMPAIGN_REVIEW_ACTIONS:
            raise ValueError("campaign review action must be APPROVE or AESTHETIC_OVERRIDE")
        self.manifest.validate_integrity()
        self._require_campaign_binding()
        self._validate_registry_cases(require_complete=True)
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
            self._record_outcome(
                cases[case_id], run,
                self.graph_driver.resume(run, intent, candidate_id=record.candidate_id),
            )
        except BaseException as error:
            self.registry.update_run(run.thread_id, execution_state="FAILED_FATAL", error_summary=f"{type(error).__name__}: {error}")
            self.case_store.append(_CaseRecord(case_id, run.thread_id, record.candidate_id, "FAILED_FATAL", error=f"{type(error).__name__}: {error}"))
            if not isinstance(error, Exception):
                raise
        return self.progress()

    def progress(self) -> CampaignProgressV4:
        self._require_campaign_binding()
        self._validate_registry_cases(require_complete=False)
        latest = self.case_store.latest().values()
        return CampaignProgressV4(
            campaign_id=self.manifest.campaign_id,
            started=sum(record.status == "RUNNING" for record in latest),
            waiting_human=sum(record.status == "WAITING_HUMAN" for record in latest),
            completed=sum(record.status == "COMPLETED" for record in latest),
            failed=sum(record.status in _TERMINAL - {"COMPLETED"} for record in latest),
        )

    def shadow_bundle_for_case(self, case_id: str) -> Path:
        """Return one completed, manifest-bound shadow bundle for comparison only."""

        self.manifest.validate_integrity()
        self._require_campaign_binding()
        self._validate_registry_cases(require_complete=True)
        if case_id not in {case.case_id for case in self.manifest.cases}:
            raise ValueError("campaign case_id is not in the frozen manifest")
        record = self.case_store.latest().get(case_id)
        if record is None or record.status != "COMPLETED" or not record.shadow_bundle_path:
            raise ValueError("campaign case has no completed shadow bundle")
        bundle = Path(record.shadow_bundle_path)
        # This is a read-only accessor, but it must not hand Task 9 an unsafe
        # path that was not still anchored by a valid ShadowManifest.
        try:
            ShadowManifestV4.model_validate_json(
                self._read_regular_file(bundle, "shadow-manifest.json")
            )
        except Exception as error:
            raise ValueError("campaign shadow bundle manifest is invalid") from error
        return bundle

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
        self._require_campaign_binding()
        self._validate_registry_cases(require_complete=True)
        latest = self.case_store.latest()
        cases: list[dict[str, Any]] = []
        for case in self.manifest.cases:
            record = latest.get(case.case_id)
            if record is None or record.status != "COMPLETED" or not record.shadow_bundle_path:
                raise ValueError("campaign evidence requires every case to have a terminal shadow bundle")
            bundle = Path(record.shadow_bundle_path)
            try:
                raw_manifest = self._read_regular_file(bundle, "shadow-manifest.json")
                shadow = ShadowManifestV4.model_validate_json(raw_manifest)
            except Exception as error:
                raise ValueError("shadow manifest is invalid") from error
            if shadow.run_id != record.run_id or shadow.candidate_id != record.candidate_id or shadow.source_run_id != case.case_id:
                raise ValueError("shadow manifest identity does not match its recorded campaign case")
            page_items = [(name, digest) for name, digest in shadow.page_sha256.items() if name.startswith("pages/")]
            if shadow.page_count != len(page_items) or not page_items:
                raise ValueError("shadow manifest page_count does not match its rendered pages")
            contact_sha256 = shadow.page_sha256.get("contact-sheet.png")
            if contact_sha256 is None:
                raise ValueError("shadow manifest does not bind its contact sheet")
            self._read_hashed_file(bundle, "contact-sheet.png", contact_sha256)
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
