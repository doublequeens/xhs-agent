"""Campaign-only v4 graph entry and frozen-source seed regression tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from src.evaluation.v4_campaign import CampaignCaseV4


class _EntryReached(RuntimeError):
    """Stop a graph invocation once the observable entry node is reached."""


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


@pytest.fixture
def campaign_case(tmp_path: Path) -> CampaignCaseV4:
    root = tmp_path / "case-01"
    root.mkdir()
    source = {
        "domain": "beauty",
        "profile_version": "beauty-v1",
        "focus_keyword": "防晒",
        "topic": "秋季防晒",
        "topic_id": "topic-01",
        "angle": "日常防晒",
        "angle_id": "angle-01",
        "target_group": "敏感肌人群",
        "core_pain": "防晒选择困难",
        "title": "冻结标题",
        "cover_copy": "冻结封面",
        "first_screen_promise": "冻结承诺",
        "content": "冻结正文",
        "hashtags": ["#防晒"],
    }
    source_path = root / "source-contract.json"
    source_bytes = json.dumps(
        source, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    source_path.write_bytes(source_bytes)
    page_path = root / "page-1.png"
    page_bytes = b"frozen-page"
    page_path.write_bytes(page_bytes)
    return CampaignCaseV4.create(
        {
            "case_id": "case-01",
            "domain": "beauty",
            "subdomain": "skincare",
            "topic_fingerprint": "a" * 64,
            "source_contract_path": str(source_path),
            "source_contract_sha256": _sha256(source_bytes),
            "baseline_bundle_path": str(root),
            "baseline_manifest_sha256": "b" * 64,
            "baseline_pages": [
                {
                    "page_id": "page-1",
                    "path": str(page_path),
                    "sha256": _sha256(page_bytes),
                }
            ],
        }
    )


def config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": 10}


def install_content_nodes(monkeypatch, calls: list[str]) -> None:
    """Observe the actual graph's first node without executing visual providers."""

    from src.nodes.v4 import content as v4content

    def content_atomizer(_state):
        calls.append("content_atomizer")
        raise _EntryReached("content_atomizer")

    monkeypatch.setattr(v4content, "content_atomizer_node", content_atomizer)


def test_campaign_graph_starts_at_content_atomizer(monkeypatch, campaign_case):
    """A campaign must bypass the production domain-to-assembler chain."""

    from src.graph_v4 import build_campaign_initial_state, create_graph_v4

    calls: list[str] = []
    install_content_nodes(monkeypatch, calls)
    graph = create_graph_v4(checkpointer=InMemorySaver(), entry_point="content_atomizer")
    with pytest.raises(_EntryReached, match="content_atomizer"):
        graph.invoke(
            build_campaign_initial_state(campaign_case, thread_id="case-01-run"),
            config("case-01-run"),
        )
    assert calls == ["content_atomizer"]


def test_campaign_entry_never_builds_v3_graph(monkeypatch, campaign_case):
    """Campaign routing remains v4-native even when v3 graph construction fails."""

    from src.graph_v4 import build_campaign_initial_state, create_graph_v4

    calls: list[str] = []
    install_content_nodes(monkeypatch, calls)
    monkeypatch.setattr(
        "src.graph.create_graph",
        lambda *args, **kwargs: pytest.fail("v3 graph loaded"),
    )
    graph = create_graph_v4(checkpointer=InMemorySaver(), entry_point="content_atomizer")
    with pytest.raises(_EntryReached, match="content_atomizer"):
        graph.invoke(
            build_campaign_initial_state(campaign_case, thread_id="case-01-run"),
            config("case-01-run"),
        )
    assert calls == ["content_atomizer"]


def test_campaign_seed_uses_the_verified_source_contract_unchanged(campaign_case):
    """The visual-only run receives frozen copy and no v3 run/checkpoint identity."""

    from src.graph_v4 import build_campaign_initial_state

    state = build_campaign_initial_state(campaign_case, thread_id="case-01-run")
    assert state == {
        "run_id": "case-01-run",
        "workflow_version": "llm_scene_v4",
        "run_mode": "shadow",
        "source_run_id": "case-01",
        "candidate_id": "candidate-1",
        "revision_id": "revision-1",
        "revision": 1,
        "publish_package": {
            "domain": "beauty",
            "profile_version": "beauty-v1",
            "focus_keyword": "防晒",
            "topic": "秋季防晒",
            "topic_id": "topic-01",
            "angle": "日常防晒",
            "angle_id": "angle-01",
            "target_group": "敏感肌人群",
            "core_pain": "防晒选择困难",
            "title": "冻结标题",
            "cover_copy": "冻结封面",
            "first_screen_promise": "冻结承诺",
            "content": "冻结正文",
            "hashtags": ["#防晒"],
        },
        "current_node": None,
    }


@pytest.mark.parametrize("mutation", [b"not-json", b'{"title":"incomplete"}'])
def test_campaign_seed_rejects_malformed_or_hash_drifted_source(campaign_case, mutation):
    """The graph must not start from altered or non-publish-package case bytes."""

    from src.graph_v4 import build_campaign_initial_state

    Path(campaign_case.source_contract_path).write_bytes(mutation)
    with pytest.raises(ValueError, match="source contract"):
        build_campaign_initial_state(campaign_case, thread_id="case-01-run")


def test_campaign_seed_rejects_source_outside_declared_bundle(campaign_case, tmp_path):
    """A correctly shaped case cannot point visual-only execution outside its root."""

    from src.graph_v4 import build_campaign_initial_state

    outside = tmp_path / "outside.json"
    outside.write_bytes(Path(campaign_case.source_contract_path).read_bytes())
    forged = CampaignCaseV4.create(
        {
            **campaign_case.model_dump(mode="python", exclude={"canonical_sha256"}),
            "source_contract_path": str(outside),
        }
    )
    with pytest.raises(ValueError, match="contained"):
        build_campaign_initial_state(forged, thread_id="case-01-run")


def test_shadow_writer_binds_the_frozen_case_id_to_its_export(monkeypatch, tmp_path):
    """The shadow manifest source is the campaign case, not a production run ID."""

    from src.nodes.v4 import shadow_writer as shadow_writer_module

    exported: dict[str, object] = {}

    def export(state, *, shadow_root, source_run_id):
        exported.update(
            state=state,
            shadow_root=shadow_root,
            source_run_id=source_run_id,
        )
        return SimpleNamespace(
            bundle_directory=tmp_path / "bundle",
            shadow_manifest={"source_run_id": source_run_id},
        )

    monkeypatch.setattr(shadow_writer_module, "export_v4_shadow_bundle", export)
    result = shadow_writer_module.shadow_writer_node({"source_run_id": "case-01"})

    assert exported["source_run_id"] == "case-01"
    assert result["shadow_manifest_v4"] == {"source_run_id": "case-01"}
