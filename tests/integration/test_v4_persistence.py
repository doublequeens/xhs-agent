from __future__ import annotations

import sqlite3
from pathlib import Path

from memory.embedding import build_embedding_text
from memory.memory_manager import XHSMemoryManager
from memory.novelty_guard import TopicNoveltyGuard
from src.nodes.v4.content_writer import content_writer_v4_node
from tests.integration.v4_harness import approved_terminal_state


CONTENTS_SCHEMA_COLUMNS = (
    "content_id",
    "status",
    "platform",
    "created_at",
    "reviewed_at",
    "published_at",
    "post_id",
    "url",
    "topic_id",
    "topic",
    "angle_id",
    "angle",
    "domain",
    "subdomain",
    "content_intent",
    "profile_version",
    "risk_level",
    "target_group",
    "core_pain",
    "title",
    "cover_copy",
    "content",
    "hashtags_json",
    "content_format",
    "visual_style",
    "card_count",
    "storyboards",
    "image_paths_json",
    "strategy_tags_json",
    "compliance_status",
    "embedding_text",
    "metadata_json",
    "narrative_form",
    "narrative_signature",
    "template_family",
    "frame_plan_signature",
    "density_profile",
    "page_count",
    "direction_signature",
    "design_signature",
    "density_summary",
    "color_summary",
)

EXPECTED_VECTOR_METADATA_KEYS = frozenset(
    {
        "content_id",
        "status",
        "topic",
        "angle",
        "title",
        "target_group",
        "created_at",
        "published_at",
        "performance_level",
        "domain",
        "subdomain",
        "content_intent",
        "profile_version",
        "risk_level",
    }
)


class RecordingVectorMemory:
    def __init__(self) -> None:
        self.upserts: list[dict] = []
        self.queries: list[dict] = []
        self.records: dict[str, dict] = {}

    @property
    def collection(self):
        return self

    def upsert_content(self, *, content_id: str, embedding_text: str, metadata: dict) -> None:
        self.upserts.append(
            {
                "content_id": content_id,
                "embedding_text": embedding_text,
                "metadata": dict(metadata),
            }
        )
        self.records[content_id] = {
            "content_id": content_id,
            "document": embedding_text,
            "metadata": dict(metadata),
            "similarity": 1.0,
        }

    def get(self, *, ids: list[str]) -> dict[str, list[str]]:
        return {"ids": [content_id for content_id in ids if content_id in self.records]}

    def query_similar(
        self,
        *,
        query_text: str,
        domain: str,
        subdomain: str,
        allow_global: bool = False,
        **kwargs,
    ) -> list[dict]:
        self.queries.append(
            {
                "query_text": query_text,
                "domain": domain,
                "subdomain": subdomain,
                "allow_global": allow_global,
                **kwargs,
            }
        )
        return [
            record
            for record in self.records.values()
            if record["metadata"].get("domain") == domain
            and record["metadata"].get("subdomain") == subdomain
        ]


def test_v4_terminal_writes_existing_sqlite_and_vector_schemas(tmp_path: Path):
    state = approved_terminal_state(tmp_path)
    db_path = tmp_path / "xhs_memory.db"
    vector = RecordingVectorMemory()
    manager = XHSMemoryManager(db_path)
    manager._create_vector_memory = lambda: vector

    result = content_writer_v4_node(state, database_factory=lambda: manager)

    assert result == {"data_writed": True, "current_node": "CONTENT_WRITER"}
    row = manager.get_recent_contents(
        domain="beauty", subdomain="skincare", days=1, limit=1
    )[0]
    render_manifest = state["render_manifest_v4"]
    direction = state["visual_direction_plan"]
    design = state["carousel_design_plan_v4"]
    assert row["page_count"] == len(render_manifest.pages)
    assert row["direction_signature"] == direction.canonical_sha256
    assert row["design_signature"] == design.canonical_sha256
    assert row["domain"] == "beauty"
    assert row["subdomain"] == "skincare"

    with sqlite3.connect(db_path) as connection:
        columns = tuple(
            item[1] for item in connection.execute("PRAGMA table_info(contents)")
        )
    assert columns == CONTENTS_SCHEMA_COLUMNS

    assert len(vector.upserts) == 1
    upsert = vector.upserts[0]
    persisted = manager.get_content_by_id(row["content_id"])
    assert persisted is not None
    assert upsert["content_id"] == persisted["content_id"] == row["content_id"]
    assert upsert["embedding_text"] == persisted["embedding_text"]
    package = state["publish_package"]
    expected_embedding_text = " ".join(
        [
            package["topic"],
            package["angle"],
            package["target_group"],
            package["core_pain"],
            package["title"],
            " ".join(package["hashtags"]),
        ]
    )
    assert upsert["embedding_text"] == expected_embedding_text
    assert set(upsert["metadata"]) == EXPECTED_VECTOR_METADATA_KEYS
    assert upsert["metadata"]["domain"] == "beauty"
    assert upsert["metadata"]["subdomain"] == "skincare"

    context = manager.build_memory_context(domain="beauty", subdomain="skincare")
    assert context.recent_visual_signatures == [
        {
            "narrative_form": None,
            "template_family": state["visual_direction_plan"].template_family,
            "frame_plan_signature": [],
            "frame_count": 0,
            "density_profile": [],
            "direction_signature": direction.canonical_sha256,
            "page_count": len(render_manifest.pages),
            "design_signature": design.canonical_sha256,
            "density_summary": row["density_summary"],
        }
    ]

    novelty_result = TopicNoveltyGuard(vector).check_topic_angle(
        topic=package["topic"],
        angle=package["angle"],
        title=package["title"],
        target_group=package["target_group"],
        core_pain=package["core_pain"],
        domain="beauty",
        subdomain="skincare",
        n_results=3,
    )
    assert novelty_result.matched_history[0]["content_id"] == row["content_id"]
    expected_query_text = build_embedding_text(
        topic=package["topic"],
        angle=package["angle"],
        title=package["title"],
        target_group=package["target_group"],
        core_pain=package["core_pain"],
    )
    assert vector.queries == [
        {
            "query_text": expected_query_text,
            "n_results": 3,
            "domain": "beauty",
            "subdomain": "skincare",
            "allow_global": False,
        }
    ]
