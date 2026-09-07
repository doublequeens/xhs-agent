"""Shared LangGraph checkpoint lifecycle, independent of either graph version."""

from __future__ import annotations

import atexit
import sqlite3
from pathlib import Path
from threading import Lock

try:
    from langgraph.checkpoint.sqlite import SqliteSaver
except ModuleNotFoundError:  # pragma: no cover - exercised through injection
    SqliteSaver = None

from src.checkpoint_serde import checkpoint_serializer


DEFAULT_CHECKPOINT_PATH = Path("checkpoints.sqlite")
_CHECKPOINTERS: dict[Path, tuple[sqlite3.Connection, object]] = {}
_CHECKPOINTER_LOCK = Lock()
_CHECKPOINT_TABLES = ("checkpoints", "writes", "checkpoint_blobs")


def _create_checkpointer(checkpoint_path=DEFAULT_CHECKPOINT_PATH):
    """Return the process-shared, trusted-serde SQLite checkpointer."""

    if SqliteSaver is None:
        raise ModuleNotFoundError(
            "langgraph.checkpoint.sqlite is required unless create_graph receives a checkpointer."
        )
    resolved_path = Path(checkpoint_path).expanduser().resolve()
    with _CHECKPOINTER_LOCK:
        cached = _CHECKPOINTERS.get(resolved_path)
        if cached is not None:
            return cached[1]

        conn = sqlite3.connect(resolved_path, check_same_thread=False)
        checkpointer = SqliteSaver(conn, serde=checkpoint_serializer())
        checkpointer.setup()
        _CHECKPOINTERS[resolved_path] = (conn, checkpointer)
        return checkpointer


def _existing_checkpoint_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?, ?, ?)",
        _CHECKPOINT_TABLES,
    ).fetchall()
    return [row[0] for row in rows]


def delete_checkpoint_thread(
    thread_id: str, checkpoint_path=DEFAULT_CHECKPOINT_PATH
) -> None:
    """Delete all checkpoints and writes for exactly one thread."""

    _create_checkpointer(checkpoint_path).delete_thread(thread_id)


def delete_all_checkpoints(checkpoint_path=DEFAULT_CHECKPOINT_PATH) -> int:
    """Delete every checkpoint/write row in one transaction."""

    resolved_path = Path(checkpoint_path).expanduser().resolve()
    conn = sqlite3.connect(resolved_path)
    try:
        tables = _existing_checkpoint_tables(conn)
        deleted = 0
        with conn:
            for table in tables:
                if table == "checkpoints":
                    deleted = conn.execute(f"DELETE FROM {table}").rowcount
                else:
                    conn.execute(f"DELETE FROM {table}")
        return deleted
    finally:
        conn.close()


def close_checkpointers(checkpoint_path=None) -> None:
    """Close cached SQLite connections, optionally for one checkpoint path."""

    with _CHECKPOINTER_LOCK:
        if checkpoint_path is None:
            cached_items = list(_CHECKPOINTERS.items())
            _CHECKPOINTERS.clear()
        else:
            resolved_path = Path(checkpoint_path).expanduser().resolve()
            cached = _CHECKPOINTERS.pop(resolved_path, None)
            cached_items = [] if cached is None else [(resolved_path, cached)]

    for _path, (conn, _checkpointer) in cached_items:
        conn.close()


atexit.register(close_checkpointers)


__all__ = [
    "DEFAULT_CHECKPOINT_PATH",
    "_create_checkpointer",
    "close_checkpointers",
    "delete_all_checkpoints",
    "delete_checkpoint_thread",
]
