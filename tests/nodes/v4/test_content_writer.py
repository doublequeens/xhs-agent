from __future__ import annotations

from pathlib import Path

import pytest

from src.schemas.scene_graph import TextElement
from tests.integration.v4_harness import approved_terminal_state


@pytest.fixture
def v4_terminal_state(tmp_path: Path):
    return approved_terminal_state(tmp_path)


@pytest.fixture
def persistence(tmp_path, monkeypatch):
    from memory.memory_manager import XHSMemoryManager
    from memory.vector_memory import XHSVectorMemory
    monkeypatch.setattr("memory.vector_memory.embed_texts", lambda texts: [[0.1, 0.2, 0.3] for _ in texts])
    vector = XHSVectorMemory(tmp_path / "chroma")
    manager = XHSMemoryManager(tmp_path / "memory.db")
    manager._create_vector_memory = lambda: vector
    return manager, vector


def test_vector_failure_keeps_sql_and_recovery_evidence_then_reconciles(v4_terminal_state, persistence, monkeypatch):
    import sqlite3
    from src.nodes.v4.content_writer import content_writer_v4_node
    manager, vector = persistence
    add = vector.add_content_if_absent
    def committed_then_failed(**kwargs):
        add(**kwargs)
        raise OSError("vector boom")
    monkeypatch.setattr(vector, "add_content_if_absent", committed_then_failed)
    with pytest.raises(RuntimeError) as error:
        content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)
    assert str(error.value.__cause__) == "vector boom"
    with sqlite3.connect(manager.db_path) as connection:
        assert connection.execute("select count(*) from contents").fetchone()[0] == 1
        assert connection.execute("select count(*) from memory_events where event_type='v4_vector_recovery_pending'").fetchone()[0] == 1
    assert content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)["data_writed"]
    assert vector.collection.count() == 1


def test_conflicting_vector_document_fails_without_mutation(v4_terminal_state, persistence):
    from src.nodes.v4.content_writer import content_writer_v4_node
    manager, vector = persistence
    content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)
    item = vector.collection.get(include=["documents", "metadatas"])
    vector.collection.update(ids=item["ids"], documents=["conflict"], embeddings=[[0.1, 0.2, 0.3]])
    with pytest.raises(RuntimeError, match="vector persistence"):
        content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)
    assert vector.collection.get(include=["documents"])["documents"] == ["conflict"]


def test_build_content_record_v4_maps_existing_schema_fields(v4_terminal_state):
    from src.nodes.v4.content_writer import build_content_record_v4

    record = build_content_record_v4(
        v4_terminal_state,
        content_id="content-v4-001",
        created_at="2026-09-04T12:00:00Z",
    )
    package = v4_terminal_state["publish_package"]
    topic = v4_terminal_state["trends"][0]
    pages = v4_terminal_state["carousel_design_plan_v4"].pages
    render_pages = v4_terminal_state["render_manifest_v4"].pages
    direction = v4_terminal_state["visual_direction_plan"]

    assert record.content_id == "content-v4-001"
    assert record.status == "reviewed"
    assert record.created_at == "2026-09-04T12:00:00Z"
    assert record.topic == package["topic"]
    assert record.topic_id == package["topic_id"]
    assert record.angle == package["angle"]
    assert record.angle_id == package["angle_id"]
    assert record.domain == topic.domain
    assert record.subdomain == topic.subdomain
    assert record.content_intent == topic.content_intent
    assert record.profile_version == v4_terminal_state["domain_context"].profile_version
    assert record.risk_level == topic.risk_level
    assert record.target_group == package["target_group"]
    assert record.core_pain == package["core_pain"]
    assert record.title == package["title"]
    assert record.cover_copy == package["cover_copy"]
    assert record.content == package["content"]
    assert record.hashtags == package["hashtags"]
    assert record.content_format == package["content_format"]
    assert record.visual_style == package["visual_style"]
    assert record.page_count == len(render_pages)
    assert record.card_count == record.page_count
    assert record.storyboards == []
    assert record.compliance_status == "fully_compliant"
    assert record.embedding_text == " ".join(
        [
            package["topic"],
            package["angle"],
            package["target_group"],
            package["core_pain"],
            package["title"],
            " ".join(package["hashtags"]),
        ]
    )
    assert record.template_family == direction.template_family
    assert record.direction_signature == direction.canonical_sha256
    assert record.design_signature == v4_terminal_state["carousel_design_plan_v4"].canonical_sha256
    assert record.density_summary == [
        sum(isinstance(element, TextElement) for element in page.scene.elements)
        for page in pages
    ]
    assert record.color_summary == {
        "palette": list(v4_terminal_state["family_tokens"].palette),
        "page_backgrounds": [page.scene.background for page in pages],
    }
    assert record.metadata["workflow_version"] == "llm_scene_v4"
    assert record.metadata["content_contract"] == package["content_contract"]


