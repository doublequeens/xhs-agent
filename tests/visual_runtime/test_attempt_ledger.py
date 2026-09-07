from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import src.visual_runtime.attempt_ledger as ledger_module
from src.schemas.v4.runtime import (
    AttemptFinished,
    AttemptProjection,
    AttemptReconciled,
    AttemptStarted,
    canonical_json,
)
from src.schemas.v4.revision import FailureFingerprintV4, RevisionEventV4
from src.run_registry import RunRegistry
from src.visual_runtime.attempt_ledger import AttemptLedger, AttemptLedgerError


UTC = timezone.utc


def make_attempt(
    *,
    candidate_id: str = "candidate-1",
    attempt_number: int = 1,
    request_fingerprint: str = "f" * 64,
) -> AttemptStarted:
    # Keep the fixture in the past relative to either local or UTC wall-clock
    # time; the ledger enforces terminal-event causality against this instant.
    started_at = datetime(2020, 8, 20, 1, 2, 3, 456789, tzinfo=UTC)
    return AttemptStarted(
        run_id="run-1",
        workflow_version="llm_scene_v4",
        run_mode="production",
        candidate_id=candidate_id,
        revision_id="revision-1",
        parent_revision_id=None,
        node="visual_director",
        page_ids=("page-1", "page-2"),
        operation_kind="structured_request",
        attempt_number=attempt_number,
        request_fingerprint=request_fingerprint,
        started_at=started_at,
        deadline_at=started_at + timedelta(seconds=90),
    )


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def legacy_payload(event: AttemptStarted | AttemptFinished | AttemptReconciled) -> str:
    return canonical_json(event.model_dump(mode="json", exclude={"sequence"}))


def create_legacy_ledger(
    database: Path,
    *,
    shape: str,
    rows: list[tuple[int, AttemptStarted | AttemptFinished | AttemptReconciled]],
) -> list[tuple[int, str, str]]:
    connection = sqlite3.connect(database)
    if shape == "four-column":
        connection.execute(
            """
            CREATE TABLE visual_attempt_events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                attempt_id TEXT NOT NULL,
                event_kind TEXT NOT NULL CHECK (
                    event_kind IN ('AttemptStarted', 'AttemptFinished', 'AttemptReconciled')
                ),
                payload_json TEXT NOT NULL
            )
            """
        )
    elif shape == "nullable-column":
        connection.execute(
            """
            CREATE TABLE visual_attempt_events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT CHECK (sequence > 0),
                attempt_id TEXT NOT NULL,
                event_kind TEXT NOT NULL CHECK (
                    event_kind IN ('AttemptStarted', 'AttemptFinished', 'AttemptReconciled')
                ),
                payload_json TEXT NOT NULL,
                run_id TEXT,
                candidate_id TEXT,
                request_fingerprint TEXT
            )
            """
        )
    else:
        raise AssertionError(f"unknown legacy shape: {shape}")

    starts = {
        event.attempt_id: event
        for _, event in rows
        if isinstance(event, AttemptStarted)
    }
    for sequence, event in rows:
        payload_json = legacy_payload(event)
        if shape == "four-column":
            connection.execute(
                "INSERT INTO visual_attempt_events "
                "(sequence, attempt_id, event_kind, payload_json) VALUES (?, ?, ?, ?)",
                (sequence, event.attempt_id, type(event).__name__, payload_json),
            )
        else:
            start = starts[event.attempt_id]
            identity_values = (
                (None, None, None)
                if shape == "nullable-column"
                else (start.run_id, start.candidate_id, start.request_fingerprint)
            )
            connection.execute(
                "INSERT INTO visual_attempt_events "
                "(sequence, attempt_id, event_kind, payload_json, run_id, candidate_id, "
                "request_fingerprint) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    sequence,
                    event.attempt_id,
                    type(event).__name__,
                    payload_json,
                    *identity_values,
                ),
            )
    connection.commit()
    snapshot = connection.execute(
        "SELECT sequence, event_kind, payload_json FROM visual_attempt_events ORDER BY sequence"
    ).fetchall()
    connection.close()
    return snapshot


def make_revision_event(
    ordinal: int,
    *,
    target_layer: str = "AESTHETIC",
    prior_revision_id: str | None = None,
) -> RevisionEventV4:
    fingerprint = FailureFingerprintV4.create(
        node="V4_VISUAL_CRITIC" if target_layer == "AESTHETIC" else "V4_RENDER_QA",
        page_id=f"page-{ordinal}",
        failure_code=(
            "AESTHETIC_REVIEW_FAILED"
            if target_layer == "AESTHETIC"
            else "RENDER_OVERFLOW"
        ),
        affected_fragment_ids=(),
        geometry_region=None,
    )
    return RevisionEventV4.create(
        candidate_id="candidate-1",
        revision_id=f"repair-{ordinal}",
        prior_revision_id=prior_revision_id,
        fingerprint=fingerprint,
        target_layer=target_layer,
        affected_pages=(fingerprint.page_id,),
        operation="REVIEW_AESTHETIC" if target_layer == "AESTHETIC" else "RERENDER",
    )


def test_campaign_binding_survives_same_store_reopen_and_rejects_a_copied_store(
    tmp_path: Path,
):
    database = tmp_path / "agent_runs.sqlite"
    ledger = AttemptLedger(database)
    binding = ledger.bind_campaign("campaign-1", "a" * 64)
    ledger.close()

    reopened = AttemptLedger(database)
    assert reopened.require_campaign_binding("campaign-1", "a" * 64) == binding
    reopened.close()

    copied = tmp_path / "copied.sqlite"
    shutil.copy2(database, copied)
    copied_ledger = AttemptLedger(copied)
    try:
        with pytest.raises(AttemptLedgerError, match="store identity"):
            copied_ledger.require_campaign_binding("campaign-1", "a" * 64)
    finally:
        copied_ledger.close()


def test_campaign_binding_rejects_stale_file_replacement_at_bound_path(tmp_path: Path):
    database = tmp_path / "agent_runs.sqlite"
    stale = tmp_path / "stale.sqlite"
    ledger = AttemptLedger(database)
    ledger.bind_campaign("campaign-1", "a" * 64)
    ledger.close()
    shutil.copy2(database, stale)

    # Replacing the path installs the stale copy's different local file
    # identity even though its campaign token and canonical path were copied.
    os.replace(stale, database)
    replaced = AttemptLedger(database)
    try:
        with pytest.raises(AttemptLedgerError, match="store identity"):
            replaced.require_campaign_binding("campaign-1", "a" * 64)
    finally:
        replaced.close()


def test_revision_event_recording_is_idempotent_but_rejects_divergent_replay(
    tmp_path: Path,
):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    first = make_revision_event(1)
    try:
        persisted = ledger.record_revision_event("run-1", first)
        replayed = ledger.record_revision_event("run-1", first)
        divergent = make_revision_event(1, target_layer="RENDER")

        assert replayed == persisted
        assert ledger.revision_events("run-1", "candidate-1") == (first,)
        with pytest.raises(AttemptLedgerError, match="divergent"):
            ledger.record_revision_event("run-1", divergent)
    finally:
        ledger.close()


