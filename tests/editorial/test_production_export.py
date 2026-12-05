import hashlib
import json
from pathlib import Path

import pytest

from src.editorial import production_export as mod
from src.visual_runtime.artifact_identity import ArtifactBindingError


def sample(tmp_path, monkeypatch):
    root = tmp_path / "review"
    (root / "pages").mkdir(parents=True)
    files = {
        "pages/a.png": b"page a",
        "pages/b.png": b"page b",
        "contact-sheet.png": b"sheet",
    }
    for name, content in files.items():
        (root / name).write_bytes(content)
    hashes = {
        name: hashlib.sha256(content).hexdigest() for name, content in files.items()
    }

    def verify(state, stage):
        assert state["editorial_approvals"][stage] == stage
        return {
            "root": root,
            "files": hashes if stage == "final" else {},
            "binding": stage,
        }

    monkeypatch.setattr(mod, "verified_artifacts", verify)
    state = {
        "run_id": "run-1",
        "workflow_version": "editorial_carousel_v1",
        "publish_package": {
            "topic": "topic",
            "topic_id": "id",
            "angle": "angle",
            "target_group": "readers",
            "core_pain": "pain",
            "title": "original title",
            "cover_copy": "original cover",
            "content": "source",
            "hashtags": ["tag"],
        },
        "r2_output": {
            "compliance_audit": {
                "compliance_status": "fully_compliant",
                "block_publish": False,
                "required_fixes": [],
                "unresolved_claims": [],
            }
        },
        "editorial_copy": {
            "source": {"s1": "source"},
            "draft": {
                "publish_title": "edited title",
                "pages": [
                    {
                        "id": "a",
                        "items": [
                            {"id": "cover", "kind": "title", "text": "edited cover"}
                        ],
                    },
                    {"id": "b", "items": []},
                ],
            },
        },
        "editorial_layout": {
            "status": "ready",
            "qa": {"issues": []},
            "spec": {"pages": [{"id": "a"}, {"id": "b"}]},
        },
        "editorial_result": {"status": "ready", "qa": {"issues": []}},
        "editorial_approvals": {"copy": "copy", "layout": "layout", "final": "final"},
    }
    return state, root


def test_export_is_reproducible_and_preserves_evidence(tmp_path, monkeypatch):
    state, _ = sample(tmp_path, monkeypatch)
    result = mod.export_editorial(state, output_root=tmp_path / "publish")
    manifest = json.loads((result / "manifest.json").read_text())
    assert manifest["workflow_version"] == "editorial_carousel_v1"
    assert manifest["engine"] == "editorial_carousel"
    assert manifest["edited_title"] == "edited title"
    assert manifest["edited_cover"] == "edited cover"
    assert manifest["original_package"] == state["publish_package"]
    assert manifest["approvals"] == state["editorial_approvals"]
    assert manifest["page_order"] == ["a", "b"]
    assert mod.export_editorial(state, output_root=tmp_path / "publish") == result
    (result / "pages/a.png").write_bytes(b"tampered")
    with pytest.raises(ArtifactBindingError):
        mod.export_editorial(state, output_root=tmp_path / "publish")


def test_export_rejects_changed_bytes_and_blocked_r2(tmp_path, monkeypatch):
    state, root = sample(tmp_path, monkeypatch)
    (root / "pages/a.png").write_bytes(b"changed")
    with pytest.raises(Exception):
        mod.export_editorial(state, output_root=tmp_path / "publish")
    state["r2_output"]["compliance_audit"]["block_publish"] = True
    with pytest.raises(ValueError, match="R2"):
        mod.export_editorial(state, output_root=tmp_path / "publish")


def test_writer_retries_without_duplicate_memory(tmp_path, monkeypatch):
    from memory.memory_manager import XHSMemoryManager

    state, _ = sample(tmp_path, monkeypatch)
    state["run_started_at"] = "2026-12-05T12:00:00+08:00"
    state["domain_context"] = {
        "domain": "beauty",
        "subdomain": "skincare",
        "content_intent": "educate",
        "profile_version": "v1",
        "risk_level": "low",
    }
    monkeypatch.setattr(mod, "PUBLISH_ROOT", tmp_path / "publish")
    manager = XHSMemoryManager(tmp_path / "memory.db")

    class Vector:
        def __init__(self):
            self.data = {}
            self.collection = self

        def get(self, ids, include):
            value = self.data.get(ids[0])
            return {
                "ids": ids if value else [],
                "documents": [value[0]] if value else [],
                "metadatas": [value[1]] if value else [],
            }

        def add_content_if_absent(self, *, content_id, embedding_text, metadata):
            self.data.setdefault(content_id, (embedding_text, metadata))

    vector = Vector()
    monkeypatch.setattr(manager, "_create_vector_memory", lambda: vector)
    first = mod.write_editorial_node(state, database_factory=lambda: manager)
    assert first == mod.write_editorial_node(state, database_factory=lambda: manager)
    row = manager.get_content_by_id(first["editorial_content_id"])
    assert row["title"] == "edited title"
    assert row["cover_copy"] == "edited cover"
    assert [Path(p).name for p in row["image_paths"]] == ["a.png", "b.png"]
    assert (
        json.loads(
            (Path(first["editorial_export_path"]) / "manifest.json").read_text()
        )["original_package"]["title"]
        == "original title"
    )
    assert row["metadata"]["workflow_version"] == "editorial_carousel_v1"
    assert "export_manifest" not in row["metadata"]
    assert len(vector.data) == 1
    manager.close()


