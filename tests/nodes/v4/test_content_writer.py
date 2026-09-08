from __future__ import annotations

from pathlib import Path

import pytest

from src.schemas.scene_graph import TextElement
from tests.integration.v4_harness import approved_terminal_state


@pytest.fixture
def v4_terminal_state(tmp_path: Path):
    return approved_terminal_state(tmp_path)


class RecordingManager:
    def __init__(
        self,
        *,
        structured_error: Exception | None = None,
        vector_error: Exception | None = None,
        cleanup_error: Exception | None = None,
        structured_present: bool = True,
        vector_present: bool = True,
    ):
        self.structured_error = structured_error
        self.vector_error = vector_error
        self.cleanup_error = cleanup_error
        self.structured_present = structured_present
        self.vector_present = vector_present
        self.structured = []
        self.vector = []
        self.deleted = []
        self.initialized_with = None

    def init_db(self, schema_path):
        self.initialized_with = schema_path

    def save_generated_content(self, record):
        if self.structured_error is not None:
            raise self.structured_error
        self.structured.append(record)

    def save_embedding_content(self, record):
        if self.vector_error is not None:
            raise self.vector_error
        self.vector.append(record)

    def delete_content_by_id(self, content_id):
        self.deleted.append(content_id)
        if self.cleanup_error is not None:
            raise self.cleanup_error

    def get_content_by_id(self, content_id):
        if self.structured_present and any(
            record.content_id == content_id for record in self.structured
        ):
            return {"content_id": content_id}
        return None

    def get_embedding_content_by_id(self, content_id):
        return self.vector_present and any(
            record.content_id == content_id for record in self.vector
        )


def test_v4_writer_saves_same_record_to_structured_and_vector_memory(v4_terminal_state):
    from src.nodes.v4.content_writer import content_writer_v4_node

    manager = RecordingManager()
    result = content_writer_v4_node(
        v4_terminal_state,
        database_factory=lambda: manager,
    )

    assert result == {"data_writed": True, "current_node": "CONTENT_WRITER"}
    assert manager.initialized_with == "memory/schema.sql"
    assert manager.structured[0] is manager.vector[0]


def test_v4_writer_contextualizes_structured_write_failure(v4_terminal_state):
    from src.nodes.v4.content_writer import content_writer_v4_node

    manager = RecordingManager(structured_error=RuntimeError("sqlite boom"))
    with pytest.raises(RuntimeError, match="structured database sqlite") as error:
        content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)

    assert isinstance(error.value.__cause__, RuntimeError)
    assert str(error.value.__cause__) == "sqlite boom"


def test_v4_writer_compensates_structured_row_when_vector_write_fails(
    v4_terminal_state,
):
    from src.nodes.v4.content_writer import content_writer_v4_node

    manager = RecordingManager(vector_error=RuntimeError("vector boom"))
    with pytest.raises(RuntimeError, match="vector database chromadb") as error:
        content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)

    assert manager.deleted == [manager.structured[0].content_id]
    assert isinstance(error.value.__cause__, RuntimeError)
    assert str(error.value.__cause__) == "vector boom"


def test_v4_writer_preserves_vector_cause_when_compensation_fails(v4_terminal_state):
    from src.nodes.v4.content_writer import content_writer_v4_node

    manager = RecordingManager(
        vector_error=RuntimeError("vector boom"),
        cleanup_error=OSError("cleanup boom"),
    )
    with pytest.raises(RuntimeError, match="compensation delete failed: cleanup boom") as error:
        content_writer_v4_node(v4_terminal_state, database_factory=lambda: manager)

    assert manager.deleted == [manager.structured[0].content_id]
    assert isinstance(error.value.__cause__, RuntimeError)
    assert str(error.value.__cause__) == "vector boom"


def test_v4_writer_does_not_report_success_when_a_store_cannot_confirm_record(
    v4_terminal_state,
):
    from src.nodes.v4.content_writer import content_writer_v4_node

    manager = RecordingManager(vector_present=False)
    result = content_writer_v4_node(
        v4_terminal_state,
        database_factory=lambda: manager,
    )

    assert result == {"data_writed": False, "current_node": "CONTENT_WRITER"}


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