def test_build_content_record_v4_rejects_changed_page_bytes(v4_terminal_state):
    from src.nodes.v4.content_writer import build_content_record_v4

    page = v4_terminal_state["render_manifest_v4"].pages[0]
    revision_root = v4_terminal_state["artifact_paths"].revision_root
    (revision_root / page.path).write_bytes(b"changed")
    with pytest.raises(Exception, match="sha256"):
        build_content_record_v4(
            v4_terminal_state,
            content_id="content-v4-001",
            created_at="2026-09-04T12:00:00Z",
        )


def test_record_stores_resolvable_verified_page_paths(v4_terminal_state):
    from src.nodes.v4.content_writer import build_content_record_v4

    record = build_content_record_v4(
        v4_terminal_state,
        content_id="content-v4-001",
        created_at="2026-09-04T12:00:00Z",
    )
    assert tuple(Path(path).resolve() for path in record.image_paths) == tuple(
        v4_terminal_state["artifact_paths"].revision_root.joinpath(page.path).resolve()
        for page in v4_terminal_state["render_manifest_v4"].pages
    )
    assert all(Path(path).is_file() for path in record.image_paths)


def test_verified_rendered_paths_v4_rejects_page_symlink(v4_terminal_state):
    from src.nodes.v4.content_writer import verified_rendered_paths_v4

    page = v4_terminal_state["render_manifest_v4"].pages[0]
    page_path = v4_terminal_state["artifact_paths"].revision_root / page.path
    target = page_path.with_name("target.png")
    target.write_bytes(page_path.read_bytes())
    page_path.unlink()
    page_path.symlink_to(target.name)
    with pytest.raises(Exception):
        verified_rendered_paths_v4(v4_terminal_state)


def test_conflicting_sql_content_fails_without_mutation(v4_terminal_state, persistence):
    import sqlite3
    from src.nodes.v4.content_writer import content_writer_v4_node
    manager, vector = persistence
    content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)
    with sqlite3.connect(manager.db_path) as connection:
        connection.execute("update contents set title = 'conflict'")
    with pytest.raises(RuntimeError, match="conflicting or unverifiable structured"):
        content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)
    with sqlite3.connect(manager.db_path) as connection:
        assert connection.execute("select title from contents").fetchone()[0] == "conflict"
    assert vector.collection.count() == 1


def test_vector_confirmation_failure_raises_and_records_recovery(v4_terminal_state, persistence, monkeypatch):
    import sqlite3
    from src.nodes.v4.content_writer import content_writer_v4_node
    manager, vector = persistence
    monkeypatch.setattr(vector.collection, "get", lambda **kwargs: {"ids": [], "documents": [], "metadatas": []})
    with pytest.raises(RuntimeError) as error:
        content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)
    assert "could not be confirmed" in str(error.value.__cause__)
    with sqlite3.connect(manager.db_path) as connection:
        assert connection.execute("select count(*) from memory_events where event_type='v4_vector_recovery_pending'").fetchone()[0] == 1


def test_vector_creation_failure_records_recovery(v4_terminal_state, persistence, monkeypatch):
    import sqlite3
    from src.nodes.v4.content_writer import content_writer_v4_node
    manager, vector = persistence
    def fail():
        raise OSError("vector init boom")
    monkeypatch.setattr(manager, "_create_vector_memory", fail)
    with pytest.raises(RuntimeError) as error:
        content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)
    assert str(error.value.__cause__) == "vector init boom"
    with sqlite3.connect(manager.db_path) as connection:
        assert connection.execute("select count(*) from contents").fetchone()[0] == 1
        assert connection.execute("select count(*) from memory_events where event_type='v4_vector_recovery_pending'").fetchone()[0] == 1
    monkeypatch.setattr(manager, "_create_vector_memory", lambda: vector)
    assert content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)["data_writed"]
    assert vector.collection.count() == 1