def test_writer_recovers_after_vector_failure(tmp_path, monkeypatch):
    from memory.memory_manager import XHSMemoryManager

    state, _ = sample(tmp_path, monkeypatch)
    state["run_started_at"] = "2026-12-05T12:00:00+08:00"
    state["domain_context"] = {
        "domain": "beauty",
        "subdomain": "skincare",
        "content_intent": "educate",
        "profile_version": "v1",
        "risk_level": "low",
    }
    monkeypatch.setattr(mod, "PUBLISH_ROOT", tmp_path / "publish")
    manager = XHSMemoryManager(tmp_path / "memory.db")

    class Vector:
        collection = None
        value = None
        fail = True

        def __init__(self):
            self.collection = self

        def get(self, ids, include):
            return {
                "ids": ids if self.value else [],
                "documents": [self.value[0]] if self.value else [],
                "metadatas": [self.value[1]] if self.value else [],
            }

        def add_content_if_absent(self, *, content_id, embedding_text, metadata):
            if self.fail:
                raise RuntimeError("vector unavailable")
            self.value = (embedding_text, metadata)

    vector = Vector()
    monkeypatch.setattr(manager, "_create_vector_memory", lambda: vector)
    with pytest.raises(RuntimeError, match="vector persistence"):
        mod.write_editorial_node(state, database_factory=lambda: manager)
    vector.fail = False
    result = mod.write_editorial_node(state, database_factory=lambda: manager)
    assert (
        manager.get_content_by_id(result["editorial_content_id"])["title"]
        == "edited title"
    )
    assert manager.connect().execute("select count(*) from contents").fetchone()[0] == 1
    assert (
        manager.connect()
        .execute(
            "select count(*) from memory_events where event_type='editorial_vector_recovery_pending'"
        )
        .fetchone()[0]
        == 1
    )
    manager.close()


def test_real_approvals_sqlite_chroma_and_tampering(tmp_path, monkeypatch):
    from memory.memory_manager import XHSMemoryManager
    from memory.vector_memory import XHSVectorMemory
    from src.editorial import production_review as review

    state, _ = sample(tmp_path, monkeypatch)
    monkeypatch.setattr(mod, "verified_artifacts", review.verified_artifacts)
    state.update(
        run_output_dir=str(tmp_path / "run"),
        workflow_version="editorial_carousel_v1",
        editorial_artifacts={},
        editorial_approvals={},
        run_started_at="2026-12-05T12:00:00+08:00",
        domain_context={
            "domain": "beauty",
            "subdomain": "skincare",
            "content_intent": "educate",
            "profile_version": "v1",
            "risk_level": "low",
        },
    )
    base = review.parent_dir(state)
    for stage in ("copy", "layout", "final"):
        directory = base / (stage + "-1")
        directory.mkdir(parents=True)
        (directory / "index.html").write_text("approved preview")
        if stage == "final":
            (directory / "pages").mkdir()
            (directory / "pages/a.png").write_bytes(b"approved-a")
            (directory / "pages/b.png").write_bytes(b"approved-b")
            (directory / "contact-sheet.png").write_bytes(b"approved-sheet")
        sealed = review.seal(state, stage, directory)
        state["editorial_artifacts"][stage] = sealed
        state["editorial_approvals"][stage] = sealed["binding"]
        review.record_decision(
            state, {"answer": "YES", "binding": sealed["binding"], "feedback": ""}
        )
    monkeypatch.setattr(mod, "PUBLISH_ROOT", tmp_path / "publish")
    monkeypatch.setattr(
        "memory.vector_memory.embed_texts",
        lambda texts: [[0.1, 0.2, 0.3] for _ in texts],
    )
    manager = XHSMemoryManager(tmp_path / "memory.db")
    vector = XHSVectorMemory(tmp_path / "chroma")
    monkeypatch.setattr(manager, "_create_vector_memory", lambda: vector)
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: mod.write_editorial_node(
                    state, database_factory=lambda: manager
                ),
                range(2),
            )
        )
    first = results[0]
    assert first == results[1]
    assert len(vector.collection.get(ids=[first["editorial_content_id"]])["ids"]) == 1
    assert manager.connect().execute("select count(*) from contents").fetchone()[0] == 1
    assert (
        Path(first["editorial_export_path"]) / "pages/a.png"
    ).read_bytes() == b"approved-a"
    (base / "final-1/pages/a.png").write_bytes(b"changed")
    with pytest.raises(ValueError):
        mod.write_editorial_node(state, database_factory=lambda: manager)
    manager.close()


def test_rejects_unresolved_qa_even_with_approvals(tmp_path, monkeypatch):
    state, _ = sample(tmp_path, monkeypatch)
    state["editorial_result"]["qa"]["issues"] = [{"message": "unresolved"}]
    with pytest.raises(ValueError, match="QA"):
        mod.export_editorial(state, output_root=tmp_path / "publish")


def test_edited_policy_violation_blocks_clean_r2(tmp_path, monkeypatch):
    state, _ = sample(tmp_path, monkeypatch)
    state["editorial_copy"]["draft"]["pages"][1]["items"] = [
        {"id": "claim", "kind": "text", "text": "百分百有效"}
    ]
    findings = mod.editorial_policy_issues(state["editorial_copy"])
    assert any(
        issue["rule_id"] == "guaranteed_outcome"
        and issue["page_id"] == "b"
        and issue["element_id"] == "claim"
        for issue in findings
    )
    with pytest.raises(ValueError, match="policy"):
        mod.export_editorial(state, output_root=tmp_path / "publish")


def test_original_article_and_hashtags_are_checked(tmp_path, monkeypatch):
    state, _ = sample(tmp_path, monkeypatch)
    state["publish_package"]["hashtags"] = ["百分百有效"]
    with pytest.raises(ValueError, match="policy"):
        mod.export_editorial(state, output_root=tmp_path / "publish")
