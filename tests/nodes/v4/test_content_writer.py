from __future__ import annotations

from pathlib import Path

import pytest

from src.schemas.scene_graph import TextElement
from tests.integration.v4_harness import approved_terminal_state


@pytest.fixture
def v4_terminal_state(tmp_path: Path):
    return approved_terminal_state(tmp_path)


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