def test_revision_events_require_complete_parent_linked_history(tmp_path: Path):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    try:
        ledger.record_revision_event("run-1", make_revision_event(1))
        with pytest.raises(AttemptLedgerError, match="parent"):
            ledger.record_revision_event(
                "run-1", make_revision_event(2, prior_revision_id="wrong-parent")
            )
        assert ledger.revision_events("run-1", "candidate-1") == (
            make_revision_event(1),
        )
    finally:
        ledger.close()


def test_revision_event_sequence_is_database_assigned(tmp_path: Path):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    event = make_revision_event(1)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="database-assigned"):
            ledger.connection.execute(
                "INSERT INTO visual_revision_events "
                "(sequence, run_id, candidate_id, revision_id, prior_revision_id, "
                "target_layer, canonical_sha256, payload_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    100,
                    "run-1",
                    event.candidate_id,
                    event.revision_id,
                    event.prior_revision_id,
                    event.target_layer,
                    event.canonical_sha256,
                    canonical_json(event.model_dump(mode="json")),
                ),
            )
    finally:
        ledger.close()


def test_attempt_events_are_append_only(tmp_path: Path):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    try:
        started = ledger.start(make_attempt())
        finished = ledger.finish(started.attempt_id, status="SUCCESS")

        assert [type(event).__name__ for event in ledger.events(started.attempt_id)] == [
            "AttemptStarted",
            "AttemptFinished",
        ]
        assert finished.status == "SUCCESS"
        assert started.sequence is not None
        assert finished.sequence is not None
        assert started.sequence < finished.sequence
    finally:
        ledger.close()


def test_start_generates_unique_collision_resistant_ids_and_keeps_identity(tmp_path: Path):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    try:
        first = ledger.start(make_attempt())
        second = ledger.start(make_attempt(attempt_number=2))

        assert first.attempt_id
        assert first.attempt_id != second.attempt_id
        assert first.run_id == "run-1"
        assert first.page_ids == ("page-1", "page-2")
        assert first.workflow_version == "llm_scene_v4"
    finally:
        ledger.close()


def test_open_attempt_is_reconciled_and_consumes_budget_once(tmp_path: Path):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    try:
        started = ledger.start(make_attempt())

        first = ledger.reconcile_open_attempts(run_id="run-1")
        second = ledger.reconcile_open_attempts(run_id="run-1")

        assert [event.status for event in first] == ["UNKNOWN_AFTER_CRASH"]
        assert second == []
        assert ledger.projection(started.attempt_id).status == "UNKNOWN_AFTER_CRASH"
        assert ledger.consumed_attempts("run-1", "candidate-1") == 1
        assert len(ledger.events(started.attempt_id)) == 2
    finally:
        ledger.close()


def test_reconcile_is_safe_when_finish_races_it(tmp_path: Path):
    database = tmp_path / "agent_runs.sqlite"
    creator = AttemptLedger(database)
    started = creator.start(make_attempt())
    creator.close()

    def finish() -> object:
        ledger = AttemptLedger(database)
        try:
            return ledger.finish(started.attempt_id, status="SUCCESS")
        except AttemptLedgerError:
            return None
        finally:
            ledger.close()

    def reconcile() -> list[object]:
        ledger = AttemptLedger(database)
        try:
            return ledger.reconcile_open_attempts(run_id="run-1")
        finally:
            ledger.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        finish_result, reconcile_result = list(
            executor.map(lambda operation: operation(), (finish, reconcile))
        )

    ledger = AttemptLedger(database)
    try:
        terminal_events = ledger.events(started.attempt_id)[1:]
        assert len(terminal_events) == 1
        assert terminal_events[0].status in {"SUCCESS", "UNKNOWN_AFTER_CRASH"}
        assert (finish_result is None) == bool(reconcile_result)
    finally:
        ledger.close()


def test_direct_update_and_delete_are_rejected_by_database_triggers(tmp_path: Path):
    database = tmp_path / "agent_runs.sqlite"
    ledger = AttemptLedger(database)
    started = ledger.start(make_attempt())
    connection = ledger._connection
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "UPDATE visual_attempt_events SET payload_json = ? WHERE attempt_id = ?",
                ("{}", started.attempt_id),
            )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute(
                "DELETE FROM visual_attempt_events WHERE attempt_id = ?",
                (started.attempt_id,),
            )
        assert len(ledger.events(started.attempt_id)) == 1
    finally:
        ledger.close()


def test_external_explicit_sequence_cannot_replace_or_insert_history(tmp_path: Path):
    database = tmp_path / "agent_runs.sqlite"
    ledger = AttemptLedger(database)
    try:
        started = ledger.start(make_attempt())
        payload_json = json.dumps(
            started.model_dump(mode="json", exclude={"sequence"}),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        for sequence in (started.sequence, 999):
            with pytest.raises(sqlite3.IntegrityError, match="database-assigned"):
                ledger.connection.execute(
                    "INSERT OR REPLACE INTO visual_attempt_events "
                    "(sequence, attempt_id, event_kind, payload_json) VALUES (?, ?, ?, ?)",
                    (sequence, started.attempt_id, "AttemptStarted", payload_json),
                )
        assert ledger.events(started.attempt_id) == [started]
    finally:
        ledger.close()


def test_hardened_identity_columns_are_not_null_and_insert_identity_is_bound_to_payload(
    tmp_path: Path,
):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    try:
        columns = {
            row[1]: row[3]
            for row in ledger.connection.execute(
                "PRAGMA table_info(visual_attempt_events)"
            )
        }
        assert columns["run_id"] == 1
        assert columns["candidate_id"] == 1
        assert columns["request_fingerprint"] == 1
        started = make_attempt().model_copy(update={"attempt_id": "identity-start"})
        with pytest.raises(sqlite3.IntegrityError, match="identity"):
            ledger.connection.execute(
                "INSERT INTO visual_attempt_events "
                "(attempt_id, event_kind, payload_json, run_id, candidate_id, "
                "request_fingerprint) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    started.attempt_id,
                    "AttemptStarted",
                    legacy_payload(started),
                    "wrong-run",
                    started.candidate_id,
                    started.request_fingerprint,
                ),
            )
        assert ledger.connection.execute(
            "SELECT COUNT(*) FROM visual_attempt_events"
        ).fetchone()[0] == 0
    finally:
        ledger.close()


def test_terminal_identity_must_match_existing_start(tmp_path: Path):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    try:
        started = ledger.start(make_attempt())
        finished = AttemptFinished(
            attempt_id=started.attempt_id,
            completed_at=started.started_at + timedelta(seconds=1),
            status="SUCCESS",
        )
        with pytest.raises(sqlite3.IntegrityError, match="identity"):
            ledger.connection.execute(
                "INSERT INTO visual_attempt_events "
                "(attempt_id, event_kind, payload_json, run_id, candidate_id, "
                "request_fingerprint) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    finished.attempt_id,
                    "AttemptFinished",
                    legacy_payload(finished),
                    "wrong-run",
                    started.candidate_id,
                    started.request_fingerprint,
                ),
            )
        assert ledger.events(started.attempt_id) == [started]
    finally:
        ledger.close()


