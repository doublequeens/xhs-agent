"""Regression tests for the neutral checkpoint runtime seam."""

from __future__ import annotations

import sqlite3

import pytest

from src.visual_runtime import checkpointing


def _seed_checkpoint_rows(path, thread_id: str) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO checkpoints(thread_id, checkpoint_ns, checkpoint_id, checkpoint)"
            " VALUES (?, '', 'c1', x'00')",
            (thread_id,),
        )
        conn.execute(
            "INSERT INTO writes(thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel)"
            " VALUES (?, '', 'c1', 't1', 0, 'ch')",
            (thread_id,),
        )


def _count(conn: sqlite3.Connection, table: str, thread_id: str) -> int:
    return conn.execute(
        f"SELECT COUNT(*) FROM {table} WHERE thread_id = ?", (thread_id,)
    ).fetchone()[0]


def test_create_checkpointer_caches_and_uses_trusted_serializer(
    monkeypatch, tmp_path
):
    path = tmp_path / "checkpoints.sqlite"
    serde = object()
    serde_calls = []
    setup_calls = []

    class FakeSqliteSaver:
        def __init__(self, conn, *, serde):
            self.conn = conn
            self.serde = serde

        def setup(self):
            setup_calls.append(self)

    def build_serializer():
        serde_calls.append(True)
        return serde

    monkeypatch.setattr(checkpointing, "SqliteSaver", FakeSqliteSaver)
    monkeypatch.setattr(checkpointing, "checkpoint_serializer", build_serializer)

    first = checkpointing._create_checkpointer(path)
    second = checkpointing._create_checkpointer(path)

    assert first is second
    assert first.serde is serde
    assert serde_calls == [True]
    assert setup_calls == [first]

    checkpointing.close_checkpointers(path)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        first.conn.execute("SELECT 1")


def test_delete_helpers_preserve_targeted_and_all_thread_lifecycle(tmp_path):
    path = tmp_path / "checkpoints.sqlite"
    checkpointer = checkpointing._create_checkpointer(path)
    _seed_checkpoint_rows(path, "t1")
    _seed_checkpoint_rows(path, "t2")

    checkpointing.delete_checkpoint_thread("t1", path)

    with sqlite3.connect(path) as conn:
        assert _count(conn, "checkpoints", "t1") == 0
        assert _count(conn, "writes", "t1") == 0
        assert _count(conn, "checkpoints", "t2") == 1

    deleted = checkpointing.delete_all_checkpoints(path)

    with sqlite3.connect(path) as conn:
        assert deleted == 1
        assert conn.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM writes").fetchone()[0] == 0

    checkpointing.close_checkpointers(path)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        checkpointer.conn.execute("SELECT 1")