def test_upgraded_table_rejects_negative_and_replace_sequence_values(tmp_path: Path):
    database = tmp_path / "upgraded.sqlite"
    started = make_attempt().model_copy(update={"attempt_id": "legacy-sequence"})
    create_legacy_ledger(database, shape="four-column", rows=[(1, started)])
    ledger = AttemptLedger(database)
    try:
        for sequence in (-1, started.sequence or 1, 999):
            with pytest.raises(sqlite3.IntegrityError):
                ledger.connection.execute(
                    "INSERT OR REPLACE INTO visual_attempt_events "
                    "(sequence, attempt_id, event_kind, payload_json, run_id, candidate_id, "
                    "request_fingerprint) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        sequence,
                        started.attempt_id,
                        "AttemptStarted",
                        legacy_payload(started),
                        started.run_id,
                        started.candidate_id,
                        started.request_fingerprint,
                    ),
                )
        assert ledger.events(started.attempt_id)[0].attempt_id == started.attempt_id
    finally:
        ledger.close()


def test_ledger_uses_full_synchronous_durability(tmp_path: Path):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    try:
        assert ledger.connection.execute("PRAGMA synchronous").fetchone()[0] == 2
    finally:
        ledger.close()


@pytest.mark.parametrize("shape", ["four-column", "nullable-column"])
def test_legacy_ledger_migrates_without_changing_history_and_remains_usable(
    tmp_path: Path, shape: str
):
    database = tmp_path / f"{shape}.sqlite"
    result_root = tmp_path / f"{shape}-results"
    result_root.mkdir()
    result_file = result_root / "result.json"
    result_file.write_bytes(b"legacy-success")
    success = make_attempt(request_fingerprint="a" * 64).model_copy(
        update={"attempt_id": "legacy-success"}
    )
    success_finished = AttemptFinished(
        attempt_id=success.attempt_id,
        completed_at=success.started_at + timedelta(seconds=1),
        status="SUCCESS",
        sanitized_result_ref="result.json",
        sanitized_result_sha256=sha256_bytes(result_file.read_bytes()),
    )
    finish_after_migration = make_attempt(
        request_fingerprint="b" * 64
    ).model_copy(update={"attempt_id": "legacy-finish"})
    reconcile_after_migration = make_attempt(
        request_fingerprint="c" * 64
    ).model_copy(update={"attempt_id": "legacy-reconcile"})
    rows = [
        (1, success),
        (2, success_finished),
        (3, finish_after_migration),
        (4, reconcile_after_migration),
    ]
    before = create_legacy_ledger(database, shape=shape, rows=rows)

    ledger = AttemptLedger(database, result_root=result_root)
    try:
        after_migration = ledger.connection.execute(
            "SELECT sequence, event_kind, payload_json "
            "FROM visual_attempt_events ORDER BY sequence"
        ).fetchall()
        assert [tuple(row) for row in after_migration] == before
        columns = {
            row[1]: row[3]
            for row in ledger.connection.execute(
                "PRAGMA table_info(visual_attempt_events)"
            )
        }
        assert columns["run_id"] == 1
        assert columns["candidate_id"] == 1
        assert columns["request_fingerprint"] == 1
        identity_rows = ledger.connection.execute(
            "SELECT sequence, run_id, candidate_id, request_fingerprint "
            "FROM visual_attempt_events ORDER BY sequence"
        ).fetchall()
        assert [tuple(row) for row in identity_rows] == [
            (1, "run-1", "candidate-1", "a" * 64),
            (2, "run-1", "candidate-1", "a" * 64),
            (3, "run-1", "candidate-1", "b" * 64),
            (4, "run-1", "candidate-1", "c" * 64),
        ]
        assert ledger.consumed_attempts("run-1", "candidate-1") == 3

        reusable = ledger.reusable_result("a" * 64)
        assert reusable is not None
        assert reusable.content == b"legacy-success"

        finished = ledger.finish(finish_after_migration.attempt_id, status="SUCCESS")
        assert finished.sequence == 5
        reconciled = ledger.reconcile_open_attempts(run_id="run-1")
        assert [event.attempt_id for event in reconciled] == [
            reconcile_after_migration.attempt_id
        ]
        assert reconciled[0].sequence == 6
    finally:
        ledger.close()


def test_legacy_migration_preserves_unrelated_reserved_name_table(tmp_path: Path):
    database = tmp_path / "shared.sqlite"
    started = make_attempt().model_copy(update={"attempt_id": "legacy-start"})
    before = create_legacy_ledger(
        database,
        shape="four-column",
        rows=[(1, started)],
    )
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "CREATE TABLE visual_attempt_events__migrating "
            "(marker TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO visual_attempt_events__migrating (marker) VALUES (?)",
            ("unrelated-row",),
        )
        connection.commit()
    finally:
        connection.close()

    ledger = AttemptLedger(database)
    try:
        after = ledger.connection.execute(
            "SELECT sequence, event_kind, payload_json "
            "FROM visual_attempt_events ORDER BY sequence"
        ).fetchall()
        assert [tuple(row) for row in after] == before
        assert [tuple(row) for row in ledger.connection.execute(
            "SELECT marker FROM visual_attempt_events__migrating"
        ).fetchall()] == [("unrelated-row",)]
    finally:
        ledger.close()


def test_legacy_migration_preserves_sqlite_sequence_high_water(tmp_path: Path):
    database = tmp_path / "high-water.sqlite"
    started = make_attempt().model_copy(update={"attempt_id": "legacy-start"})
    before = create_legacy_ledger(
        database,
        shape="four-column",
        rows=[(1, started)],
    )
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "UPDATE sqlite_sequence SET seq = ? WHERE name = ?",
            (50, "visual_attempt_events"),
        )
        connection.commit()
    finally:
        connection.close()

    ledger = AttemptLedger(database)
    try:
        assert [tuple(row) for row in ledger.connection.execute(
            "SELECT sequence, event_kind, payload_json "
            "FROM visual_attempt_events ORDER BY sequence"
        ).fetchall()] == before
        assert ledger.connection.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = ?",
            ("visual_attempt_events",),
        ).fetchone()[0] == 50
        next_started = ledger.start(
            make_attempt(attempt_number=2).model_copy(update={"attempt_id": "next"})
        )
        assert next_started.sequence == 51
    finally:
        ledger.close()


@pytest.mark.parametrize("corruption", ["malformed-payload", "nonpositive-sequence"])
def test_corrupt_legacy_migration_fails_without_partial_schema_or_data_mutation(
    tmp_path: Path, corruption: str
):
    database = tmp_path / f"corrupt-{corruption}.sqlite"
    started = make_attempt().model_copy(update={"attempt_id": "legacy-corrupt"})
    if corruption == "malformed-payload":
        rows = [(1, started)]
        create_legacy_ledger(database, shape="four-column", rows=rows)
        connection = sqlite3.connect(database)
        connection.execute(
            "UPDATE visual_attempt_events SET payload_json = ?",
            ("{}",),
        )
        connection.commit()
        connection.close()
        expected_rows = [(1, "AttemptStarted", "{}")]
    else:
        connection = sqlite3.connect(database)
        connection.execute(
            """
            CREATE TABLE visual_attempt_events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                attempt_id TEXT NOT NULL,
                event_kind TEXT NOT NULL CHECK (
                    event_kind IN ('AttemptStarted', 'AttemptFinished', 'AttemptReconciled')
                ),
                payload_json TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO visual_attempt_events "
            "(sequence, attempt_id, event_kind, payload_json) VALUES (?, ?, ?, ?)",
            (-1, started.attempt_id, "AttemptStarted", legacy_payload(started)),
        )
        connection.commit()
        connection.close()
        expected_rows = [(-1, "AttemptStarted", legacy_payload(started))]

    with pytest.raises(AttemptLedgerError):
        AttemptLedger(database)

    connection = sqlite3.connect(database)
    try:
        columns = [row[1] for row in connection.execute("PRAGMA table_info(visual_attempt_events)")]
        rows_after = connection.execute(
            "SELECT sequence, event_kind, payload_json "
            "FROM visual_attempt_events ORDER BY sequence"
        ).fetchall()
        migration_tables = connection.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'visual_attempt_events__migrating%'")
        assert columns == ["sequence", "attempt_id", "event_kind", "payload_json"]
        assert rows_after == expected_rows
        assert migration_tables.fetchone() is None
    finally:
        connection.close()


def test_persisted_payload_is_canonical_json_and_sequence_is_global(tmp_path: Path):
    database = tmp_path / "agent_runs.sqlite"
    ledger = AttemptLedger(database)
    try:
        started = ledger.start(
            make_attempt(candidate_id="候选-一", request_fingerprint="a" * 64)
        )
        finished = ledger.finish(started.attempt_id, status="SUCCESS")
        rows = ledger._connection.execute(
            "SELECT sequence, event_kind, payload_json FROM visual_attempt_events "
            "ORDER BY sequence"
        ).fetchall()

        assert [row[0] for row in rows] == [started.sequence, finished.sequence]
        for row, event in zip(rows, ledger.events(started.attempt_id), strict=True):
            payload = json.loads(row[2])
            expected = json.dumps(
                event.model_dump(mode="json", exclude={"sequence"}),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            assert row[2] == expected
            assert row[2] == json.dumps(
                json.loads(row[2]),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            if isinstance(event, AttemptStarted):
                assert payload["run_id"] == "run-1"
    finally:
        ledger.close()


def test_projection_replays_terminal_event_without_mutating_start(tmp_path: Path):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    try:
        started = ledger.start(make_attempt())
        finished = ledger.finish(
            started.attempt_id,
            status="SCHEMA_INVALID",
            error_class="SchemaValidationError",
            latency_ms=42,
            token_usage={"input_tokens": 10, "output_tokens": 3},
        )

        projection = ledger.projection(started.attempt_id)
        assert isinstance(projection, AttemptProjection)
        assert projection.status == "SCHEMA_INVALID"
        assert projection.attempt_number == 1
        assert projection.request_fingerprint == "f" * 64
        assert projection.error_class == "SchemaValidationError"
        assert projection.latency_ms == 42
        assert projection.token_usage == {"input_tokens": 10, "output_tokens": 3}
        assert projection.completed_at == finished.completed_at
        assert ledger.events(started.attempt_id)[0] == started
    finally:
        ledger.close()


def test_duplicate_terminal_and_unknown_attempt_fail_without_appending(tmp_path: Path):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    try:
        started = ledger.start(make_attempt())
        ledger.finish(started.attempt_id, status="SUCCESS")
        before = len(ledger.events(started.attempt_id))

        with pytest.raises(AttemptLedgerError, match="terminal"):
            ledger.finish(started.attempt_id, status="TRANSPORT_FATAL")
        with pytest.raises(AttemptLedgerError, match="terminal"):
            ledger.reconcile_attempt(started.attempt_id)
        with pytest.raises(AttemptLedgerError, match="unknown"):
            ledger.finish("missing-attempt", status="SUCCESS")
        with pytest.raises(AttemptLedgerError, match="unknown"):
            ledger.reconcile_attempt("missing-attempt")

        assert len(ledger.events(started.attempt_id)) == before
    finally:
        ledger.close()


def test_hash_only_or_reference_only_result_is_rejected_without_append(tmp_path: Path):
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "result.json"
    result_file.write_text("result", encoding="utf-8")
    result_hash = sha256_bytes(result_file.read_bytes())
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    try:
        for kwargs in (
            {"sanitized_result_sha256": result_hash},
            {"sanitized_result_ref": "result.json"},
        ):
            started = ledger.start(make_attempt(attempt_number=len(ledger.events()) + 1))
            with pytest.raises(AttemptLedgerError, match="paired"):
                ledger.finish(started.attempt_id, status="SUCCESS", **kwargs)
            assert ledger.events(started.attempt_id) == [started]
    finally:
        ledger.close()


def test_runtime_models_are_frozen_strict_and_reject_invalid_terminal_shapes():
    started = make_attempt()
    with pytest.raises((TypeError, ValueError)):
        started.run_id = "other"  # type: ignore[misc]
    with pytest.raises(ValueError):
        AttemptStarted.model_validate(
            {**started.model_dump(), "unexpected": "field"}
        )
    with pytest.raises(ValueError):
        AttemptFinished(
            attempt_id="attempt-1",
            status="UNKNOWN_AFTER_CRASH",
            completed_at=datetime.now(UTC),
        )
    with pytest.raises(ValueError):
        AttemptReconciled(
            attempt_id="attempt",
            reconciled_at=datetime.now(UTC).replace(tzinfo=None),
            evidence="crash",
        )


def test_result_success_requires_contained_file_and_hash_verified_reuse(tmp_path: Path):
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "nested" / "result.json"
    result_file.parent.mkdir()
    result_file.write_bytes("结果\n".encode("utf-8"))
    result_hash = sha256_bytes(result_file.read_bytes())
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    try:
        started = ledger.start(make_attempt())
        ledger.finish(
            started.attempt_id,
            status="SUCCESS",
            sanitized_result_ref="nested/result.json",
            sanitized_result_sha256=result_hash,
        )

        reusable = ledger.reusable_result("f" * 64)
        assert reusable is not None
        assert reusable.attempt_id == started.attempt_id
        assert reusable.result_ref == "nested/result.json"
        assert reusable.result_sha256 == result_hash
        assert reusable.content == result_file.read_bytes()
        assert not hasattr(reusable, "path")
    finally:
        ledger.close()


def test_final_path_swap_to_symlink_fails_closed_before_append(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "result.json"
    result_file.write_bytes(b"safe")
    outside = tmp_path / "outside.json"
    outside.write_bytes(b"outside")
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    real_open = os.open
    swapped = False

    def swap_before_final_open(path, flags, *args, **kwargs):
        nonlocal swapped
        if not swapped and kwargs.get("dir_fd") is not None and os.fspath(path) == "result.json":
            result_file.unlink()
            result_file.symlink_to(outside)
            swapped = True
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(ledger_module.os, "open", swap_before_final_open)
    try:
        started = ledger.start(make_attempt())
        with pytest.raises(AttemptLedgerError):
            ledger.finish(
                started.attempt_id,
                status="SUCCESS",
                sanitized_result_ref="result.json",
                sanitized_result_sha256=sha256_bytes(b"safe"),
            )
        assert ledger.events(started.attempt_id) == [started]
    finally:
        ledger.close()


def test_ancestor_swap_after_open_keeps_read_on_original_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    result_root = tmp_path / "results"
    result_root.mkdir()
    nested = result_root / "nested"
    nested.mkdir()
    result_file = nested / "result.json"
    result_file.write_bytes(b"safe")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "result.json").write_bytes(b"outside")
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    real_open = os.open
    swapped = False
    swap_enabled = False

    def swap_after_nested_open(path, flags, *args, **kwargs):
        nonlocal swapped
        fd = real_open(path, flags, *args, **kwargs)
        if (
            swap_enabled
            and not swapped
            and kwargs.get("dir_fd") is not None
            and os.fspath(path) == "nested"
        ):
            nested.rename(result_root / "nested-original")
            nested.symlink_to(outside, target_is_directory=True)
            swapped = True
        return fd

    monkeypatch.setattr(ledger_module.os, "open", swap_after_nested_open)
    try:
        started = ledger.start(make_attempt())
        ledger.finish(
            started.attempt_id,
            status="SUCCESS",
            sanitized_result_ref="nested/result.json",
            sanitized_result_sha256=sha256_bytes(b"safe"),
        )
        swap_enabled = True
        reusable = ledger.reusable_result("f" * 64)
        assert reusable is not None
        assert reusable.content == b"safe"
    finally:
        ledger.close()


@pytest.mark.parametrize(
    "reference",
    [
        "/tmp/result.json",
        "../result.json",
        "nested/../../result.json",
        "nested\\result.json",
        "",
    ],
)
def test_result_reference_rejects_absolute_dotdot_and_non_posix_paths(
    tmp_path: Path, reference: str
):
    result_root = tmp_path / "results"
    result_root.mkdir()
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    try:
        started = ledger.start(make_attempt())
        with pytest.raises(AttemptLedgerError):
            ledger.finish(
                started.attempt_id,
                status="SUCCESS",
                sanitized_result_ref=reference,
                sanitized_result_sha256="a" * 64,
            )
        assert ledger.events(started.attempt_id) == [started]
    finally:
        ledger.close()


def test_result_reference_rejects_symlink_non_file_and_missing_root(tmp_path: Path):
    result_root = tmp_path / "results"
    result_root.mkdir()
    target = tmp_path / "outside.json"
    target.write_text("outside", encoding="utf-8")
    (result_root / "link.json").symlink_to(target)
    (result_root / "directory").mkdir()
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    try:
        for reference in ("link.json", "directory", "missing.json"):
            started = ledger.start(make_attempt(attempt_number=len(ledger.events()) + 1))
            with pytest.raises(AttemptLedgerError):
                ledger.finish(
                    started.attempt_id,
                    status="SUCCESS",
                    sanitized_result_ref=reference,
                    sanitized_result_sha256="a" * 64,
                )
    finally:
        ledger.close()

    no_root = AttemptLedger(tmp_path / "no-root.sqlite")
    try:
        started = no_root.start(make_attempt())
        with pytest.raises(AttemptLedgerError, match="result_root"):
            no_root.finish(
                started.attempt_id,
                status="SUCCESS",
                sanitized_result_ref="result.json",
                sanitized_result_sha256="a" * 64,
            )
    finally:
        no_root.close()


def test_tampered_or_missing_result_is_not_reusable(tmp_path: Path):
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "result.json"
    result_file.write_text("original", encoding="utf-8")
    result_hash = sha256_bytes(result_file.read_bytes())
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    try:
        started = ledger.start(make_attempt())
        ledger.finish(
            started.attempt_id,
            status="SUCCESS",
            sanitized_result_ref="result.json",
            sanitized_result_sha256=result_hash,
        )
        assert ledger.reusable_result("f" * 64) is not None
        result_file.write_text("tampered", encoding="utf-8")
        assert ledger.reusable_result("f" * 64) is None
        result_file.unlink()
        assert ledger.reusable_result("f" * 64) is None
    finally:
        ledger.close()


def test_reusable_result_scan_is_bounded_and_fails_closed_after_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "result.json"
    result_file.write_bytes(b"original")
    result_hash = sha256_bytes(result_file.read_bytes())
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    try:
        for index in range(AttemptLedger.MAX_REUSABLE_RESULT_CANDIDATES + 5):
            started = ledger.start(
                make_attempt(
                    attempt_number=index + 1,
                    request_fingerprint="d" * 64,
                )
            )
            ledger.finish(
                started.attempt_id,
                status="SUCCESS",
                sanitized_result_ref="result.json",
                sanitized_result_sha256=result_hash,
            )
        result_file.write_bytes(b"tampered")
        replay_calls = 0
        original_events_for_attempt = ledger._events_for_attempt

        def counted_events_for_attempt(attempt_id: str):
            nonlocal replay_calls
            replay_calls += 1
            return original_events_for_attempt(attempt_id)

        monkeypatch.setattr(ledger, "_events_for_attempt", counted_events_for_attempt)
        assert ledger.reusable_result("d" * 64) is None
        assert replay_calls == AttemptLedger.MAX_REUSABLE_RESULT_CANDIDATES
    finally:
        ledger.close()


def test_result_descriptor_cleanup_attempts_all_fds_without_masking_primary_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "result.json"
    result_file.write_bytes(b"actual")
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    real_close = os.close
    close_calls: list[int] = []

    def fail_first_close(fd: int):
        close_calls.append(fd)
        if len(close_calls) == 1:
            raise OSError("close failed")
        real_close(fd)

    monkeypatch.setattr(ledger_module.os, "close", fail_first_close)
    try:
        started = ledger.start(make_attempt())
        with pytest.raises(AttemptLedgerError, match="sha256") as error:
            ledger.finish(
                started.attempt_id,
                status="SUCCESS",
                sanitized_result_ref="result.json",
                sanitized_result_sha256=sha256_bytes(b"expected"),
            )
        assert len(close_calls) >= 2
        assert "close failed" in str(error.value) or "close failed" in "\n".join(
            getattr(error.value, "__notes__", [])
        )
        assert ledger.events(started.attempt_id) == [started]
    finally:
        ledger.close()


def test_result_descriptor_cleanup_only_failure_is_contextual_and_no_append(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "result.json"
    result_file.write_bytes(b"actual")
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    real_close = os.close
    close_calls: list[int] = []

    def fail_first_close(fd: int):
        close_calls.append(fd)
        if len(close_calls) == 1:
            raise OSError("close failed")
        real_close(fd)

    monkeypatch.setattr(ledger_module.os, "close", fail_first_close)
    try:
        started = ledger.start(make_attempt())
        with pytest.raises(AttemptLedgerError, match="close"):
            ledger.finish(
                started.attempt_id,
                status="SUCCESS",
                sanitized_result_ref="result.json",
                sanitized_result_sha256=sha256_bytes(b"actual"),
            )
        assert len(close_calls) >= 2
        assert ledger.events(started.attempt_id) == [started]
    finally:
        ledger.close()


def test_intermediate_descriptor_cleanup_does_not_drop_next_directory_fd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    result_root = tmp_path / "results"
    nested = result_root / "nested" / "deeper"
    nested.mkdir(parents=True)
    result_file = nested / "result.json"
    result_file.write_bytes(b"actual")
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    real_close = os.close
    close_calls: list[int] = []

    def fail_first_close(fd: int):
        close_calls.append(fd)
        if len(close_calls) == 1:
            raise OSError("intermediate close failed")
        real_close(fd)

    monkeypatch.setattr(ledger_module.os, "close", fail_first_close)
    try:
        started = ledger.start(make_attempt())
        with pytest.raises(AttemptLedgerError, match="close"):
            ledger.finish(
                started.attempt_id,
                status="SUCCESS",
                sanitized_result_ref="nested/deeper/result.json",
                sanitized_result_sha256=sha256_bytes(b"actual"),
            )
        assert len(close_calls) >= 4
        assert ledger.events(started.attempt_id) == [started]
    finally:
        ledger.close()


def test_failure_result_is_never_reused(tmp_path: Path):
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "failed.json"
    result_file.write_text("failure artifact", encoding="utf-8")
    result_hash = sha256_bytes(result_file.read_bytes())
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    try:
        started = ledger.start(make_attempt())
        ledger.finish(
            started.attempt_id,
            status="TRANSPORT_FATAL",
            sanitized_result_ref="failed.json",
            sanitized_result_sha256=result_hash,
        )
        assert ledger.reusable_result("f" * 64) is None
    finally:
        ledger.close()


def test_reusable_result_propagates_corrupt_matching_candidate(
    tmp_path: Path,
):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    try:
        started = ledger.start(make_attempt())
        invalid_finished = AttemptFinished(
            attempt_id=started.attempt_id,
            completed_at=started.started_at - timedelta(seconds=1),
            status="SUCCESS",
        )
        ledger.connection.execute(
            "INSERT INTO visual_attempt_events "
            "(attempt_id, event_kind, payload_json, run_id, candidate_id, "
            "request_fingerprint) VALUES (?, ?, ?, ?, ?, ?)",
            (
                invalid_finished.attempt_id,
                "AttemptFinished",
                legacy_payload(invalid_finished),
                started.run_id,
                started.candidate_id,
                started.request_fingerprint,
            ),
        )
        ledger.connection.commit()
        with pytest.raises(AttemptLedgerError, match="completed_at"):
            ledger.reusable_result("f" * 64)
    finally:
        ledger.close()


def test_reusable_result_propagates_descriptor_cleanup_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "result.json"
    result_file.write_bytes(b"verified")
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    started = ledger.start(make_attempt())
    ledger.finish(
        started.attempt_id,
        status="SUCCESS",
        sanitized_result_ref="result.json",
        sanitized_result_sha256=sha256_bytes(b"verified"),
    )
    real_close = os.close
    close_calls: list[int] = []

    def fail_first_close(fd: int):
        close_calls.append(fd)
        if len(close_calls) == 1:
            raise OSError("close failed")
        real_close(fd)

    monkeypatch.setattr(ledger_module.os, "close", fail_first_close)
    try:
        with pytest.raises(AttemptLedgerError, match="close"):
            ledger.reusable_result("f" * 64)
    finally:
        ledger.close()


@pytest.mark.parametrize(
    ("error_number", "expected_stale"),
    [
        (errno.ENOENT, True),
        (errno.ELOOP, True),
        (errno.ENOTDIR, True),
        (errno.EACCES, False),
        (errno.EMFILE, False),
        (errno.EIO, False),
    ],
)
def test_reusable_result_classifies_target_open_errno(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_number: int,
    expected_stale: bool,
):
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "result.json"
    result_file.write_bytes(b"verified")
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    started = ledger.start(make_attempt())
    ledger.finish(
        started.attempt_id,
        status="SUCCESS",
        sanitized_result_ref="result.json",
        sanitized_result_sha256=sha256_bytes(b"verified"),
    )
    real_open = os.open

    def fail_target_open(path, flags, *args, **kwargs):
        if kwargs.get("dir_fd") is not None:
            raise OSError(error_number, os.strerror(error_number))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(ledger_module.os, "open", fail_target_open)
    try:
        if expected_stale:
            assert ledger.reusable_result("f" * 64) is None
        else:
            with pytest.raises(
                AttemptLedgerError, match="could not verify result reference"
            ) as error:
                ledger.reusable_result("f" * 64)
            assert isinstance(error.value.__cause__, OSError)
    finally:
        ledger.close()


def test_reusable_result_propagates_missing_configured_result_root(tmp_path: Path):
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "result.json"
    result_file.write_bytes(b"verified")
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    started = ledger.start(make_attempt())
    ledger.finish(
        started.attempt_id,
        status="SUCCESS",
        sanitized_result_ref="result.json",
        sanitized_result_sha256=sha256_bytes(b"verified"),
    )
    result_file.unlink()
    result_root.rmdir()
    try:
        with pytest.raises(
            AttemptLedgerError, match="could not verify result reference"
        ) as error:
            ledger.reusable_result("f" * 64)
        assert isinstance(error.value.__cause__, OSError)
    finally:
        ledger.close()


def test_reusable_result_propagates_unopenable_configured_result_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "result.json"
    result_file.write_bytes(b"verified")
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    started = ledger.start(make_attempt())
    ledger.finish(
        started.attempt_id,
        status="SUCCESS",
        sanitized_result_ref="result.json",
        sanitized_result_sha256=sha256_bytes(b"verified"),
    )
    real_open = os.open

    def fail_root_open(path, flags, *args, **kwargs):
        if kwargs.get("dir_fd") is None:
            raise OSError(errno.EACCES, os.strerror(errno.EACCES))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(ledger_module.os, "open", fail_root_open)
    try:
        with pytest.raises(
            AttemptLedgerError, match="could not verify result reference"
        ) as error:
            ledger.reusable_result("f" * 64)
        assert isinstance(error.value.__cause__, OSError)
    finally:
        ledger.close()


@pytest.mark.parametrize("operation", ["fstat", "read"])
def test_reusable_result_propagates_unexpected_fstat_and_read_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
):
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "result.json"
    result_file.write_bytes(b"verified")
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    started = ledger.start(make_attempt())
    ledger.finish(
        started.attempt_id,
        status="SUCCESS",
        sanitized_result_ref="result.json",
        sanitized_result_sha256=sha256_bytes(b"verified"),
    )
    if operation == "fstat":
        real_fstat = os.fstat
        fstat_calls = 0

        def fail_result_fstat(fd: int):
            nonlocal fstat_calls
            fstat_calls += 1
            if fstat_calls == 2:
                raise OSError(errno.EIO, os.strerror(errno.EIO))
            return real_fstat(fd)

        monkeypatch.setattr(ledger_module.os, "fstat", fail_result_fstat)
    else:
        def fail_result_read(fd: int, size: int):
            raise OSError(errno.EIO, os.strerror(errno.EIO))

        monkeypatch.setattr(ledger_module.os, "read", fail_result_read)
    try:
        with pytest.raises(
            AttemptLedgerError, match="could not verify result reference"
        ) as error:
            ledger.reusable_result("f" * 64)
        assert isinstance(error.value.__cause__, OSError)
    finally:
        ledger.close()


def test_reusable_result_skips_non_regular_target(tmp_path: Path):
    result_root = tmp_path / "results"
    result_root.mkdir()
    (result_root / "directory").mkdir()
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    try:
        started = ledger.start(make_attempt())
        finished = AttemptFinished(
            attempt_id=started.attempt_id,
            completed_at=started.started_at + timedelta(seconds=1),
            status="SUCCESS",
            sanitized_result_ref="directory",
            sanitized_result_sha256="a" * 64,
        )
        ledger.connection.execute(
            "INSERT INTO visual_attempt_events "
            "(attempt_id, event_kind, payload_json, run_id, candidate_id, "
            "request_fingerprint) VALUES (?, ?, ?, ?, ?, ?)",
            (
                finished.attempt_id,
                "AttemptFinished",
                legacy_payload(finished),
                started.run_id,
                started.candidate_id,
                started.request_fingerprint,
            ),
        )
        ledger.connection.commit()
        assert ledger.reusable_result("f" * 64) is None
    finally:
        ledger.close()


def test_reusable_result_stale_primary_plus_cleanup_failure_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "result.json"
    result_file.write_bytes(b"verified")
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=result_root)
    started = ledger.start(make_attempt())
    ledger.finish(
        started.attempt_id,
        status="SUCCESS",
        sanitized_result_ref="result.json",
        sanitized_result_sha256=sha256_bytes(b"verified"),
    )
    result_file.unlink()
    real_close = os.close
    close_calls: list[int] = []

    def fail_first_close(fd: int):
        close_calls.append(fd)
        if len(close_calls) == 1:
            raise OSError("close failed")
        real_close(fd)

    monkeypatch.setattr(ledger_module.os, "close", fail_first_close)
    try:
        with pytest.raises(AttemptLedgerError, match="close") as error:
            ledger.reusable_result("f" * 64)
        assert close_calls
        assert "primary verification error" in "\n".join(
            getattr(error.value, "__notes__", [])
        )
        assert isinstance(error.value.__cause__, AttemptLedgerError)
        assert isinstance(error.value.__cause__.__cause__, OSError)
    finally:
        ledger.close()


def test_scoped_queries_ignore_unrelated_malformed_history(tmp_path: Path):
    database = tmp_path / "agent_runs.sqlite"
    result_root = tmp_path / "results"
    result_root.mkdir()
    result_file = result_root / "result.json"
    result_file.write_bytes(b"safe")
    result_hash = sha256_bytes(b"safe")
    ledger = AttemptLedger(database, result_root=result_root)
    try:
        target = ledger.start(make_attempt())
        ledger.finish(
            target.attempt_id,
            status="SUCCESS",
            sanitized_result_ref="result.json",
            sanitized_result_sha256=result_hash,
        )
        other = make_attempt(
            candidate_id="other-candidate", request_fingerprint="e" * 64
        ).model_copy(update={"run_id": "other-run"})
        ledger.connection.execute(
            "DROP TRIGGER visual_attempt_events_start_identity"
        )
        ledger.connection.execute(
            "INSERT INTO visual_attempt_events "
            "(attempt_id, event_kind, payload_json, run_id, candidate_id, request_fingerprint) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                "malformed-other",
                "AttemptStarted",
                "{not-json",
                other.run_id,
                other.candidate_id,
                other.request_fingerprint,
            ),
        )
        ledger.connection.commit()

        assert ledger.consumed_attempts("run-1", "candidate-1") == 1
        assert ledger.reusable_result("f" * 64) is not None
        reconciled = ledger.reconcile_open_attempts(run_id="run-1")
        assert [event.attempt_id for event in reconciled] == []
    finally:
        ledger.close()


def test_scoped_query_indexes_cover_run_candidate_and_fingerprint(tmp_path: Path):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    try:
        indexes = {
            row[1]
            for row in ledger.connection.execute(
                "PRAGMA index_list(visual_attempt_events)"
            )
        }
        assert "idx_visual_attempt_events_run_candidate" in indexes
        assert "idx_visual_attempt_events_fingerprint" in indexes
        run_plan = ledger.connection.execute(
            "EXPLAIN QUERY PLAN SELECT attempt_id FROM visual_attempt_events "
            "WHERE event_kind = 'AttemptStarted' AND run_id = ? AND candidate_id = ?",
            ("run-1", "candidate-1"),
        ).fetchall()
        fingerprint_plan = ledger.connection.execute(
            "EXPLAIN QUERY PLAN SELECT attempt_id FROM visual_attempt_events "
            "WHERE event_kind = 'AttemptStarted' AND request_fingerprint = ?",
            ("f" * 64,),
        ).fetchall()
        assert any("idx_visual_attempt_events_run_candidate" in row[3] for row in run_plan)
        assert any("idx_visual_attempt_events_fingerprint" in row[3] for row in fingerprint_plan)
    finally:
        ledger.close()


def test_reconcile_replays_terminal_rows_before_deciding_which_starts_are_open(
    tmp_path: Path,
):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    try:
        started = ledger.start(make_attempt())
        invalid_finished = AttemptFinished(
            attempt_id=started.attempt_id,
            completed_at=started.started_at - timedelta(seconds=1),
            status="SUCCESS",
        )
        ledger.connection.execute(
            "INSERT INTO visual_attempt_events "
            "(attempt_id, event_kind, payload_json, run_id, candidate_id, "
            "request_fingerprint) VALUES (?, ?, ?, ?, ?, ?)",
            (
                invalid_finished.attempt_id,
                "AttemptFinished",
                legacy_payload(invalid_finished),
                started.run_id,
                started.candidate_id,
                started.request_fingerprint,
            ),
        )
        ledger.connection.commit()
        with pytest.raises(AttemptLedgerError, match="completed_at"):
            ledger.reconcile_open_attempts(run_id="run-1")
    finally:
        ledger.close()


def test_terminal_timestamps_must_not_precede_start(tmp_path: Path):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    try:
        started = ledger.start(make_attempt())
        before = started.started_at - timedelta(microseconds=1)
        with pytest.raises(AttemptLedgerError, match="completed_at"):
            ledger.finish(started.attempt_id, status="SUCCESS", completed_at=before)
        with pytest.raises(AttemptLedgerError, match="reconciled_at"):
            ledger.reconcile_attempt(started.attempt_id, reconciled_at=before)
        assert ledger.events(started.attempt_id) == [started]
    finally:
        ledger.close()


def test_replay_rejects_terminal_timestamp_before_start(tmp_path: Path):
    database = tmp_path / "agent_runs.sqlite"
    ledger = AttemptLedger(database)
    started = ledger.start(make_attempt())
    finished = AttemptFinished(
        attempt_id=started.attempt_id,
        completed_at=started.started_at - timedelta(seconds=1),
        status="SUCCESS",
    )
    payload_json = json.dumps(
        finished.model_dump(mode="json", exclude={"sequence"}),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    ledger.connection.execute(
        "INSERT INTO visual_attempt_events "
        "(attempt_id, event_kind, payload_json, run_id, candidate_id, request_fingerprint) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            started.attempt_id,
            "AttemptFinished",
            payload_json,
            started.run_id,
            started.candidate_id,
            started.request_fingerprint,
        ),
    )
    ledger.connection.commit()
    try:
        with pytest.raises(AttemptLedgerError, match="completed_at"):
            ledger.projection(started.attempt_id)
    finally:
        ledger.close()


@pytest.mark.parametrize(
    "token_usage",
    [
        {},
        {"": 1},
        {"input_tokens": -1},
        {"input_tokens": 1.5},
        {"input_tokens": math.nan},
        {"input_tokens": math.inf},
        {"input_tokens": True},
    ],
)
def test_token_usage_is_nonempty_finite_nonnegative_integer_counts(token_usage):
    with pytest.raises(ValueError):
        AttemptFinished(
            attempt_id="attempt-1",
            completed_at=datetime.now(UTC),
            status="SUCCESS",
            token_usage=token_usage,
        )


def test_canonical_json_rejects_nonfinite_numbers():
    with pytest.raises(ValueError):
        canonical_json({"value": math.nan})


def test_non_json_reconciliation_evidence_fails_without_append(tmp_path: Path):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    try:
        started = ledger.start(make_attempt())
        with pytest.raises(AttemptLedgerError, match="serialize"):
            ledger.reconcile_attempt(started.attempt_id, evidence={"path": Path("x")})
        assert ledger.events(started.attempt_id) == [started]
    finally:
        ledger.close()


def test_result_root_resolution_errors_are_translated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    original_resolve = Path.resolve

    def fail_resolve(path, *args, **kwargs):
        if path.name == "results":
            raise OSError("resolve failed")
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", fail_resolve)
    with pytest.raises(AttemptLedgerError, match="result_root"):
        AttemptLedger(tmp_path / "agent_runs.sqlite", result_root=tmp_path / "results")


def test_constructor_cleanup_failure_does_not_mask_initialization_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    real_connection = sqlite3.connect(":memory:")

    class ConnectionProxy:
        row_factory = None

        def execute(self, *args, **kwargs):
            return real_connection.execute(*args, **kwargs)

        def close(self):
            raise sqlite3.OperationalError("close failed")

    proxy = ConnectionProxy()
    monkeypatch.setattr(ledger_module.sqlite3, "connect", lambda *args, **kwargs: proxy)

    def fail_schema(self):
        raise sqlite3.OperationalError("schema failed")

    monkeypatch.setattr(AttemptLedger, "_create_schema", fail_schema)
    try:
        with pytest.raises(AttemptLedgerError, match="schema failed") as error:
            AttemptLedger(tmp_path / "agent_runs.sqlite")
        notes = "\n".join(getattr(error.value, "__notes__", []))
        assert "close failed" in notes or "close failed" in str(error.value)
    finally:
        real_connection.close()


def test_context_manager_preserves_body_exception_when_close_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    original_close = ledger._close_connection_quietly
    monkeypatch.setattr(
        ledger,
        "_close_connection_quietly",
        lambda: sqlite3.OperationalError("close failed"),
    )
    try:
        with pytest.raises(ValueError, match="body failed") as error:
            with ledger:
                raise ValueError("body failed")
        assert "close failed" in "\n".join(getattr(error.value, "__notes__", []))
    finally:
        monkeypatch.setattr(ledger, "_close_connection_quietly", original_close)
        ledger.close()


def test_context_manager_reports_cleanup_only_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ledger = AttemptLedger(tmp_path / "agent_runs.sqlite")
    original_close = ledger._close_connection_quietly
    monkeypatch.setattr(
        ledger,
        "_close_connection_quietly",
        lambda: sqlite3.OperationalError("close failed"),
    )
    try:
        with pytest.raises(AttemptLedgerError, match="close failed"):
            with ledger:
                pass
    finally:
        monkeypatch.setattr(ledger, "_close_connection_quietly", original_close)
        ledger.close()


def test_concurrent_wal_writers_have_strict_global_sequences_and_no_loss(tmp_path: Path):
    database = tmp_path / "agent_runs.sqlite"
    total = 24

    def write(index: int) -> tuple[int, int]:
        ledger = AttemptLedger(database)
        try:
            started = ledger.start(
                make_attempt(
                    candidate_id=f"candidate-{index}",
                    attempt_number=1,
                    request_fingerprint=f"{index:064x}",
                )
            )
            finished = ledger.finish(started.attempt_id, status="SUCCESS")
            return started.sequence or 0, finished.sequence or 0
        finally:
            ledger.close()

    with ThreadPoolExecutor(max_workers=8) as executor:
        sequences = list(executor.map(write, range(total)))

    ledger = AttemptLedger(database)
    try:
        rows = ledger._connection.execute(
            "SELECT sequence FROM visual_attempt_events ORDER BY sequence"
        ).fetchall()
        all_sequences = [row[0] for row in rows]
        assert len(all_sequences) == total * 2
        assert all_sequences == list(range(1, total * 2 + 1))
        assert len({sequence for pair in sequences for sequence in pair}) == total * 2
        assert sum(len(ledger.events(f"does-not-exist-{i}")) for i in range(2)) == 0
        assert sum(
            ledger.consumed_attempts("run-1", f"candidate-{i}") for i in range(total)
        ) == total
    finally:
        ledger.close()


def test_ledger_adds_only_its_table_to_an_existing_run_registry(tmp_path: Path):
    database = tmp_path / "agent_runs.sqlite"
    registry = RunRegistry(database)
    try:
        existing = registry.create_run("existing-thread", "既有任务")
        ledger = AttemptLedger(database)
        try:
            ledger.start(make_attempt())
        finally:
            ledger.close()
        unchanged = registry.get_by_thread_id("existing-thread")
        assert unchanged == existing
        tables = {
            row[0]
            for row in registry._connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert "agent_runs" in tables
        assert "visual_attempt_events" in tables
    finally:
        registry.close()


def test_replay_rejects_malformed_payload_with_context(tmp_path: Path):
    database = tmp_path / "agent_runs.sqlite"
    ledger = AttemptLedger(database)
    ledger.close()
    connection = sqlite3.connect(database)
    try:
        connection.execute("DROP TRIGGER visual_attempt_events_start_identity")
        connection.execute(
            "INSERT INTO visual_attempt_events "
            "(attempt_id, event_kind, payload_json, run_id, candidate_id, request_fingerprint) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("corrupt", "AttemptStarted", "{not-json", "run", "candidate", "f" * 64),
        )
        connection.commit()
    finally:
        connection.close()

    ledger = AttemptLedger(database)
    try:
        with pytest.raises(AttemptLedgerError, match="sequence 1.*AttemptStarted"):
            ledger.events("corrupt")
    finally:
        ledger.close()


def test_replay_rejects_payload_with_unknown_fields(tmp_path: Path):
    database = tmp_path / "agent_runs.sqlite"
    ledger = AttemptLedger(database)
    ledger.close()
    connection = sqlite3.connect(database)
    try:
        payload = make_attempt().model_copy(update={"attempt_id": "corrupt"}).model_dump(
            mode="json", exclude={"sequence"}
        )
        payload["unexpected"] = "tampered"
        connection.execute(
            "INSERT INTO visual_attempt_events "
            "(attempt_id, event_kind, payload_json, run_id, candidate_id, request_fingerprint) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                payload["attempt_id"],
                "AttemptStarted",
                canonical_json(payload),
                payload["run_id"],
                payload["candidate_id"],
                payload["request_fingerprint"],
            ),
        )
        connection.commit()
    finally:
        connection.close()

    ledger = AttemptLedger(database)
    try:
        with pytest.raises(AttemptLedgerError, match="sequence 1.*AttemptStarted"):
            ledger.projection("corrupt")
    finally:
        ledger.close()
