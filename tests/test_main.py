import importlib
import hashlib
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import get_args

import pytest
from PIL import Image
from langgraph.types import StateSnapshot

from src.domain import DomainName
from src.run_registry import RunRegistry, RunRegistryError


def _load_main(monkeypatch, *, validate_credentials=False):
    models = ModuleType("src.models")
    models.set_default_provider = lambda _provider: None
    models.validate_provider = lambda provider: provider.lower() if provider.lower() in {"glm", "gemini", "deepseek"} else (_ for _ in ()).throw(ValueError("Unsupported provider"))
    graph = ModuleType("src.graph")
    graph.create_graph = lambda: object()
    memory_memory_manager = ModuleType("memory.memory_manager")

    class FakeMemoryManager:
        def __init__(self, *args, **kwargs):
            pass

        def init_db(self, *args, **kwargs):
            pass

    memory_memory_manager.XHSMemoryManager = FakeMemoryManager

    monkeypatch.setitem(sys.modules, "src.models", models)
    monkeypatch.setitem(sys.modules, "src.graph", graph)
    monkeypatch.setitem(sys.modules, "memory.memory_manager", memory_memory_manager)
    sys.modules.pop("main", None)
    loaded = importlib.import_module("main")
    if not validate_credentials:
        monkeypatch.setattr(loaded, "validate_provider_credentials", lambda *_args: None)
    return loaded


@pytest.fixture(autouse=True)
def publish_artifacts_root(monkeypatch, tmp_path):
    from src.publishing import artifacts as publish_artifacts

    root = tmp_path / "outputs" / "publish"
    monkeypatch.setattr(publish_artifacts, "PUBLISH_ROOT", root)


def test_build_thread_id_preserves_explicit_resume_id(monkeypatch):
    main = _load_main(monkeypatch)

    assert main.build_thread_id("existing-conversation") == "existing-conversation"


def test_build_thread_id_generates_fresh_ids(monkeypatch):
    main = _load_main(monkeypatch)
    now = datetime(2026, 7, 3, 10, 30, tzinfo=timezone.utc)

    first = main.build_thread_id(None, now=now)
    second = main.build_thread_id(None, now=now)

    assert first.startswith("xhs_conversation_20260703T103000_")
    assert second.startswith("xhs_conversation_20260703T103000_")
    assert first != second


def test_supported_domains_come_from_domain_name(monkeypatch):
    main = _load_main(monkeypatch)

    assert main.SUPPORTED_DOMAINS == get_args(DomainName)


def test_collect_human_review_returns_explicit_pending_asset_decisions(monkeypatch):
    main = _load_main(monkeypatch)
    answers = iter(["approved", "rejected", "yes"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    result = main.collect_human_review(
        {
            "message": "review",
            "publish_package": {"title": "carousel"},
            "pending_assets": [
                {
                    "decision_id": "pending-1",
                    "provider": "pexels",
                    "decision_binding": {"pending_id": "pending-1", "sha256": "a" * 64},
                },
                {
                    "decision_id": "pending-2",
                    "provider": "unsplash",
                    "decision_binding": {"pending_id": "pending-2", "sha256": "b" * 64},
                },
            ],
        }
    )

    assert result["approved"] is True
    assert result["asset_decisions"] == {
        "pending-1": {
            "decision": "approved",
            "binding": {"pending_id": "pending-1", "sha256": "a" * 64},
            "safety_decisions": {},
        },
        "pending-2": {
            "decision": "rejected",
            "binding": {"pending_id": "pending-2", "sha256": "b" * 64},
            "safety_decisions": {},
        },
    }


def test_collect_human_review_records_each_unknown_safety_decision(monkeypatch):
    main = _load_main(monkeypatch)
    answers = iter(["approved", "no", "yes", "yes"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    binding = {
        "pending_id": "pending-1",
        "slot_id": "slot-1",
        "provider": "pexels",
        "provider_asset_id": "42",
        "requirement_fingerprint": "a" * 64,
        "sha256": "b" * 64,
        "metadata_path": "/tmp/pending-1.json",
    }

    result = main.collect_human_review(
        {
            "message": "review",
            "publish_package": {"title": "carousel"},
            "pending_assets": [
                {
                    "decision_id": "pending-1",
                    "decision_binding": binding,
                    "provider": "pexels",
                    "provider_asset_id": "42",
                    "unresolved_safety_checks": [
                        "has_logo",
                        "allowed_for_publishing",
                    ],
                }
            ],
        }
    )

    assert result["asset_decisions"]["pending-1"] == {
        "decision": "approved",
        "binding": binding,
        "safety_decisions": {
            "has_logo": False,
            "allowed_for_publishing": True,
        },
    }


def test_cli_review_without_pending_assets_routes_directly_to_final_guard(
    monkeypatch,
):
    main = _load_main(monkeypatch)
    review_module = importlib.import_module("src.nodes.node_q_human_review")
    monkeypatch.setattr("builtins.input", lambda _prompt="": "yes")
    resume_payload = main.collect_human_review(
        {
            "message": "review",
            "publish_package": {"title": "carousel"},
            "pending_assets": [],
        }
    )
    monkeypatch.setattr(review_module, "interrupt", lambda _payload: resume_payload)

    result = review_module.human_review_node(
        {
            "publish_package": {"title": "carousel"},
            "asset_manifest": {"items": []},
            "review_round": 0,
            "final_policy_issues": [],
        }
    )

    assert "asset_decisions" not in resume_payload
    assert result["review_status"] == "approved"
    assert review_module.route_after_human_review(result) == "final_policy_guard"


def test_fresh_thread_keeps_new_routing_initial_state(monkeypatch):
    main = _load_main(monkeypatch)
    old_thread_id = "xhs_conversation_database_20260517_01"
    old_state = SimpleNamespace(values={"domain": "beauty"}, next=("trend_scout",))
    empty_state = SimpleNamespace(values={}, next=())

    class FakeGraph:
        def get_state(self, config):
            if config["configurable"]["thread_id"] == old_thread_id:
                return old_state
            return empty_state

    initial_state = {
        "domain": "wellness",
        "focus_keyword": "改善睡眠",
        "domain_context": None,
        "content_policy": None,
    }
    config = main.build_run_config(None)

    current_state, run_input = main.load_run_state(
        FakeGraph(), config, initial_state
    )

    assert config["configurable"]["thread_id"] != old_thread_id
    assert current_state is empty_state
    assert run_input is initial_state


def test_explicit_thread_id_resumes_existing_checkpoint(monkeypatch):
    main = _load_main(monkeypatch)
    existing_state = SimpleNamespace(
        values={
            "domain": "beauty",
            "domain_context": {
                "domain": "beauty",
                "subdomain": "skincare",
                "classification_source": "explicit",
                "classification_confidence": 1,
                "profile_version": "beauty-v1",
                "risk_level": "low",
            },
        },
        next=("trend_scout",),
    )

    class FakeGraph:
        def get_state(self, config):
            assert config["configurable"]["thread_id"] == "existing-conversation"
            return existing_state

    current_state, run_input = main.load_run_state(
        FakeGraph(),
        main.build_run_config("existing-conversation"),
        {"domain": "wellness"},
    )

    assert current_state is existing_state
    assert run_input is None


def test_hydrate_legacy_domain_state_returns_default_beauty_context_once(monkeypatch):
    main = _load_main(monkeypatch)

    with pytest.warns(UserWarning, match="legacy domain checkpoint"):
        updates = main.hydrate_legacy_domain_state({"domain": "beauty"})

    assert updates["domain_context"].domain == "beauty"
    assert updates["domain_context"].subdomain == "skincare"
    assert updates["domain_context"].classification_source == "default"
    assert updates["domain_context"].profile_version == "beauty-v1"
    assert updates["domain_context"].risk_level == "low"
    assert updates["content_policy"].risk_level == "low"
    assert updates["content_policy"].require_evidence_brief is False


def test_hydrate_legacy_domain_state_returns_no_update_for_modern_or_malformed_state(monkeypatch):
    main = _load_main(monkeypatch)

    modern_updates = main.hydrate_legacy_domain_state(
        {
            "domain_context": {
                "domain": "wellness",
                "subdomain": "sleep",
                "classification_source": "explicit",
                "classification_confidence": 1,
                "profile_version": "wellness-v1",
                "risk_level": "medium",
            }
        }
    )
    malformed_updates = main.hydrate_legacy_domain_state(
        {"domain_context": {"domain": "wellness"}}
    )

    assert modern_updates == {}
    assert malformed_updates == {}


def test_load_run_state_hydrates_legacy_checkpoint_via_graph_update(monkeypatch):
    main = _load_main(monkeypatch)
    config = main.build_run_config("existing-conversation")

    legacy_state = SimpleNamespace(values={"domain": "beauty"}, next=("trend_scout",))
    hydrated_values = {
        "domain": "beauty",
        "domain_context": {
            "domain": "beauty",
            "subdomain": "skincare",
            "classification_source": "default",
            "classification_confidence": 1,
            "profile_version": "beauty-v1",
            "risk_level": "low",
        },
        "content_policy": {
            "risk_level": "low",
            "require_evidence_brief": False,
            "require_human_review": True,
        },
    }
    hydrated_state = SimpleNamespace(values=hydrated_values, next=("trend_scout",))
    calls = {"get_state": 0, "update_state": []}

    class FakeGraph:
        def get_state(self, passed_config):
            calls["get_state"] += 1
            if calls["get_state"] == 1:
                return legacy_state
            return hydrated_state

        def update_state(self, passed_config, updates):
            calls["update_state"].append((passed_config, updates))

    with pytest.warns(UserWarning, match="legacy domain checkpoint"):
        current_state, run_input = main.load_run_state(
            FakeGraph(),
            config,
            {"domain": "wellness"},
        )

    assert run_input is None
    assert current_state is hydrated_state
    assert calls["get_state"] == 2
    assert len(calls["update_state"]) == 1
    passed_config, updates = calls["update_state"][0]
    assert passed_config == config
    assert updates["domain_context"].profile_version == "beauty-v1"
    assert updates["content_policy"].risk_level == "low"


def test_load_run_state_hydrates_only_explicit_old_editorial_checkpoint(monkeypatch):
    main = _load_main(monkeypatch)
    config = main.build_run_config("legacy-editorial")
    old_contract = {
        "audience": "通勤女性",
        "trigger_situation": "早上",
        "decision_problem": "怎么护肤",
        "first_screen_promise": "通勤前快速完成三步",
        "screenshot_asset": "清单",
        "proof_asset": "对照",
        "visual_mode": "text_card",
    }
    old_values = {
        "domain_context": {"domain": "beauty"},
        "publish_package": {
            "content_contract": old_contract,
            "title": "旧版卡片",
            "storyboards": [
                {"frame_id": "frame-1", "template": "cover_statement"}
            ],
        },
    }
    old_state = SimpleNamespace(values=old_values, next=("carousel_qa",))
    calls = []

    class FakeGraph:
        def get_state(self, _config):
            if not calls:
                return old_state
            return SimpleNamespace(
                values={**old_values, **calls[-1]},
                next=("content_atomizer",),
            )

        def update_state(self, _config, updates, *, as_node=None):
            assert as_node == "assembler"
            calls.append(updates)

    current_state, run_input = main.load_run_state(
        FakeGraph(), config, {"content_atom_set": None}
    )

    assert run_input is None
    # Migration re-enters after assembler so content_atomizer runs first.
    assert current_state.next == ("content_atomizer",)
    assert calls[0]["legacy_editorial_checkpoint"] is False
    assert calls[0]["editorial_workflow_version"] == "llm_scene_v3"
    # Old visual slots are wiped so the dynamic pipeline re-derives them.
    assert calls[0]["content_atom_set"] is None
    assert calls[0]["visual_direction_plan"] is None
    assert calls[0]["asset_manifest"] is None
    assert calls[0]["render_manifest"] is None
    assert calls[0]["render_qa_result"] is None
    # Content contract / title survive; storyboards are stripped.
    assert calls[0]["publish_package"]["title"] == "旧版卡片"
    assert calls[0]["publish_package"]["content_contract"] is old_contract
    assert "storyboards" not in calls[0]["publish_package"]


def test_load_run_state_preserves_modern_v3_checkpoint_without_resolving_again(
    monkeypatch,
):
    main = _load_main(monkeypatch)
    state = SimpleNamespace(
        values={
            "domain_context": {"domain": "beauty"},
            "editorial_workflow_version": "llm_scene_v3",
            "content_atom_set": {"atoms": [{"atom_id": "title-001"}]},
            "visual_direction_plan": {"page_sequence": [{"page_id": "p-1"}]},
            "asset_manifest": {"items": [{"status": "active"}]},
            "render_manifest": None,
            "run_output_dir": "outputs/render_runs/v3-run",
        },
        next=("visual_director",),
    )
    config = main.build_run_config("modern-v3")

    class FakeGraph:
        def get_state(self, received_config):
            assert received_config == config
            return state

        def update_state(self, _config, _updates):
            raise AssertionError("v3 checkpoint must not be rewritten")

    monkeypatch.setattr(
        "src.asset_resolver.resolver.resolve_asset_directives",
        lambda *_args: pytest.fail("resume must not repeat external resolution"),
    )

    current_state, run_input = main.load_run_state(
        FakeGraph(), config, {}
    )

    assert current_state is state
    assert current_state.next == ("visual_director",)
    assert current_state.values["content_atom_set"] == {
        "atoms": [{"atom_id": "title-001"}]
    }
    assert current_state.values["render_manifest"] is None
    assert run_input is None


def test_clean_v3_checkpoint_with_empty_storyboards_is_not_migrated(monkeypatch):
    main = _load_main(monkeypatch)
    state = SimpleNamespace(
        values={
            "domain_context": {},
            "editorial_workflow_version": "llm_scene_v3",
            "publish_package": {"storyboards": []},
        },
        next=("content_atomizer",),
    )

    class FakeGraph:
        def get_state(self, _config):
            return state

        def update_state(self, _config, _updates):
            raise AssertionError("clean v3 state must not be migrated")

    current_state, run_input = main.load_run_state(
        FakeGraph(), {"configurable": {"thread_id": "clean-v3"}}, {}
    )

    assert current_state is state
    assert run_input is None


def test_legacy_marker_with_storyboards_migrates_to_v3(monkeypatch):
    main = _load_main(monkeypatch)
    values = {
        "domain_context": {},
        "legacy_editorial_checkpoint": True,
        "publish_package": {
            "storyboards": [
                {
                    "frame_id": "frame-1",
                    "role": "cover",
                    "layout": "editorial_cover",
                    "content_blocks": [],
                    "visual_slots": [],
                }
            ],
            "title": "旧版",
        },
    }
    calls = []

    class FakeGraph:
        def get_state(self, _config):
            return SimpleNamespace(
                values={**values, **(calls[-1] if calls else {})},
                next=("content_atomizer",),
            )

        def update_state(self, _config, updates, *, as_node=None):
            assert as_node == "assembler"
            calls.append(updates)

    current_state, _ = main.load_run_state(
        FakeGraph(), {"configurable": {"thread_id": "legacy-marker"}}, {}
    )

    # The stale legacy marker plus storyboards triggers a full v3 migration.
    assert calls[0]["legacy_editorial_checkpoint"] is False
    assert calls[0]["editorial_workflow_version"] == "llm_scene_v3"
    assert calls[0]["publish_package"]["title"] == "旧版"
    assert "storyboards" not in calls[0]["publish_package"]
    assert current_state.values["legacy_editorial_checkpoint"] is False


def test_explicit_modern_v2_old_shape_upgrades_to_v3(monkeypatch):
    main = _load_main(monkeypatch)
    values = {
        "domain_context": {},
        "editorial_workflow_version": "modern_v2",
        "legacy_editorial_checkpoint": True,
        "publish_package": {
            "storyboards": [
                {"frame_id": "frame-1", "template": "cover_statement"}
            ],
            "title": "v2 卡片",
        },
    }
    calls = []

    class FakeGraph:
        def get_state(self, _config):
            return SimpleNamespace(
                values={**values, **(calls[-1] if calls else {})},
                next=("content_atomizer",),
            )

        def update_state(self, _config, updates, *, as_node=None):
            assert as_node == "assembler"
            calls.append(updates)

    current_state, _ = main.load_run_state(
        FakeGraph(), {"configurable": {"thread_id": "v2-old-shape"}}, {}
    )

    # A v2 checkpoint carrying retired storyboards upgrades to v3 (never
    # downgrades), discards the frames, and re-enters at the assembler seam.
    assert calls[0]["editorial_workflow_version"] == "llm_scene_v3"
    assert calls[0]["legacy_editorial_checkpoint"] is False
    assert "storyboards" not in calls[0]["publish_package"]
    assert current_state.values["editorial_workflow_version"] == "llm_scene_v3"
    assert current_state.values["legacy_editorial_checkpoint"] is False


def test_unknown_editorial_version_with_legacy_marker_fails_closed(monkeypatch):
    main = _load_main(monkeypatch)
    state = SimpleNamespace(
        values={
            "domain_context": {},
            "editorial_workflow_version": "attacker_v9",
            "legacy_editorial_checkpoint": True,
            "publish_package": {
                "storyboards": [
                    {"frame_id": "frame-1", "template": "cover_statement"}
                ]
            },
        },
        next=("carousel_qa",),
    )

    class FakeGraph:
        def get_state(self, _config):
            return state

        def update_state(self, *_args, **_kwargs):
            raise AssertionError("unknown versions must not be rewritten")

    with pytest.raises(ValueError, match="unsupported editorial workflow version"):
        main.load_run_state(
            FakeGraph(), {"configurable": {"thread_id": "unknown-version"}}, {}
        )


def test_load_run_state_does_not_replace_present_malformed_domain_context(monkeypatch):
    main = _load_main(monkeypatch)
    malformed_state = SimpleNamespace(
        values={"domain_context": {"domain": "wellness"}},
        next=("trend_scout",),
    )
    config = main.build_run_config("existing-conversation")

    class FakeGraph:
        def get_state(self, passed_config):
            return malformed_state

        def update_state(self, passed_config, updates):
            raise AssertionError("update_state should not be called")

    current_state, run_input = main.load_run_state(
        FakeGraph(),
        config,
        {"domain": "wellness"},
    )

    assert current_state is malformed_state
    assert run_input is None


def valid_publish_package_with_rendered_images(
    tmp_path: Path,
    *,
    domain: str = "beauty",
    subdomain: str = "skincare",
    profile_version: str = "beauty-v1",
    title: str = "通勤底妆指南",
    publish_root: Path | None = None,
    frame_count: int = 5,
) -> dict:
    root = publish_root or tmp_path / "outputs" / "publish"
    image_dir = root / f"20260713-{domain}-{subdomain}-{title}" / "images"
    image_dir.mkdir(parents=True)
    layouts = [
        "editorial_cover",
        "texture_baseline",
        "front_face_zone",
        "saveable_checklist",
        "saveable_reference",
        "decision_tree",
        "three_state_diagnostic",
    ]
    archetypes = [
        "cover",
        "diagnostic",
        "diagnostic",
        "checklist",
        "save",
        "diagnostic",
        "diagnostic",
    ]
    frames = [
        {
            "frame_id": f"frame-{index}",
            "role": "cover" if index == 1 else f"detail-{index}",
            "page_archetype": archetypes[index - 1],
            "headline": title if index == 1 else f"第{index}页",
            "kicker": "通勤护肤",
            "content_blocks": [
                {"block_type": "text", "body": f"第{index}页正文"}
            ],
            "emphasis": [],
            "visual_slots": [],
            "footer": "按肤感微调",
        }
        for index in range(1, frame_count + 1)
    ]
    paths = [
        image_dir
        / (
            "01-cover.png"
            if index == 1
            else f"{index:02d}-{frame['role']}.png"
        )
        for index, frame in enumerate(frames, start=1)
    ]
    for path in paths:
        Image.new("RGB", (1080, 1440), (1, 2, 3)).save(path, "PNG")
    contact_sheet = image_dir / "contact-sheet.png"
    Image.new("RGB", (540, 720), (3, 2, 1)).save(contact_sheet, "PNG")
    pages = [
        {
            "frame_id": frame["frame_id"],
            "role": frame["role"],
            "page_archetype": frame["page_archetype"],
            "template_family": "pink_red",
            "density": "standard",
            "composition_variant": "synthetic-regression",
            "path": str(path),
            "width": 1080,
            "height": 1440,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "probe": {
                "canvas_width": 1080,
                "canvas_height": 1440,
                "safe_margin": 72,
                "text_results": [
                    {
                        "role": role,
                        "text": text,
                        "visible": True,
                        "overflow": False,
                        "ink_clipped": False,
                        "layout_clipped": False,
                        "font_family": "Source Han Serif SC",
                        "font_size": 64,
                        "line_height": 78,
                        "line_count": 1,
                        "x": 100,
                        "y": 100,
                        "width": 600,
                        "height": 80,
                    }
                    for role, text in (
                        ("kicker", frame["kicker"]),
                        ("headline", frame["headline"]),
                        ("footer", frame["footer"]),
                        ("content_blocks[0].body", frame["content_blocks"][0]["body"]),
                    )
                ],
                "asset_results": [],
                "issues": [],
            },
        }
        for frame, path in zip(frames, paths, strict=True)
    ]
    return {
        "focus_keyword": "通勤底妆",
        "focus_keyword_cli_present": True,
        "topic": "通勤底妆不搓泥",
        "topic_id": "topic-commute-base",
        "angle": "按成膜顺序判断",
        "angle_id": "angle-commute-order",
        "target_group": "通勤护肤人群",
        "core_pain": "防晒后底妆搓泥",
        "title": title,
        "content": "body",
        "cover_copy": "先看这张",
        "hashtags": ["#通勤底妆", "#护肤"],
        "storyboards": frames,
        "content_contract": {
            "audience": "通勤护肤人群",
            "trigger_situation": "早高峰上班前",
            "decision_problem": "防晒和底妆如何避免搓泥",
            "first_screen_promise": "通勤前 3 步避开防晒搓泥",
            "screenshot_asset": "防晒与底妆搭配清单",
            "proof_asset": "产品质地实拍",
            "visual_mode": "text_card",
            "content_job": "diagnose_and_adjust",
            "primary_visual_family": "face_zone_map",
            "primary_visual_subject": "face_map",
            "proof_mode": "none",
            "recommended_frame_count": frame_count,
        },
        "domain": domain,
        "subdomain": subdomain,
        "profile_version": profile_version,
        "rendered_image_paths": [str(path) for path in paths],
        "visual_plan": {
            "design_system": "beauty_editorial_v2",
            "template_family": "pink_red",
            "template_selection": {
                "template_family": "pink_red",
                "score": 64,
                "reasons": ["synthetic regression input"],
                "rejected_families": {
                    family: ["synthetic regression input"]
                    for family in (
                        "deep_teal",
                        "soft_pink",
                        "coral_impact",
                        "green_catalog",
                        "white_quote",
                    )
                },
            },
            "narrative_form": "cognitive_correction",
            "content_job": "diagnose_and_adjust",
            "frame_plan": [
                {
                    "frame_id": frame["frame_id"],
                    "role": frame["role"],
                    "page_archetype": frame["page_archetype"],
                    "purpose": frame["headline"],
                    "allowed_density": ["sparse", "standard", "dense"],
                    "asset_roles": [],
                }
                for frame in frames
            ],
            "required_assets": [],
        },
        "asset_manifest": {
            "items": [],
            "search_report": {
                "search_triggered": False,
                "queries": [],
                "provider_reports": [],
                "selection_reasons": {},
            },
        },
        "render_manifest": {
            "pages": pages,
            "fonts": {
                "all_loaded": True,
                "computed_families": [
                    "Source Han Serif SC",
                    "Source Han Sans SC",
                    "Bodoni Moda",
                ],
            },
            "contact_sheet_path": str(contact_sheet),
            "contact_sheet_sha256": hashlib.sha256(contact_sheet.read_bytes()).hexdigest(),
            "contact_sheet_page_sha256": [page["sha256"] for page in pages],
            "source_asset_sha256": {},
        },
        "publish_authorization": {
            "workflow_completed": True,
            "review_status": "approved",
            "final_policy_issues": [],
            "carousel_qa_result": {"passed": True, "issues": []},
            "render_qa_result": {"passed": True, "issues": []},
            "focus_keyword_cli_present": True,
            "focus_keyword": "通勤底妆",
        },
        "expected_artifact_generation": 0,
    }


def _state_snapshot(values: dict, *, next_nodes: tuple[str, ...] = ()) -> StateSnapshot:
    return StateSnapshot(
        values=values,
        next=next_nodes,
        config={},
        metadata=None,
        created_at=None,
        parent_config=None,
        tasks=(),
        interrupts=(),
    )


def completed_state_for_package(package: dict) -> StateSnapshot:
    authorization = package.get("publish_authorization") or {}
    return _state_snapshot(
        {
            "publish_package": package,
            "visual_plan": package.get("visual_plan"),
            "asset_manifest": package.get("asset_manifest"),
            "render_manifest": package.get("render_manifest"),
            "review_status": authorization.get("review_status"),
            "carousel_qa_result": authorization.get("carousel_qa_result"),
            "render_qa_result": authorization.get("render_qa_result"),
            "focus_keyword_cli_present": authorization.get(
                "focus_keyword_cli_present"
            ),
            "focus_keyword": authorization.get("focus_keyword"),
            "editorial_workflow_version": "modern_v2",
            "legacy_editorial_checkpoint": False,
        },
    )


def test_export_publish_package_rejects_paths_outside_package_images(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    monkeypatch.chdir(tmp_path)

    package = valid_publish_package_with_rendered_images(tmp_path)
    outside_path = tmp_path / "outside.png"
    outside_path.write_bytes(b"not part of this package")
    package["rendered_image_paths"][0] = str(outside_path)
    package["render_manifest"]["pages"][0]["path"] = str(outside_path)

    with pytest.raises(ValueError, match="inside outputs/publish|recomputed Final Guard"):
        main.export_publish_package(completed_state_for_package(package))


def test_export_publish_package_requires_valid_domain_metadata(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    monkeypatch.chdir(tmp_path)

    publish_package = {
        "title": "睡眠改善指南",
        "content": "body",
        "cover_copy": "cover",
        "storyboards": [],
        "domain": "wellness",
    }

    with pytest.raises(ValueError, match="publish_package requires valid domain and profile_version metadata"):
        main.export_publish_package(completed_state_for_package(publish_package))


def test_completed_export_injects_state_manifests_before_delegating(
    monkeypatch, tmp_path
):
    main = _load_main(monkeypatch)
    package = valid_publish_package_with_rendered_images(tmp_path)
    package.pop("publish_authorization")
    state_manifests = {
        name: package.pop(name)
        for name in ("visual_plan", "asset_manifest", "render_manifest")
    }
    captured = {}

    class CompletedGraph:
        def get_state(self, _config):
            return _state_snapshot(
                {
                    "review_status": "approved",
                    "final_policy_issues": [],
                    "carousel_qa_result": {"passed": True, "issues": []},
                    "render_qa_result": {"passed": True, "issues": []},
                    "focus_keyword_cli_present": True,
                    "focus_keyword": "通勤底妆",
                    "publish_package": package,
                    **state_manifests,
                    "editorial_workflow_version": "modern_v2",
                    "legacy_editorial_checkpoint": False,
                },
            )

    monkeypatch.setattr(
        main,
        "_export_verified_state_snapshot",
        lambda completed_state: captured.update(completed_state=completed_state),
    )

    assert main.export_completed_publish_package(CompletedGraph(), {}) is True
    captured_values = captured["completed_state"].values
    assert all(
        captured_values[name] is value
        for name, value in state_manifests.items()
    )
    assert "publish_authorization" not in captured_values["publish_package"]


@pytest.mark.parametrize(
    "missing_or_invalid",
    [
        "carousel_qa_result",
        "render_qa_result",
        "focus_keyword_cli_present",
    ],
)
def test_completed_export_requires_explicit_publishability_state(
    monkeypatch, tmp_path, missing_or_invalid
):
    main = _load_main(monkeypatch)
    package = valid_publish_package_with_rendered_images(tmp_path)
    values = {
        "review_status": "approved",
        "final_policy_issues": [],
        "carousel_qa_result": {"passed": True, "issues": []},
        "render_qa_result": {"passed": True, "issues": []},
        "focus_keyword_cli_present": True,
        "focus_keyword": "通勤底妆",
        "publish_package": package,
        "visual_plan": package["visual_plan"],
        "asset_manifest": package["asset_manifest"],
        "render_manifest": package["render_manifest"],
        "editorial_workflow_version": "modern_v2",
        "legacy_editorial_checkpoint": False,
    }
    values.pop(missing_or_invalid)

    class CompletedGraph:
        def get_state(self, _config):
            return _state_snapshot(values)

    assert main.export_completed_publish_package(CompletedGraph(), {}) is False


def test_main_rejects_subdomain_without_domain(monkeypatch):
    main = _load_main(monkeypatch)

    monkeypatch.setattr(
        "sys.argv",
        ["main.py", "--subdomain", "daily_habits"],
    )

    with pytest.raises(SystemExit) as exc_info:
        main.main()

    assert exc_info.value.code == 2


def test_cli_persists_whether_focus_keyword_was_explicitly_present(monkeypatch):
    main = _load_main(monkeypatch)

    without_keyword = main.create_initial_state(main.parse_cli_args([]))
    with_keyword = main.create_initial_state(
        main.parse_cli_args(["--focus_keyword", "防晒搓泥"])
    )

    assert without_keyword["focus_keyword"] == ""
    assert without_keyword["focus_keyword_cli_present"] is False
    assert with_keyword["focus_keyword"] == "防晒搓泥"
    assert with_keyword["focus_keyword_cli_present"] is True


def test_cli_rejects_an_explicit_empty_focus_keyword(monkeypatch):
    main = _load_main(monkeypatch)

    with pytest.raises(SystemExit) as exc_info:
        main.parse_cli_args(["--focus_keyword", ""])

    assert exc_info.value.code == 2


def test_main_rejects_subdomain_outside_domain(monkeypatch):
    main = _load_main(monkeypatch)

    monkeypatch.setattr(
        "sys.argv",
        ["main.py", "--domain", "healthy_lifestyle", "--subdomain", "skincare"],
    )

    with pytest.raises(SystemExit) as exc_info:
        main.main()

    assert exc_info.value.code == 2


def test_collect_domain_confirmation_limits_cli_choices_to_profile_scope(monkeypatch, capsys):
    main = _load_main(monkeypatch)
    inputs = iter(["beauty", "makeup_basics"])
    prompts = []

    def fake_input(prompt):
        prompts.append(prompt)
        return next(inputs)

    monkeypatch.setattr("builtins.input", fake_input)

    selection = main.collect_domain_confirmation(
        {
            "kind": "domain_confirmation",
            "message": "确认领域",
            "context": {"domain": "beauty", "subdomain": "skincare"},
            "allowed_domains": ("beauty",),
            "allowed_subdomains": ("skincare", "makeup_basics"),
        }
    )

    assert selection == {"domain": "beauty", "subdomain": "makeup_basics"}
    assert "('beauty',)" in prompts[0]
    output = capsys.readouterr().out
    assert "skincare, makeup_basics" in output
    assert "haircare" not in output


def test_main_initial_state_defaults_to_interactive(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    captured = {}

    class FakeMemoryManager:
        def __init__(self, *args, **kwargs):
            pass

        def init_db(self, *args, **kwargs):
            pass

    class FakeGraph:
        def get_state(self, _config):
            return SimpleNamespace(values={}, next=())

        def stream(self, *_args, **_kwargs):
            return iter(())

    monkeypatch.setattr(main, "XHSMemoryManager", FakeMemoryManager)
    monkeypatch.setattr(main, "_create_editorial_graph", lambda: FakeGraph())
    monkeypatch.setattr(main, "RUN_REGISTRY_PATH", tmp_path / "agent_runs.sqlite")

    def fake_load_versioned_run(graph, config, initial_state, **_kwargs):
        captured["initial_state"] = initial_state
        return SimpleNamespace(values={}, next=()), initial_state

    monkeypatch.setattr(main, "load_versioned_run", fake_load_versioned_run)
    monkeypatch.setattr("sys.argv", ["main.py", "--focus_keyword", "改善睡眠"])

    main.main()

    assert captured["initial_state"]["interactive"] is True
    assert captured["initial_state"]["content_atom_set"] is None
    assert captured["initial_state"]["visual_direction_plan"] is None
    assert captured["initial_state"]["asset_manifest"] is None
    assert captured["initial_state"]["render_manifest"] is None
    assert captured["initial_state"]["editorial_workflow_version"] == "editorial_carousel_v1"
    assert (
        captured["initial_state"]["creator_profile"].profile_id
        == "commuting_beauty_women_v1"
    )


def test_parse_cli_args_makes_new_resume_and_thread_id_mutually_exclusive(monkeypatch):
    main = _load_main(monkeypatch)

    with pytest.raises(SystemExit) as exc_info:
        main.parse_cli_args(["--new", "--thread-id", "old-thread"])

    assert exc_info.value.code == 2


def test_create_new_v4_run_persists_identity_before_graph_selection(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "agent_runs.sqlite")

    run = main.create_new_v4_run(
        registry,
        thread_id="new-v4",
        focus_keyword="防晒",
    )

    assert run.workflow_version == "llm_scene_v4"
    assert run.run_mode == "production"
    assert run.execution_state == "RUNNING"


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, True), ("0", True), ("1", False)],
)
def test_new_runs_enabled_accepts_only_enabled_values(monkeypatch, value, expected):
    main = _load_main(monkeypatch)
    environ = {} if value is None else {"XHS_AGENT_DISABLE_NEW_RUNS": value}

    assert main.new_runs_enabled(environ) is expected


@pytest.mark.parametrize("value", ["", "true", "2", " 1", "01"])
def test_new_runs_enabled_rejects_invalid_values_before_new_state(monkeypatch, value):
    main = _load_main(monkeypatch)

    with pytest.raises(RunRegistryError, match="XHS_AGENT_DISABLE_NEW_RUNS must be 0 or 1"):
        main.new_runs_enabled({"XHS_AGENT_DISABLE_NEW_RUNS": value})


def test_disable_new_runs_blocks_creation_without_registry_mutation(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry_path = tmp_path / "runs.sqlite"
    monkeypatch.setattr(main, "RUN_REGISTRY_PATH", registry_path)
    monkeypatch.setenv("XHS_AGENT_DISABLE_NEW_RUNS", "1")
    monkeypatch.setattr("sys.argv", ["main.py", "--new"])
    monkeypatch.setattr(main, "build_thread_id", lambda *_args, **_kwargs: pytest.fail("kill switch must run before thread-id generation"))

    with pytest.raises(SystemExit) as stopped:
        main.main()

    assert stopped.value.code == 1
    registry = RunRegistry(registry_path)
    try:
        assert registry.list_recent(20) == []
    finally:
        registry.close()


def test_disable_new_runs_does_not_block_v4_resume(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "runs.sqlite")
    run = registry.create_run(
        "resume-v4",
        workflow_version="llm_scene_v4",
        execution_state="INTERRUPTED_RETRYABLE",
    )
    monkeypatch.setenv("XHS_AGENT_DISABLE_NEW_RUNS", "1")

    resumed = main.select_run(
        registry,
        main.parse_cli_args(["--resume", run.thread_id]),
    )

    assert resumed == (run.thread_id, False)
    assert registry.get_by_thread_id(run.thread_id).execution_state == "INTERRUPTED_RETRYABLE"


def test_disable_new_runs_blocks_interactive_new_without_registry_mutation(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "runs.sqlite")
    registry.create_run("existing-v4", workflow_version="llm_scene_v4")
    monkeypatch.setenv("XHS_AGENT_DISABLE_NEW_RUNS", "1")
    monkeypatch.setattr(main, "build_thread_id", lambda *_args, **_kwargs: pytest.fail("kill switch must run before thread-id generation"))

    with pytest.raises(RunRegistryError, match="new production runs are disabled"):
        main.select_run(
            registry,
            main.parse_cli_args([]),
            input_fn=lambda _prompt: "n",
        )

    assert len(registry.list_recent(20)) == 1


def test_disable_new_runs_blocks_no_resumable_fallback_without_registry_mutation(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "runs.sqlite")
    monkeypatch.setenv("XHS_AGENT_DISABLE_NEW_RUNS", "1")
    monkeypatch.setattr(main, "build_thread_id", lambda *_args, **_kwargs: pytest.fail("kill switch must run before thread-id generation"))

    with pytest.raises(RunRegistryError, match="new production runs are disabled"):
        main.select_run(registry, main.parse_cli_args([]))

    assert registry.list_recent(20) == []


def test_disable_new_runs_keeps_runs_listing_available(monkeypatch, tmp_path, capsys):
    main = _load_main(monkeypatch)
    registry_path = tmp_path / "runs.sqlite"
    registry = RunRegistry(registry_path)
    registry.create_run("existing-v4", "通勤防晒", workflow_version="llm_scene_v4")
    registry.close()
    monkeypatch.setattr(main, "RUN_REGISTRY_PATH", registry_path)
    monkeypatch.setenv("XHS_AGENT_DISABLE_NEW_RUNS", "1")
    monkeypatch.setattr(main, "XHSMemoryManager", lambda *_args: pytest.fail("--runs must not construct memory"))
    monkeypatch.setattr(main, "_create_v4_graph", lambda: pytest.fail("--runs must not build graph"))
    monkeypatch.setattr("sys.argv", ["main.py", "--runs"])

    main.main()

    assert "通勤防晒" in capsys.readouterr().out


def test_removed_workflow_selectors_are_rejected(monkeypatch):
    main = _load_main(monkeypatch)

    with pytest.raises(SystemExit):
        main.parse_cli_args(["--visual-workflow", "llm_scene_v3"])
    with pytest.raises(SystemExit):
        main.parse_cli_args(["--shadow-v4-from", "12"])


def test_resume_of_historical_row_fails_before_mutating_it(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "agent_runs.sqlite")
    run = registry.create_run(
        "old-v3",
        workflow_version="llm_scene_v3",
        status="interrupted",
    )
    before = registry.get_by_thread_id(run.thread_id)

    with pytest.raises(RunRegistryError, match="unsupported production workflow_version"):
        main.select_run(registry, main.parse_cli_args(["--resume", run.thread_id]))

    assert registry.get_by_thread_id(run.thread_id) == before


def test_default_selection_shows_business_summary_and_reuses_chosen_thread(monkeypatch, tmp_path, capsys):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "agent_runs.sqlite")
    older = registry.create_run("thread-older", "旧关键词")
    chosen = registry.create_run("thread-newer", "通勤防晒")
    registry.update_run(
        chosen.thread_id,
        execution_state="INTERRUPTED_RETRYABLE",
        title="防晒后底妆卡粉怎么办",
    )
    args = main.parse_cli_args([])

    selection = main.select_run(registry, args, input_fn=lambda _prompt: str(chosen.run_id))

    assert selection == (chosen.thread_id, False)
    assert registry.get_by_thread_id(chosen.thread_id).status == "interrupted"
    assert older.focus_keyword in capsys.readouterr().out


def test_default_selection_accepts_n_and_q(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "agent_runs.sqlite")
    registry.create_run("thread-existing", "通勤防晒")
    args = main.parse_cli_args([])

    new_selection = main.select_run(registry, args, input_fn=lambda _prompt: "n")
    quit_selection = main.select_run(registry, args, input_fn=lambda _prompt: "q")

    assert new_selection is not None and new_selection[1] is True
    assert registry.get_by_thread_id(new_selection[0]).status == "running"
    assert quit_selection is None


def test_resume_accepts_run_id_or_full_thread_id(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "agent_runs.sqlite")
    run = registry.create_run("full-thread-id", "通勤防晒")
    registry.update_run(run.thread_id, execution_state="INTERRUPTED_RETRYABLE")

    assert main.select_run(registry, main.parse_cli_args(["--resume", str(run.run_id)])) == (run.thread_id, False)
    registry.update_run(run.thread_id, execution_state="INTERRUPTED_RETRYABLE")
    assert main.select_run(registry, main.parse_cli_args(["--resume", run.thread_id])) == (run.thread_id, False)


@pytest.mark.parametrize("execution_state", ["FAILED_FATAL", "INTERRUPTED_EXHAUSTED", "COMPLETED"])
def test_v4_explicit_resume_rejects_non_resumable_execution_states(
    monkeypatch, tmp_path, execution_state
):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "agent_runs.sqlite")
    run = registry.create_run(
        f"v4-{execution_state}",
        workflow_version="llm_scene_v4",
        execution_state=execution_state,
    )

    with pytest.raises(RunRegistryError, match="cannot be resumed"):
        main.select_run(registry, main.parse_cli_args(["--resume", run.thread_id]))

    assert registry.get_by_thread_id(run.thread_id).execution_state == execution_state


def test_v4_resume_uses_execution_state_and_preserves_waiting_human(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "agent_runs.sqlite")
    retry = registry.create_run(
        "v4-retry",
        workflow_version="llm_scene_v4",
        execution_state="INTERRUPTED_RETRYABLE",
    )
    waiting = registry.create_run(
        "v4-waiting",
        workflow_version="llm_scene_v4",
        execution_state="WAITING_HUMAN",
    )

    assert main.select_run(registry, main.parse_cli_args(["--resume", retry.thread_id])) == (
        retry.thread_id,
        False,
    )
    assert registry.get_by_thread_id(retry.thread_id).execution_state == "INTERRUPTED_RETRYABLE"

    assert main.select_run(
        registry,
        main.parse_cli_args(
            ["--resume", waiting.thread_id, "--review-reference", "reference.json"]
        ),
    ) == (
        waiting.thread_id,
        False,
    )
    waiting_after = registry.get_by_thread_id(waiting.thread_id)
    assert waiting_after.execution_state == "WAITING_HUMAN"
    assert waiting_after.status == "awaiting_review"


def test_resume_prefers_exact_numeric_thread_id_over_run_id_collision(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "agent_runs.sqlite")
    unrelated = registry.create_run("thread-unrelated", "旧任务")
    numeric_thread = registry.create_run("1", "数字线程")
    registry.update_run(unrelated.thread_id, execution_state="INTERRUPTED_RETRYABLE")
    registry.update_run(numeric_thread.thread_id, execution_state="INTERRUPTED_RETRYABLE")

    selection = main.select_run(registry, main.parse_cli_args(["--resume", "1"]))

    assert selection == (numeric_thread.thread_id, False)
    assert registry.get_by_thread_id(numeric_thread.thread_id).status == "interrupted"
    assert registry.get_by_thread_id(unrelated.thread_id).status == "interrupted"


def test_bare_resume_uses_interactive_recovery_list(monkeypatch, tmp_path, capsys):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "agent_runs.sqlite")
    run = registry.create_run("thread-resume", "通勤防晒")

    selection = main.select_run(
        registry,
        main.parse_cli_args(["--resume"]),
        input_fn=lambda _prompt: str(run.run_id),
    )

    assert selection == (run.thread_id, False)
    assert "可恢复的任务" in capsys.readouterr().out


def test_extract_run_updates_prefers_publish_package_then_first_trend(monkeypatch):
    main = _load_main(monkeypatch)

    assert main.extract_run_updates(
        {"trends": [{"topic": "防晒后底妆卡粉"}]}, "trend_scout"
    ) == {"topic_summary": "防晒后底妆卡粉", "last_node": "trend_scout"}

    assert main.extract_run_updates(
        {
            "domain_context": {"domain": "beauty", "subdomain": "skincare"},
            "publish_package": {"title": "通勤底妆指南", "topic": "防晒后底妆卡粉"},
            "trends": [{"topic": "不应覆盖"}],
        },
        "TEXT_CARD_RENDERER",
    ) == {
        "domain": "beauty", "subdomain": "skincare", "title": "通勤底妆指南",
        "topic_summary": "防晒后底妆卡粉", "last_node": "TEXT_CARD_RENDERER",
    }


def test_backfill_legacy_run_uses_checkpoint_summary_only_when_values_exist(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "agent_runs.sqlite")

    main.backfill_legacy_run(registry, "empty-thread", SimpleNamespace(values={}, next=("trend_scout",)))
    main.backfill_legacy_run(
        registry,
        "legacy-thread",
        SimpleNamespace(
            values={"domain": "beauty", "trends": [{"topic": "通勤防晒"}]},
            next=(),
        ),
    )

    assert registry.get_by_thread_id("empty-thread") is None
    run = registry.get_by_thread_id("legacy-thread")
    assert run is not None
    assert run.status == "running"
    assert run.domain == "beauty"
    assert run.topic_summary == "通勤防晒"


def test_runs_exits_before_memory_manager_or_graph(monkeypatch, tmp_path, capsys):
    main = _load_main(monkeypatch)
    registry_path = tmp_path / "agent_runs.sqlite"
    registry = RunRegistry(registry_path)
    registry.create_run("thread-existing", "通勤防晒")
    registry.close()
    monkeypatch.setattr(main, "RUN_REGISTRY_PATH", registry_path)
    monkeypatch.setattr(main, "XHSMemoryManager", lambda *_args: pytest.fail("memory should not be constructed"))
    monkeypatch.setattr("sys.argv", ["main.py", "--runs"])

    main.main()

    assert "通勤防晒" in capsys.readouterr().out


def test_runs_verbose_prints_full_ids_and_limits_output_to_twenty(monkeypatch, tmp_path, capsys):
    main = _load_main(monkeypatch)
    registry_path = tmp_path / "agent_runs.sqlite"
    registry = RunRegistry(registry_path)
    thread_ids = [f"thread-{index}-{'x' * 40}" for index in range(21)]
    for thread_id in thread_ids:
        registry.create_run(thread_id, "通勤防晒")
    registry.close()
    monkeypatch.setattr(main, "RUN_REGISTRY_PATH", registry_path)
    monkeypatch.setattr(main, "XHSMemoryManager", lambda *_args: pytest.fail("memory should not be constructed"))
    monkeypatch.setattr("sys.argv", ["main.py", "--runs", "--verbose"])

    main.main()

    output = capsys.readouterr().out
    assert output.count("ID：") == 20
    assert thread_ids[0] not in output
    assert thread_ids[-1] in output


def test_stream_syncs_last_node_and_summary_before_clean_export(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "agent_runs.sqlite")
    run = registry.create_run("stream-thread", "通勤防晒")

    class FakeGraph:
        def stream(self, _run_input, config):
            assert config["configurable"]["thread_id"] == run.thread_id
            yield {"title_ranker": {}}

        def get_state(self, _config):
            return SimpleNamespace(
                values={"current_node": "TITLE_RANKER", "trends": [{"topic": "防晒后底妆卡粉"}]},
                next=(),
            )

    monkeypatch.setattr(main, "export_completed_publish_package", lambda *_args: True)
    assert main.stream_graph_until_stop(
        FakeGraph(), {}, main.build_run_config(run.thread_id), registry=registry, thread_id=run.thread_id
    ) is True

    updated = registry.get_by_thread_id(run.thread_id)
    assert updated.status == "running"
    assert updated.last_node == "title_ranker"
    assert updated.topic_summary == "防晒后底妆卡粉"


def test_main_marks_timeout_interrupted_with_truncated_reason(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    path = tmp_path / "agent_runs.sqlite"
    registry = RunRegistry(path)
    run = registry.create_run("timeout-thread", "通勤防晒")
    registry.close()
    monkeypatch.setattr(main, "RUN_REGISTRY_PATH", path)
    monkeypatch.setattr(main, "select_run", lambda *_args, **_kwargs: (run.thread_id, False))
    monkeypatch.setattr(main, "XHSMemoryManager", lambda *_args: SimpleNamespace(init_db=lambda *_: None))
    monkeypatch.setattr(main, "_create_v4_graph", lambda: SimpleNamespace(
        update_state=lambda *_args: None,
        get_state=lambda _config: SimpleNamespace(
            values={"domain_context": {"domain": "beauty"}, "trends": []},
            next=("node",),
        )
    ))
    monkeypatch.setattr(
        main, "stream_graph_until_stop",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(TimeoutError("request timed out")),
    )
    monkeypatch.setattr("sys.argv", ["main.py"])

    with pytest.raises(SystemExit) as exc_info:
        main.main()

    assert exc_info.value.code == 1
    check = RunRegistry(path)
    assert check.get_by_thread_id(run.thread_id).status == "interrupted"
    assert check.get_by_thread_id(run.thread_id).error_summary == "TimeoutError: request timed out"
    check.close()


def test_v4_waiting_resume_marks_missing_selected_graph_fatal(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    path = tmp_path / "agent_runs.sqlite"
    registry = RunRegistry(path)
    run = registry.create_run(
        "v4-waiting-missing-graph",
        workflow_version="llm_scene_v4",
        execution_state="WAITING_HUMAN",
    )
    registry.close()

    monkeypatch.setattr(main, "RUN_REGISTRY_PATH", path)
    monkeypatch.setattr(
        main,
        "_create_v4_graph",
        lambda: (_ for _ in ()).throw(
            ModuleNotFoundError("No module named 'src.graph_v4'")
        ),
    )
    monkeypatch.setattr("sys.argv", ["main.py", "--thread-id", run.thread_id])

    with pytest.raises(SystemExit) as exc_info:
        main.main()

    assert exc_info.value.code == 1
    check = RunRegistry(path)
    failed = check.get_by_thread_id(run.thread_id)
    assert failed.execution_state == "FAILED_FATAL"
    assert failed.error_summary == "ModuleNotFoundError: No module named 'src.graph_v4'"
    check.close()


def test_v4_waiting_resume_marks_checkpoint_bootstrap_failure_retryable(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    path = tmp_path / "agent_runs.sqlite"
    registry = RunRegistry(path)
    run = registry.create_run(
        "v4-waiting-bootstrap-error",
        workflow_version="llm_scene_v4",
        execution_state="WAITING_HUMAN",
    )
    registry.close()

    class FailingMemoryManager:
        def __init__(self, *_args, **_kwargs):
            raise RuntimeError("memory bootstrap failed")

    monkeypatch.setattr(main, "RUN_REGISTRY_PATH", path)
    monkeypatch.setattr(main, "_create_v4_graph", lambda: SimpleNamespace(get_state=lambda _c: SimpleNamespace(
        values={"content_provider": "glm", "review_provider": "deepseek"}, next=("node",))))
    monkeypatch.setattr(main, "XHSMemoryManager", FailingMemoryManager)
    monkeypatch.setattr("sys.argv", ["main.py", "--thread-id", run.thread_id])

    with pytest.raises(SystemExit) as exc_info:
        main.main()

    assert exc_info.value.code == 1
    check = RunRegistry(path)
    failed = check.get_by_thread_id(run.thread_id)
    assert failed.execution_state == "INTERRUPTED_RETRYABLE"
    assert failed.error_summary == "RuntimeError: memory bootstrap failed"
    check.close()


def test_v4_waiting_resume_rejects_invalid_reference_and_preserves_waiting_state(
    monkeypatch, tmp_path
):
    main = _load_main(monkeypatch)
    path = tmp_path / "agent_runs.sqlite"
    registry = RunRegistry(path)
    missing_reference_run = registry.create_run(
        "v4-waiting-missing-reference",
        workflow_version="llm_scene_v4",
        execution_state="WAITING_HUMAN",
    )
    invalid_reference_run = registry.create_run(
        "v4-waiting-invalid-reference",
        workflow_version="llm_scene_v4",
        execution_state="WAITING_HUMAN",
    )
    registry.close()
    invalid_reference = tmp_path / "invalid-reference.json"
    invalid_reference.write_text("{}", encoding="utf-8")

    state = SimpleNamespace(
        values={
            "publish_package": {"title": "待审核"},
            "review_status": None,
        },
        next=("human_review",),
    )

    class FakeGraph:
        def get_state(self, _config):
            return state

    class MemoryManager:
        def __init__(self, *_args, **_kwargs):
            pass

        def init_db(self, *_args, **_kwargs):
            pass

    monkeypatch.setattr(main, "RUN_REGISTRY_PATH", path)
    monkeypatch.setattr(main, "_create_v4_graph", lambda: FakeGraph())
    monkeypatch.setattr(main, "XHSMemoryManager", MemoryManager)
    cases = (
        (
            [
                "--resume",
                invalid_reference_run.thread_id,
                "--review-reference",
                str(invalid_reference),
            ],
            invalid_reference_run.thread_id,
        ),
    )
    for argv, thread_id in cases:
        monkeypatch.setattr("sys.argv", ["main.py", *argv])
        with pytest.raises(SystemExit) as exc_info:
            main.main()

        assert exc_info.value.code == 1
        check = RunRegistry(path)
        waiting = check.get_by_thread_id(thread_id)
        assert waiting.execution_state == "WAITING_HUMAN"
        assert "reference" in waiting.error_summary.lower()
        check.close()


def test_review_interrupt_remains_awaiting_review_when_input_stops(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "agent_runs.sqlite")
    run = registry.create_run("review-thread", "通勤防晒")

    class Interrupt:
        value = {"kind": "publish_review", "message": "请审核", "publish_package": {"title": "标题"}}

    class FakeGraph:
        def stream(self, *_args, **_kwargs):
            yield {"__interrupt__": [Interrupt()]}

        def get_state(self, _config):
            return SimpleNamespace(values={"review_status": None}, next=("human_review",))

    monkeypatch.setattr(
        main, "collect_interrupt_response",
        lambda _payload: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    with pytest.raises(KeyboardInterrupt):
        main.stream_graph_until_stop(
            FakeGraph(), {}, main.build_run_config(run.thread_id), registry=registry, thread_id=run.thread_id
        )
    assert registry.get_by_thread_id(run.thread_id).status == "awaiting_review"


def test_v4_terminal_export_false_is_retryable_with_actionable_error(
    monkeypatch, tmp_path
):
    main = _load_main(monkeypatch)
    path = tmp_path / "agent_runs.sqlite"
    registry = RunRegistry(path)
    run = registry.create_run(
        "v4-terminal-export-false",
        workflow_version="llm_scene_v4",
        execution_state="RUNNING",
    )
    registry.close()
    state = SimpleNamespace(
        values={
            "domain_context": {"domain": "beauty"},
            "publish_package": {"title": "终态导出失败"},
        },
        next=(),
    )

    class FakeGraph:
        def get_state(self, _config):
            return state

    class MemoryManager:
        def __init__(self, *_args, **_kwargs):
            pass

        def init_db(self, *_args, **_kwargs):
            pass

    monkeypatch.setattr(main, "RUN_REGISTRY_PATH", path)
    monkeypatch.setattr(main, "_create_v4_graph", lambda: FakeGraph())
    monkeypatch.setattr(main, "XHSMemoryManager", MemoryManager)
    monkeypatch.setattr(main, "export_completed_publish_package", lambda *_args: False)
    monkeypatch.setattr("sys.argv", ["main.py", "--thread-id", run.thread_id])

    main.main()

    check = RunRegistry(path)
    failed = check.get_by_thread_id(run.thread_id)
    assert failed.execution_state == "INTERRUPTED_RETRYABLE"
    assert failed.error_summary == main.PUBLISH_EXPORT_RETRYABLE_ERROR
    check.close()


@pytest.mark.parametrize("workflow_version", ["llm_scene_v4"])
def test_stream_completion_export_false_uses_version_aware_lifecycle(
    monkeypatch, tmp_path, workflow_version
):
    main = _load_main(monkeypatch)
    path = tmp_path / "agent_runs.sqlite"
    registry = RunRegistry(path)
    run = registry.create_run(
        f"{workflow_version}-stream-export-false",
        workflow_version=workflow_version,
        execution_state="RUNNING",
    )
    registry.close()
    state = SimpleNamespace(
        values={
            "domain_context": {"domain": "beauty"},
            "publish_package": {"title": "流式导出失败"},
        },
        next=("next-node",),
    )

    class FakeGraph:
        def get_state(self, _config):
            return state

        def update_state(self, *_args):
            pass

        def stream(self, *_args, **_kwargs):
            if False:
                yield {}

    class MemoryManager:
        def __init__(self, *_args, **_kwargs):
            pass

        def init_db(self, *_args, **_kwargs):
            pass

    monkeypatch.setattr(main, "RUN_REGISTRY_PATH", path)
    monkeypatch.setattr(main, "_create_v4_graph", lambda: FakeGraph())
    monkeypatch.setattr(main, "XHSMemoryManager", MemoryManager)
    monkeypatch.setattr(main, "export_completed_publish_package", lambda *_args: False)
    monkeypatch.setattr("sys.argv", ["main.py", "--thread-id", run.thread_id])

    main.main()

    check = RunRegistry(path)
    finished = check.get_by_thread_id(run.thread_id)
    assert finished.execution_state == "INTERRUPTED_RETRYABLE"
    assert finished.error_summary == main.PUBLISH_EXPORT_RETRYABLE_ERROR
    check.close()


def test_legacy_thread_id_backfills_only_real_checkpoints(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / "agent_runs.sqlite")
    active = SimpleNamespace(values={"trends": [{"topic": "防晒后底妆卡粉"}]}, next=("title_ranker",))
    terminal = SimpleNamespace(values={"publish_package": {"title": "通勤底妆指南"}}, next=())
    empty = SimpleNamespace(values={}, next=())

    main.backfill_legacy_run(registry, "active-legacy", active)
    main.backfill_legacy_run(registry, "terminal-legacy", terminal)
    main.backfill_legacy_run(registry, "empty-legacy", empty)

    assert registry.get_by_thread_id("active-legacy").status == "running"
    assert registry.get_by_thread_id("active-legacy").topic_summary == "防晒后底妆卡粉"
    assert registry.get_by_thread_id("terminal-legacy").status == "running"
    assert registry.get_by_thread_id("empty-legacy") is None


def _args(**over):
    base = dict(
        domain=None, subdomain=None, new=False, resume=None, thread_id=None,
        runs=False, verbose=False, clear=None, clear_all=False, yes=False,
        focus_keyword=None, topic_num=10, provider=None,
    )
    base.update(over)
    return SimpleNamespace(**base)


def test_clear_single_deletes_registry_row_and_checkpoint(monkeypatch):
    main = _load_main(monkeypatch)
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        registry = RunRegistry(Path(td) / "agent_runs.sqlite")
        registry.create_run("thread-1", "kw")
        registry.create_run("thread-2", "kw")
        deleted = []
        monkeypatch.setattr(main, "delete_checkpoint_thread", lambda tid, _p=None: deleted.append(tid))

        n = main.clear_runs(registry, _args(clear="thread-1"), checkpoint_path=Path(td) / "cp.sqlite")

        assert n == 1
        assert deleted == ["thread-1"]
        assert registry.get_by_thread_id("thread-1") is None
        assert registry.get_by_thread_id("thread-2") is not None
        registry.close()


def test_clear_all_with_yes_wipes_everything(monkeypatch):
    main = _load_main(monkeypatch)
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        registry = RunRegistry(Path(td) / "agent_runs.sqlite")
        registry.create_run("t1", "kw")
        registry.create_run("t2", "kw")
        deleted = []
        monkeypatch.setattr(main, "delete_checkpoint_thread", lambda tid, _p=None: deleted.append(tid))
        monkeypatch.setattr(main, "delete_all_checkpoints", lambda _p=None: 0)

        n = main.clear_runs(registry, _args(clear_all=True, yes=True), checkpoint_path=Path(td) / "cp.sqlite")

        assert n == 2
        assert sorted(deleted) == ["t1", "t2"]
        assert registry.list_recent() == []
        registry.close()


def test_clear_all_cancel_keeps_runs(monkeypatch):
    main = _load_main(monkeypatch)
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        registry = RunRegistry(Path(td) / "agent_runs.sqlite")
        registry.create_run("t1", "kw")
        deleted = []
        monkeypatch.setattr(main, "delete_checkpoint_thread", lambda tid, _p=None: deleted.append(tid))
        answers = iter(["n"])

        n = main.clear_runs(
            registry,
            _args(clear_all=True),
            checkpoint_path=Path(td) / "cp.sqlite",
            input_fn=lambda _p="": next(answers),
        )

        assert n == 0
        assert deleted == []
        assert len(registry.list_recent()) == 1
        registry.close()


def test_clear_unknown_run_raises(monkeypatch):
    main = _load_main(monkeypatch)
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        registry = RunRegistry(Path(td) / "agent_runs.sqlite")
        with pytest.raises(main.RunRegistryError):
            main.clear_runs(registry, _args(clear="nope"), checkpoint_path=Path(td) / "cp.sqlite")
        registry.close()


def test_parse_cli_args_clear_flags_are_mutually_exclusive(monkeypatch):
    main = _load_main(monkeypatch)
    with pytest.raises(SystemExit):
        main.parse_cli_args(["--clear", "1", "--new"])
    with pytest.raises(SystemExit):
        main.parse_cli_args(["--clear-all", "--runs"])
    with pytest.raises(SystemExit):
        main.parse_cli_args(["--clear-all", "--clear", "1"])
    with pytest.raises(SystemExit):
        main.parse_cli_args(["--yes"])
    # valid combinations parse cleanly
    ns = main.parse_cli_args(["--clear", "3"])
    assert ns.clear == "3" and ns.clear_all is False
    ns = main.parse_cli_args(["--clear-all", "--yes"])
    assert ns.clear_all is True and ns.yes is True


def test_v4_review_cli_help_and_conflicts_are_additive(monkeypatch, capsys):
    main = _load_main(monkeypatch)
    with pytest.raises(SystemExit):
        main.parse_cli_args(["--help"])
    help_text = capsys.readouterr().out
    assert "--review-materialize" in help_text
    assert "--review-submit" in help_text
    assert "--review-verify" in help_text

    assert main.parse_cli_args(["--review-show", "run-1"]).review_show == "run-1"
    with pytest.raises(SystemExit):
        main.parse_cli_args(["--review-show", "run-1", "--runs"])
    with pytest.raises(SystemExit):
        main.parse_cli_args(["--review-show", "run-1", "--verbose"])
    with pytest.raises(SystemExit):
        main.parse_cli_args(["--review-submit", "run-1"])
    with pytest.raises(SystemExit):
        main.parse_cli_args(["--review-verify", "run-1"])
    with pytest.raises(SystemExit):
        main.parse_cli_args(["--review-intent", "intent.json"])


def test_v4_review_cli_requires_v4_run_and_only_shows_local_workspace(tmp_path, monkeypatch):
    main = _load_main(monkeypatch)
    workspace_root = tmp_path / "review"
    workspace_root.mkdir()
    (workspace_root / "index.html").write_text("<html></html>", encoding="utf-8")
    workspace = SimpleNamespace(root=workspace_root)
    registry = RunRegistry(tmp_path / "runs.sqlite")
    registry.create_run(
        "v4-thread",
        workflow_version="llm_scene_v4",
        status="awaiting_review",
        execution_state="WAITING_HUMAN",
    )
    output: list[str] = []
    loaded = []
    result = main.run_v4_review_cli(
        main.parse_cli_args(["--review-show", "v4-thread"]),
        registry,
        workspace_loader=lambda run: loaded.append(run.thread_id) or workspace,
        output_fn=output.append,
    )
    assert result is workspace
    assert loaded == ["v4-thread"]
    assert output == [(workspace_root / "index.html").as_uri()]
    assert str(tmp_path) not in output[0].replace((workspace_root / "index.html").as_uri(), "")

    registry.create_run("v3-thread", workflow_version="llm_scene_v3")
    with pytest.raises(main.RunRegistryError, match="llm_scene_v4"):
        main.run_v4_review_cli(
            main.parse_cli_args(["--review-show", "v3-thread"]),
            registry,
            workspace_loader=lambda run: (_ for _ in ()).throw(AssertionError("must not load")),
            output_fn=output.append,
        )
    registry.close()


def test_v4_review_cli_accepts_waiting_shadow_run(tmp_path, monkeypatch):
    main = _load_main(monkeypatch)
    workspace_root = tmp_path / "review"
    workspace_root.mkdir()
    (workspace_root / "index.html").write_text("<html></html>", encoding="utf-8")
    workspace = SimpleNamespace(root=workspace_root)
    registry = RunRegistry(tmp_path / "runs.sqlite")
    registry.create_run(
        "shadow-thread",
        workflow_version="llm_scene_v4",
        run_mode="shadow",
        status="awaiting_review",
        execution_state="WAITING_HUMAN",
    )
    loaded = []
    result = main.run_v4_review_cli(
        main.parse_cli_args(["--review-show", "shadow-thread"]),
        registry,
        workspace_loader=lambda run: loaded.append(run.run_mode) or workspace,
    )
    assert result is workspace
    assert loaded == ["shadow"]
    registry.create_run(
        "running-thread",
        workflow_version="llm_scene_v4",
        execution_state="RUNNING",
    )
    with pytest.raises(main.RunRegistryError, match="WAITING_HUMAN"):
        main.run_v4_review_cli(
            main.parse_cli_args(["--review-show", "running-thread"]),
            registry,
            workspace_loader=lambda _run: workspace,
        )
    registry.close()


def test_v4_review_cli_submit_and_verify_use_same_apis_without_graph_or_memory(tmp_path, monkeypatch):
    main = _load_main(monkeypatch)
    workspace_root = tmp_path / "review"
    workspace_root.mkdir()
    (workspace_root / "index.html").write_text("<html></html>", encoding="utf-8")
    workspace = SimpleNamespace(root=workspace_root)
    inputs = object()
    registry = RunRegistry(tmp_path / "runs.sqlite")
    registry.create_run(
        "v4-thread",
        workflow_version="llm_scene_v4",
        status="awaiting_review",
        execution_state="WAITING_HUMAN",
    )
    intent_path = tmp_path / "intent.json"
    intent_path.write_text('{"action":"APPROVE"}', encoding="utf-8")
    from src.schemas.v4.review import HumanReviewDecisionReferenceV4

    reference = HumanReviewDecisionReferenceV4.create(
        run_id="run-1",
        candidate_id="candidate-1",
        revision_id="revision-1",
        decision_id="decision-1",
        workspace_reference_sha256="a" * 64,
        decision_raw_sha256="b" * 64,
        decision_canonical_sha256="c" * 64,
    )
    calls = []

    class Result:
        def __init__(self, value):
            self.reference = value

    def submitter(workspace_value, inputs_value, intent):
        calls.append(("submit", workspace_value, inputs_value, intent))
        return Result(reference)

    output: list[str] = []
    args = main.parse_cli_args(
        ["--review-submit", "v4-thread", "--review-intent", str(intent_path)]
    )
    main.run_v4_review_cli(
        args,
        registry,
        workspace_loader=lambda run: (workspace, inputs),
        submitter=submitter,
        output_fn=output.append,
    )
    assert calls[0][0] == "submit"
    assert '"decision_id":"decision-1"' in output[0]

    reference_path = tmp_path / "reference.json"
    reference_path.write_text(reference.model_dump_json(), encoding="utf-8")
    checked = SimpleNamespace(
        run_id="run-1",
        candidate_id="candidate-1",
        revision_id="revision-1",
        decision_id="decision-1",
        canonical_sha256="d" * 64,
        action="APPROVE",
    )
    verify_calls = []

    def decision_loader(workspace_value, reference_value):
        return checked

    def verifier(decision, reference_value, workspace_value, inputs_value):
        verify_calls.append((decision, reference_value, workspace_value, inputs_value))
        return decision

    verify_output: list[str] = []
    main.run_v4_review_cli(
        main.parse_cli_args(
            ["--review-verify", "v4-thread", "--review-reference", str(reference_path)]
        ),
        registry,
        workspace_loader=lambda run: (workspace, inputs),
        decision_loader=decision_loader,
        verifier=verifier,
        output_fn=verify_output.append,
    )
    assert verify_calls[0][0] is checked
    assert '"action":"APPROVE"' in verify_output[0]
    registry.close()


def test_v4_human_review_interrupt_requires_local_cli(monkeypatch):
    main = _load_main(monkeypatch)

    with pytest.raises(main.V4ReviewRequired) as pending:
        main.collect_interrupt_response({"kind": "v4_human_review", "workspace_index": "review/index.html"})
    assert pending.value.payload["workspace_index"] == "review/index.html"


def test_export_dispatches_v4_terminal_state_to_v4_exporter(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    calls = []

    class FakeState:
        values = {
            "final_policy_attestation_v4": object(),
            "publish_package": {"title": "v4 标题"},
        }

    class FakeGraph:
        def get_state(self, _config):
            return FakeState()

    import src.publishing.v4_artifacts as v4_artifacts

    monkeypatch.setattr(
        v4_artifacts,
        "export_v4_publish_package",
        lambda values: calls.append(dict(values)),
    )
    assert main.export_completed_publish_package(FakeGraph(), {}) is True
    assert len(calls) == 1 and "publish_package" in calls[0]


def test_provider_configuration_is_pinned_and_backfilled(monkeypatch):
    main = _load_main(monkeypatch)
    args = main.parse_cli_args([])
    pinned, updates = main.resolve_provider_configuration(args, {
        'content_provider': 'gemini', 'review_provider': 'glm', 'drafts': ['kept']
    })
    assert pinned == ('gemini', 'glm')
    assert updates == {}
    args = main.parse_cli_args(['--provider', 'deepseek'])
    with pytest.raises(RunRegistryError, match='content_provider.*gemini'):
        main.resolve_provider_configuration(args, {'content_provider': 'gemini'})
    args = main.parse_cli_args(['--review-provider', 'gemini'])
    pinned, updates = main.resolve_provider_configuration(args, {'drafts': ['kept']})
    assert pinned == ('glm', 'gemini')
    assert updates == {'content_provider': 'glm', 'review_provider': 'gemini'}


def test_credentials_validate_both_provider_keys(monkeypatch):
    main = _load_main(monkeypatch, validate_credentials=True)
    monkeypatch.delenv('ZHIPUAI_API_KEY', raising=False)
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    with pytest.raises(ValueError, match='ZHIPUAI_API_KEY.*DEEPSEEK_API_KEY.*GEMINI_API_KEY'):
        main.validate_provider_credentials('glm', 'deepseek')
    monkeypatch.setenv('ZHIPUAI_API_KEY', 'test')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'test')
    with pytest.raises(ValueError, match='GEMINI_API_KEY'):
        main.validate_provider_credentials('glm', 'deepseek')
    monkeypatch.setenv('GEMINI_API_KEY', 'test')
    main.validate_provider_credentials('glm', 'deepseek')


def test_new_v5_experiment_does_not_create_registry_row(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / 'registry.sqlite')
    monkeypatch.setenv('XHS_V5_SHADOW', '1')
    with pytest.raises(RunRegistryError, match='v5.*unsupported'):
        main.select_run(registry, main.parse_cli_args(['--new']))
    assert registry.list_recent() == []


def test_extract_updates_prefers_completed_node(monkeypatch):
    main = _load_main(monkeypatch)
    assert main.extract_run_updates({'current_node': 'TITLE_RANKER'}, 'decision_engine')['last_node'] == 'decision_engine'


def test_resume_restores_and_persists_provider_configuration(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    path = tmp_path / 'runs.sqlite'
    registry = RunRegistry(path)
    run = registry.create_run('legacy-config')
    registry.close()
    values = {'drafts': ['unchanged'], 'content_provider': 'gemini'}
    events = []

    class Graph:
        def get_state(self, _config):
            return SimpleNamespace(values=values.copy(), next=('r1_reflector',))
        def update_state(self, _config, updates):
            events.append(('update', updates.copy()))
            values.update(updates)

    monkeypatch.setattr(main, 'RUN_REGISTRY_PATH', path)
    monkeypatch.setattr(main, '_create_v4_graph', lambda: Graph())
    monkeypatch.setattr(main, 'set_default_provider', lambda p: events.append(('default', p)))
    monkeypatch.setattr(main, 'validate_provider_credentials', lambda *p: events.append(('validate', p)))
    monkeypatch.setattr(main, 'stream_graph_until_stop', lambda *_a, **_k: events.append(('stream', values.copy())) or None)
    monkeypatch.setattr(sys, 'argv', ['main.py', '--resume', run.thread_id, '--review-provider', 'glm'])
    main.main()
    assert events == [('validate', ('gemini', 'glm')), ('default', 'gemini'),
                      ('update', {'review_provider': 'glm'}), ('stream', values)]
    assert values['drafts'] == ['unchanged']


@pytest.mark.parametrize('flag', ['--resume', '--thread-id'])
def test_resume_missing_checkpoint_never_starts_new_run(monkeypatch, tmp_path, capsys, flag):
    main = _load_main(monkeypatch)
    path = tmp_path / 'runs.sqlite'
    registry = RunRegistry(path)
    run = registry.create_run('missing-checkpoint')
    registry.close()
    monkeypatch.setattr(main, 'RUN_REGISTRY_PATH', path)
    monkeypatch.setattr(main, '_create_v4_graph', lambda: SimpleNamespace(get_state=lambda _c: SimpleNamespace(values={}, next=())))
    monkeypatch.setattr(sys, 'argv', ['main.py', flag, run.thread_id])
    with pytest.raises(SystemExit):
        main.main()
    assert 'checkpoint 不存在' in capsys.readouterr().out


@pytest.mark.parametrize('node_name', ['node_h_r1_reflector', 'node_i_r2_compliance'])
def test_review_nodes_use_persisted_provider(monkeypatch, node_name):
    module = importlib.import_module(f'src.nodes.{node_name}')
    seen = []
    class ReachedModel(Exception):
        pass
    def get_model(provider):
        seen.append(provider)
        raise ReachedModel()
    monkeypatch.setattr(module, 'get_model', get_model)
    monkeypatch.setattr(module, 'compose_prompt_for_state', lambda *_: 'test')
    monkeypatch.setattr(module, 'serialize_prompt_value', str)
    r1 = SimpleNamespace(content_candidate=SimpleNamespace(narrative_plan=None))
    r2 = SimpleNamespace(content_snapshot={})
    state = {'decision_output': SimpleNamespace(normalized_input=SimpleNamespace(r1_input=r1, r2_input=r2)), 'review_provider': 'gemini'}
    if node_name == 'node_i_r2_compliance':
        monkeypatch.setattr(module, '_find_deterministic_policy_issues', lambda *_: [])
        monkeypatch.setattr(module, '_find_unresolved_claims', lambda *_: [])
        node = module.r2_compliance_node
    else:
        node = module.r1_reflector_node
    with pytest.raises(ReachedModel):
        node(state)
    assert seen == ['gemini']


def test_existing_v4_resume_ignores_v5_new_run_environment(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / 'runs.sqlite')
    run = registry.create_run('v4-existing')
    monkeypatch.setenv('XHS_V5_SHADOW', '1')
    monkeypatch.setenv('XHS_V5_SHADOW_WORKFLOW', 'llm_scene_v5')
    assert main.select_run(registry, main.parse_cli_args(['--resume', run.thread_id])) == (run.thread_id, False)


def test_v5_waiting_run_reports_unsupported_not_review_reference(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / 'runs.sqlite')
    run = registry.create_run('v5-waiting', workflow_version='llm_scene_v5', execution_state='WAITING_HUMAN')
    with pytest.raises(RunRegistryError, match='unsupported production workflow_version'):
        main.select_run(registry, main.parse_cli_args(['--resume', run.thread_id]))


@pytest.mark.parametrize('waiting', [False, True])
def test_resume_provider_conflict_preserves_registry_and_skips_memory(monkeypatch, tmp_path, waiting):
    main = _load_main(monkeypatch)
    path = tmp_path / 'runs.sqlite'
    registry = RunRegistry(path)
    run = registry.create_run('conflicting-provider', execution_state='WAITING_HUMAN' if waiting else 'INTERRUPTED_RETRYABLE', error_summary='prior error')
    before = registry.get_by_thread_id(run.thread_id)
    registry.close()
    memory_calls = []
    state = SimpleNamespace(values={'content_provider': 'gemini', 'review_provider': 'deepseek'}, next=('human_review',) if waiting else ('node',))
    monkeypatch.setattr(main, 'RUN_REGISTRY_PATH', path)
    monkeypatch.setattr(main, '_create_v4_graph', lambda: SimpleNamespace(get_state=lambda _c: state))
    monkeypatch.setattr(main, 'XHSMemoryManager', lambda *_a: memory_calls.append('opened'))
    monkeypatch.setattr(main, '_read_v4_review_reference', lambda _p: SimpleNamespace(model_dump=lambda **_: {}))
    argv = ['main.py', '--resume', run.thread_id, '--provider', 'glm']
    if waiting:
        argv += ['--review-reference', str(tmp_path / 'reference.json')]
    monkeypatch.setattr(sys, 'argv', argv)
    with pytest.raises(SystemExit):
        main.main()
    check = RunRegistry(path)
    assert check.get_by_thread_id(run.thread_id) == before
    assert memory_calls == []


def test_missing_checkpoint_resume_preserves_registry_and_skips_memory(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    path = tmp_path / 'runs.sqlite'
    registry = RunRegistry(path)
    run = registry.create_run('missing-safe', execution_state='INTERRUPTED_RETRYABLE', error_summary='original')
    before = registry.get_by_thread_id(run.thread_id)
    registry.close()
    calls = []
    monkeypatch.setattr(main, 'RUN_REGISTRY_PATH', path)
    monkeypatch.setattr(main, '_create_v4_graph', lambda: SimpleNamespace(get_state=lambda _c: SimpleNamespace(values={}, next=())))
    monkeypatch.setattr(main, 'XHSMemoryManager', lambda *_a: calls.append('memory'))
    monkeypatch.setattr(sys, 'argv', ['main.py', '--resume', run.thread_id])
    with pytest.raises(SystemExit):
        main.main()
    check = RunRegistry(path)
    assert check.get_by_thread_id(run.thread_id) == before
    assert calls == []


def test_verified_approval_continues_without_model_keys(monkeypatch, tmp_path):
    main = _load_main(monkeypatch, validate_credentials=True)
    for key in ('ZHIPUAI_API_KEY', 'DEEPSEEK_API_KEY', 'GEMINI_API_KEY'):
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / 'runs.sqlite'
    registry = RunRegistry(path)
    run = registry.create_run('approved', execution_state='WAITING_HUMAN')
    registry.close()
    state = SimpleNamespace(values={'content_provider': 'glm', 'review_provider': 'deepseek'}, next=('human_review',))
    monkeypatch.setattr(main, 'RUN_REGISTRY_PATH', path)
    monkeypatch.setattr(main, '_create_v4_graph', lambda: SimpleNamespace(get_state=lambda _c: state))
    monkeypatch.setattr(main, '_read_v4_review_reference', lambda _p: SimpleNamespace(model_dump=lambda **_: {}))
    monkeypatch.setattr(main, 'run_v4_review_cli', lambda *_a, **_k: SimpleNamespace(action='APPROVE'))
    calls = []
    monkeypatch.setattr(main, 'stream_graph_until_stop', lambda *_a, **_k: calls.append('resumed') or None)
    monkeypatch.setattr(sys, 'argv', ['main.py', '--resume', run.thread_id, '--review-reference', str(tmp_path / 'reference.json')])
    main.main()
    assert calls == ['resumed']


def test_verified_revision_requires_credentials_before_resume(monkeypatch, tmp_path):
    main = _load_main(monkeypatch, validate_credentials=True)
    for key in ('ZHIPUAI_API_KEY', 'DEEPSEEK_API_KEY', 'GEMINI_API_KEY'):
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / 'runs.sqlite'
    registry = RunRegistry(path)
    run = registry.create_run('revision', execution_state='WAITING_HUMAN', error_summary='prior')
    before = registry.get_by_thread_id(run.thread_id)
    registry.close()
    state = SimpleNamespace(values={'content_provider': 'glm', 'review_provider': 'deepseek'}, next=('human_review',))
    monkeypatch.setattr(main, 'RUN_REGISTRY_PATH', path)
    monkeypatch.setattr(main, '_create_v4_graph', lambda: SimpleNamespace(get_state=lambda _c: state))
    monkeypatch.setattr(main, '_read_v4_review_reference', lambda _p: SimpleNamespace(model_dump=lambda **_: {}))
    monkeypatch.setattr(main, 'run_v4_review_cli', lambda *_a, **_k: SimpleNamespace(action='VISIBLE_COPY_EDIT'))
    calls = []
    monkeypatch.setattr(main, 'stream_graph_until_stop', lambda *_a, **_k: calls.append('resumed'))
    monkeypatch.setattr(sys, 'argv', ['main.py', '--resume', run.thread_id, '--review-reference', str(tmp_path / 'reference.json')])
    with pytest.raises(SystemExit):
        main.main()
    check = RunRegistry(path)
    assert check.get_by_thread_id(run.thread_id) == before
    assert calls == []


def test_unverified_approval_never_resumes_without_credentials(monkeypatch, tmp_path):
    main = _load_main(monkeypatch, validate_credentials=True)
    path = tmp_path / 'runs.sqlite'
    registry = RunRegistry(path)
    run = registry.create_run('forged', execution_state='WAITING_HUMAN')
    registry.close()
    state = SimpleNamespace(values={'content_provider': 'glm', 'review_provider': 'deepseek'}, next=('human_review',))
    monkeypatch.setattr(main, 'RUN_REGISTRY_PATH', path)
    monkeypatch.setattr(main, '_create_v4_graph', lambda: SimpleNamespace(get_state=lambda _c: state))
    monkeypatch.setattr(main, '_read_v4_review_reference', lambda _p: SimpleNamespace(model_dump=lambda **_: {'action': 'APPROVE'}))
    def reject(*_a, **_k):
        raise RunRegistryError('forged reference')
    monkeypatch.setattr(main, 'run_v4_review_cli', reject)
    calls = []
    monkeypatch.setattr(main, 'stream_graph_until_stop', lambda *_a, **_k: calls.append('resumed'))
    monkeypatch.setattr(sys, 'argv', ['main.py', '--resume', run.thread_id, '--review-reference', str(tmp_path / 'reference.json')])
    with pytest.raises(SystemExit):
        main.main()
    assert calls == []
    check = RunRegistry(path)
    assert check.get_by_thread_id(run.thread_id).execution_state == 'WAITING_HUMAN'


def test_runtime_failure_records_graph_task_error_node(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    path = tmp_path / 'runs.sqlite'
    registry = RunRegistry(path)
    run = registry.create_run('task-error', execution_state='INTERRUPTED_RETRYABLE', last_node='decision_engine')
    registry.close()
    state = SimpleNamespace(values={'content_provider': 'glm', 'review_provider': 'deepseek'}, next=('r1_reflector',), tasks=(SimpleNamespace(name='r1_reflector', error=RuntimeError('failed')),))
    monkeypatch.setattr(main, 'RUN_REGISTRY_PATH', path)
    monkeypatch.setattr(main, '_create_v4_graph', lambda: SimpleNamespace(get_state=lambda _c: state))
    monkeypatch.setattr(main, 'stream_graph_until_stop', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('failed')))
    monkeypatch.setattr(sys, 'argv', ['main.py', '--resume', run.thread_id])
    with pytest.raises(SystemExit):
        main.main()
    check = RunRegistry(path)
    failed = check.get_by_thread_id(run.thread_id)
    assert failed.last_node == 'r1_reflector'
    assert failed.error_summary == 'RuntimeError: failed'


def test_terminal_review_reprompts_and_preflights_before_response(monkeypatch):
    main = _load_main(monkeypatch)
    import src.review.terminal as terminal
    info = {'preview_uri': 'file:///verified/preview.html', 'binding': {'hash': 'ok'},
            'aesthetic': {'passed': False, 'issues': ['contrast']}}
    monkeypatch.setattr(terminal, 'prepare_review', lambda *_: info)
    monkeypatch.setattr(terminal, 'build_resume_response', lambda state, kind, answer, feedback, binding: {
        'intent': {'action': 'AESTHETIC_OVERRIDE', 'rationale': 'accepted'}, 'terminal_binding': binding})
    answers = iter(['maybe', 'YES'])
    output = []
    preflight = []
    response = main.collect_v4_terminal_review({}, 'v4_human_review', input_fn=lambda _: next(answers),
        output_fn=output.append, interactive=True, credential_preflight=lambda *args: preflight.append(args))
    assert response['intent']['action'] == 'AESTHETIC_OVERRIDE'
    assert not preflight
    assert any('file:///verified/preview.html' in line for line in output)
    assert any('contrast' in line for line in output)
    assert any('接受' in line for line in output)


def test_select_waiting_run_without_reference(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    registry = RunRegistry(tmp_path / 'runs.sqlite')
    run = registry.create_run('waiting', execution_state='WAITING_HUMAN')
    assert main.select_run(registry, main.parse_cli_args(['--resume', run.thread_id])) == ('waiting', False)


def test_copy_review_required_on_v4_initial_state(monkeypatch):
    main = _load_main(monkeypatch)
    assert main.create_initial_state(main.parse_cli_args(['--new']), workflow_version='llm_scene_v4')['copy_review_required_v4'] is True


@pytest.mark.parametrize("cancel_error", [EOFError, KeyboardInterrupt])
def test_terminal_copy_checkpoint_cancel_and_resume(monkeypatch, tmp_path, cancel_error):
    main = _load_main(monkeypatch)
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import START, END, StateGraph
    from src.schemas.v4.agent_state import AgentStateV4
    from src.nodes.v4 import copy_review
    monkeypatch.setattr(copy_review, 'COPY_REVIEW_ROOT', tmp_path / 'copy')
    builder = StateGraph(AgentStateV4)
    builder.add_node('copy_review', copy_review.copy_review_node)
    builder.add_edge(START, 'copy_review')
    builder.add_edge('copy_review', END)
    graph = builder.compile(checkpointer=MemorySaver())
    config = {'configurable': {'thread_id': 'copy'}}
    state = {'run_id': 'copy', 'candidate_id': 'candidate-1', 'revision_id': 'revision-1',
             'run_mode': 'production', 'copy_review_required_v4': True,
             'publish_package': {'title': '标题', 'cover_copy': '封面', 'content': '正文', 'hashtags': ['护肤']}}
    registry = RunRegistry(tmp_path / 'runs.sqlite')
    registry.create_run('copy')
    monkeypatch.setattr(main, 'export_completed_publish_package', lambda *_: True)
    def cancel(_):
        raise cancel_error
    assert main.stream_graph_until_stop(graph, state, config, registry=registry, thread_id='copy',
        input_fn=cancel, interactive=True) is None
    assert registry.get_by_thread_id('copy').execution_state == 'WAITING_HUMAN'
    assert not graph.get_state(config).values.get('copy_review_approval_v4')
    assert main.stream_graph_until_stop(graph, None, config, registry=registry, thread_id='copy',
        input_fn=lambda _: 'YES', interactive=True,
        resume_updates={'review_provider': 'gemini'}) is True
    assert graph.get_state(config).values['review_provider'] == 'gemini'
    assert copy_review.verify_copy_approval(graph.get_state(config).values)


def test_terminal_drives_real_copy_and_visual_gates_in_one_process(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import START, END, StateGraph
    from src.schemas.v4.agent_state import AgentStateV4
    from src.nodes.v4 import copy_review, human_review
    from src.review.v4_workspace import build_review_workspace
    from tests.review.test_v4_workspace import _inputs
    from tests.nodes.v4.test_human_review import _state
    monkeypatch.setattr(copy_review, 'COPY_REVIEW_ROOT', tmp_path / 'copy')
    inputs = _inputs(tmp_path / 'world')
    workspace = build_review_workspace(inputs)
    identity = inputs.artifact_paths.identity
    state = {**_state(inputs, workspace), 'run_id': identity.run_id,
             'candidate_id': identity.candidate_id, 'revision_id': identity.revision_id,
             'run_mode': 'production', 'copy_review_required_v4': True,
             'publish_package': inputs.content_lock.model_dump(mode='python')}
    for name in ('content_lock', 'content_atom_set', 'semantic_content_model', 'carousel_narrative',
                 'page_brief_set', 'visual_direction_plan', 'asset_manifest', 'asset_resolution_result'):
        state[name] = getattr(inputs, name)
    state.update({'artifact_paths': inputs.artifact_paths, 'review_workspace_v4': workspace,
                  'review_workspace_reference_v4': workspace.reference,
                  'carousel_design_plan_v4': inputs.carousel_design_plan,
                  'design_plan_qa_result_v4': inputs.design_plan_qa,
                  'render_manifest_v4': inputs.render_manifest, 'render_qa_result_v4': inputs.render_qa,
                  'visual_critique_v4': inputs.visual_critique})
    builder = StateGraph(AgentStateV4)
    builder.add_node('copy_review', copy_review.copy_review_node)
    builder.add_node('human_review', human_review.human_review_node)
    builder.add_edge(START, 'copy_review')
    builder.add_edge('copy_review', 'human_review')
    builder.add_edge('human_review', END)
    graph = builder.compile(checkpointer=MemorySaver())
    config = {'configurable': {'thread_id': identity.run_id}}
    answers = iter(['YES', 'YES'])
    output = []
    monkeypatch.setattr(main, 'export_completed_publish_package', lambda *_: True)
    assert main.stream_graph_until_stop(graph, state, config, input_fn=lambda _: next(answers),
                                       output_fn=output.append, interactive=True) is True
    values = graph.get_state(config).values
    assert copy_review.verify_copy_approval(values)
    assert values['human_review_decision_reference_v4']
    assert sum('file://' in line for line in output) == 2


def test_terminal_copy_rejection_runs_real_r2_and_returns_to_review(monkeypatch, tmp_path):
    from src.nodes.v4 import copy_review, copy_reviser
    from src.nodes import node_i_r2_compliance as r2, node_j_decision_engine as decision
    from src.nodes import node_k_hashtag_seo as hashtag, node_o_assembler as assembler
    from tests.nodes.test_publish_metadata import _assembler_state
    from src.schemas.topic import TopicItem
    main = _load_main(monkeypatch)
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import START, END, StateGraph
    from src.schemas.v4.agent_state import AgentStateV4
    from tests.dynamic_visual.golden_fixtures import all_case_ids, load_case, _build_r2_output
    monkeypatch.setattr(copy_review, 'COPY_REVIEW_ROOT', tmp_path / 'copy')
    previous = _build_r2_output(load_case(all_case_ids()[0]))
    monkeypatch.setattr(copy_reviser, 'get_model', lambda *_: SimpleNamespace(execute=lambda _: {
        'title': '新标题', 'cover_copy': '新封面', 'content': '新正文', 'hashtags': ['新标签']}))
    captured = []
    monkeypatch.setattr(r2, 'compose_prompt_for_state', lambda *_: 'test')
    monkeypatch.setattr(r2, 'serialize_prompt_value', lambda value: captured.append(value) or str(value))
    edited = previous.model_copy(deep=True)
    edited.content_snapshot = edited.content_snapshot.model_copy(update={
        'revised_title': '新标题', 'revised_md': '新正文', 'best_cover_copy': '新封面'})
    monkeypatch.setattr(r2, 'get_model', lambda *_: SimpleNamespace(execute=lambda _: edited.model_dump()))
    base = _assembler_state(focus_keyword='', focus_keyword_cli_present=False)['final_content']
    monkeypatch.setattr(decision, 'compose_prompt_for_state', lambda *_: 'test')
    monkeypatch.setattr(decision, 'get_model', lambda *_: SimpleNamespace(execute=lambda _: {
        'next_node': 'HASHTAG_SEO', 'normalized_input': {'hashtag_input': base.model_dump()}}))
    monkeypatch.setattr(hashtag, 'compose_prompt_for_state', lambda *_: 'test')
    monkeypatch.setattr(hashtag, 'get_model', lambda *_: SimpleNamespace(execute=lambda _: {'hashtags': ['旧标签']}))
    monkeypatch.setattr(assembler, 'compose_prompt_for_state', lambda *_: 'test')
    monkeypatch.setattr(assembler, 'get_model', lambda *_: SimpleNamespace(execute=lambda _: {'images': [], 'hashtags': ['旧标签'], 'notes': []}))
    builder = StateGraph(AgentStateV4)
    builder.add_node('copy_review', copy_review.copy_review_node)
    builder.add_node('copy_reviser', copy_reviser.copy_reviser_node)
    builder.add_node('r2_compliance', r2.r2_compliance_node, input_schema=AgentStateV4)
    builder.add_conditional_edges('copy_review', lambda state: state['copy_review_route_v4'],
                                  {'copy_reviser': 'copy_reviser', 'content_atomizer': END})
    builder.add_edge(START, 'copy_review')
    builder.add_edge('copy_reviser', 'r2_compliance')
    builder.add_node('decision_engine', decision.decision_engine_node, input_schema=AgentStateV4)
    builder.add_node('hashtag', hashtag.hashtag_node, input_schema=AgentStateV4)
    builder.add_node('assembler', assembler.assembler_node, input_schema=AgentStateV4)
    builder.add_edge('r2_compliance', 'decision_engine')
    builder.add_edge('decision_engine', 'hashtag')
    builder.add_edge('hashtag', 'assembler')
    builder.add_edge('assembler', 'copy_review')
    graph = builder.compile(checkpointer=MemorySaver())
    state = {'run_id': 'copy', 'candidate_id': 'candidate-1', 'revision_id': 'revision-1',
             'run_mode': 'production', 'copy_review_required_v4': True, 'r2_output': previous,
             'selected_narrative_plan': previous.content_snapshot.narrative_plan,
             'decision_output': {'normalized_input': {'r2_input': None}},
             'publish_package': {'title': '原标题', 'cover_copy': '封面', 'content': '正文', 'hashtags': ['护肤']}}
    snap = previous.content_snapshot
    state['trends'] = [TopicItem.model_construct(topic_id=snap.topic_id, topic=snap.topic,
        domain='beauty', subdomain='skincare', content_intent='how_to', risk_level='low',
        risk_flags=[], content_contract={'content_job': 'compare_and_choose'})]
    state['scores'] = [{'topic_id': snap.topic_id, 'angle_id': snap.angle_id,
                        'narrative_plan': snap.narrative_plan}]
    answers = iter(['NO', '请修改', 'YES'])
    monkeypatch.setattr(main, 'export_completed_publish_package', lambda *_: True)
    assert main.stream_graph_until_stop(graph, state, {'configurable': {'thread_id': 'copy'}},
            input_fn=lambda _: next(answers), interactive=True) is True
    assert any(getattr(getattr(item, 'content_snapshot', None), 'revised_title', None) == '新标题' for item in captured), captured
    values = graph.get_state({'configurable': {'thread_id': 'copy'}}).values
    assert copy_review.verify_copy_approval(values)
    assert values['publish_package']['content'] == '新正文'
    assert values['publish_package']['title'] == '新标题'
    assert values['publish_package']['hashtags'] == ['新标签']
    assert len(values['copy_review_history_v4']) == 1


def test_terminal_visual_no_missing_credentials_never_resumes(monkeypatch):
    main = _load_main(monkeypatch)
    import src.review.terminal as terminal
    monkeypatch.setattr(terminal, 'prepare_review', lambda *_: {
        'preview_uri': 'file:///verified/index.html', 'binding': {'hash': 'ok'},
        'aesthetic': {'passed': True, 'issues': []}})
    monkeypatch.setattr(terminal, 'build_resume_response', lambda *_: {
        'intent': {'action': 'REQUEST_REVISION', 'feedback': '改'}, 'terminal_binding': {'hash': 'ok'}})
    answers = iter(['NO', '改'])
    output = []
    def missing(*_):
        raise ValueError('Missing model credentials: GEMINI_API_KEY')
    assert main.collect_v4_terminal_review({}, 'v4_human_review', input_fn=lambda _: next(answers),
        output_fn=output.append, interactive=True, credential_preflight=missing) is None
    assert any('GEMINI_API_KEY' in line for line in output)


def test_terminal_feedback_validation_reprompts(monkeypatch):
    main = _load_main(monkeypatch)
    import src.review.terminal as terminal
    info = {'preview_uri': 'file:///verified/index.html', 'binding': {'hash': 'ok'},
            'aesthetic': {'passed': True, 'issues': []}}
    monkeypatch.setattr(terminal, 'prepare_review', lambda *_: info)
    monkeypatch.setattr(terminal, 'build_resume_response', lambda _s, _k, _a, feedback, _b: {
        'intent': {'action': 'REQUEST_REVISION', 'feedback': feedback}, 'terminal_binding': info['binding']})
    answers = iter(['NO', '', 'NO', 'x' * 4001, 'NO', '改'])
    output = []
    response = main.collect_v4_terminal_review({}, 'v4_human_review', input_fn=lambda _: next(answers),
        output_fn=output.append, interactive=True)
    assert response['intent']['feedback'] == '改'
    assert any('不能为空' in line for line in output)
    assert any('审核无法继续' in line for line in output)


def test_v4_shared_content_nodes_receive_full_v4_state():
    from langgraph.checkpoint.memory import MemorySaver
    from src.graph_v4 import create_graph_v4
    from src.schemas.v4.agent_state import AgentStateV4
    graph = create_graph_v4(checkpointer=MemorySaver())
    for name in ('r2_compliance', 'decision_engine', 'hashtag', 'assembler'):
        assert graph.builder.nodes[name].input_schema is AgentStateV4


def test_review_binding_stays_set_until_review_node_succeeds(monkeypatch):
    main = _load_main(monkeypatch)
    class Event:
        value = {'kind': 'v4_copy_review'}
    class FakeGraph:
        def stream(self, command, **_):
            if command is None:
                yield {'__interrupt__': [Event()]}
            else:
                raise ValueError('stale binding')
        def get_state(self, _):
            return SimpleNamespace(values={})
    monkeypatch.setattr(main, 'collect_v4_terminal_review', lambda *_a, **_k: {'answer': 'YES'})
    bound = {'bound': False}
    with pytest.raises(ValueError, match='stale binding'):
        main.stream_graph_until_stop(FakeGraph(), None, {}, review_input_state=bound, interactive=True)
    assert bound['bound'] is True


def test_terminal_visual_rejection_after_exhaustion_starts_new_round(monkeypatch, tmp_path):
    from src.nodes.v4 import human_review
    from src.nodes.v4.manual_candidate import manual_candidate_node
    from src.review.v4_decisions import _normalized_failures
    from src.review.v4_workspace import build_review_workspace
    from src.schemas.v4.review import HumanReviewIntentV4
    from src.visual_design.v4.revisions import route_revision, append_revision_event
    from tests.review.test_v4_decisions import _failed_inputs
    from tests.review.test_v4_workspace import _inputs
    from tests.nodes.v4.test_human_review import _state
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import START, END, StateGraph
    from src.schemas.v4.agent_state import AgentStateV4
    main = _load_main(monkeypatch)
    inputs = _failed_inputs(tmp_path / 'world')
    workspace = build_review_workspace(inputs)
    ident = inputs.artifact_paths.identity
    failures = _normalized_failures(HumanReviewIntentV4(action='REQUEST_REVISION', feedback='调整排版'), inputs, ())
    history = ()
    for number in (2, 3):
        request = route_revision(failures, history, candidate_id=ident.candidate_id,
                                 prior_revision_id=history[-1].revision_id if history else None,
                                 page_brief_set=inputs.page_brief_set, carousel_design_plan=inputs.carousel_design_plan)
        history += (append_revision_event(request, failures, candidate_id=ident.candidate_id,
                    revision_id=f'revision-{number}', page_brief_set=inputs.page_brief_set,
                    carousel_design_plan=inputs.carousel_design_plan),)
    def fields(world, ws):
        result = {'artifact_paths': world.artifact_paths, 'review_workspace_v4': ws,
                  'review_workspace_reference_v4': ws.reference,
                  'carousel_design_plan_v4': world.carousel_design_plan,
                  'design_plan_qa_result_v4': world.design_plan_qa, 'render_manifest_v4': world.render_manifest,
                  'render_qa_result_v4': world.render_qa, 'visual_critique_v4': world.visual_critique,
                  'semantic_qa_result': world.design_plan_qa.semantic_qa}
        for name in ('content_lock', 'content_atom_set', 'semantic_content_model', 'carousel_narrative',
                     'page_brief_set', 'visual_direction_plan', 'asset_manifest', 'asset_resolution_result'):
            result[name] = getattr(world, name)
        return result
    state = {**_state(inputs, workspace), **fields(inputs, workspace), 'run_id': ident.run_id,
             'candidate_id': ident.candidate_id, 'revision_id': ident.revision_id, 'revision': 1,
             'revision_history_v4': history}
    def regenerate(s):
        new = _inputs(tmp_path / 'new-world', run_id=ident.run_id, candidate_id=s['candidate_id'])
        return fields(new, build_review_workspace(new))
    builder = StateGraph(AgentStateV4)
    builder.add_node('human_review', human_review.human_review_node)
    builder.add_node('manual_candidate', manual_candidate_node)
    builder.add_node('regenerate', regenerate)
    builder.add_edge(START, 'human_review')
    builder.add_conditional_edges('human_review', lambda s: 'manual_candidate' if s.get('manual_candidate_requested_v4') else 'end',
                                  {'manual_candidate': 'manual_candidate', 'end': END})
    builder.add_edge('manual_candidate', 'regenerate')
    builder.add_edge('regenerate', 'human_review')
    graph = builder.compile(checkpointer=MemorySaver())
    config = {'configurable': {'thread_id': ident.run_id}}
    answers = iter(['NO', '调整排版', 'YES'])
    monkeypatch.setattr(main, 'export_completed_publish_package', lambda *_: True)
    assert main.stream_graph_until_stop(graph, state, config, input_fn=lambda _: next(answers), interactive=True) is True
    result = graph.get_state(config).values
    assert result['candidate_id'] != ident.candidate_id
    assert len(result['manual_review_history_v4'][0]['revision_history']) == 2
    assert result['human_review_decision_reference_v4']


def test_explicit_reference_resume_carries_provider_backfill(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    path = tmp_path / 'runs.sqlite'
    registry = RunRegistry(path)
    run = registry.create_run('reference-backfill', execution_state='WAITING_HUMAN')
    registry.close()
    state = SimpleNamespace(values={'publish_package': {'title': '标题'}}, next=('human_review',))
    monkeypatch.setattr(main, 'RUN_REGISTRY_PATH', path)
    monkeypatch.setattr(main, '_create_v4_graph', lambda: SimpleNamespace(get_state=lambda _: state))
    monkeypatch.setattr(main, '_read_v4_review_reference', lambda _: SimpleNamespace(model_dump=lambda **_: {}))
    monkeypatch.setattr(main, 'run_v4_review_cli', lambda *_a, **_k: SimpleNamespace(action='VISIBLE_COPY_EDIT'))
    captured = []
    monkeypatch.setattr(main, 'stream_graph_until_stop', lambda _g, command, *_a, **_k: captured.append(command) or None)
    monkeypatch.setattr(sys, 'argv', ['main.py', '--resume', run.thread_id, '--review-provider', 'gemini', '--review-reference', 'ref.json'])
    main.main()
    assert captured[0].update['review_provider'] == 'gemini'


def test_full_v4_terminal_visual_no_restarts_exhausted_candidate(monkeypatch, tmp_path):
    from tests.integration.v4_harness import V4Harness
    from src.nodes.v4 import copy_review
    from src.review.terminal import prepare_review, build_resume_response
    monkeypatch.setattr(copy_review, 'COPY_REVIEW_ROOT', tmp_path / 'copy')
    harness = V4Harness(monkeypatch, tmp_path)
    harness._install_stubs(critic_passes=False)
    main = _load_main(monkeypatch)
    graph = harness.build()
    config = harness.config()
    state = harness.initial_state('shadow')
    state['copy_review_required_v4'] = True
    copy_review.materialize_copy_preview(state)
    info = prepare_review(state, 'v4_copy_review')
    state.update(copy_review.apply_copy_response(state, build_resume_response(
        state, 'v4_copy_review', 'YES', '', info['binding'])))
    original_approval = state['copy_review_approval_v4']
    first = graph.invoke(state, config)
    assert graph.get_state(config).next == ('human_review',)
    old = graph.get_state(config).values
    assert len(old['revision_history_v4']) == 2
    old_candidate = old['candidate_id']
    from urllib.parse import unquote, urlparse
    old_path = Path(unquote(urlparse(prepare_review(old, 'v4_human_review')['preview_uri']).path))
    old_bytes = old_path.read_bytes()
    answers = iter(['NO', '调整页面节奏', 'YES'])
    monkeypatch.setattr(main, 'export_completed_publish_package', lambda *_: True)
    assert main.stream_graph_until_stop(graph, None, config, input_fn=lambda _: next(answers), interactive=True) is True
    final = graph.get_state(config).values
    assert final['candidate_id'] != old_candidate
    assert harness.inputs.artifact_paths.identity.candidate_id == final['candidate_id']
    assert len(final['manual_review_history_v4'][0]['revision_history']) == 2
    assert final['copy_review_approval_v4'] == original_approval
    assert copy_review.verify_copy_approval(final)
    assert old_path.read_bytes() == old_bytes
    assert final['human_review_decision_reference_v4']


def test_stale_terminal_preview_stays_waiting_without_decision(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import START, END, StateGraph
    from src.schemas.v4.agent_state import AgentStateV4
    from src.nodes.v4 import copy_review
    monkeypatch.setattr(copy_review, 'COPY_REVIEW_ROOT', tmp_path / 'copy')
    builder = StateGraph(AgentStateV4)
    builder.add_node('copy_review', copy_review.copy_review_node)
    builder.add_edge(START, 'copy_review')
    builder.add_edge('copy_review', END)
    graph = builder.compile(checkpointer=MemorySaver())
    config = {'configurable': {'thread_id': 'copy'}}
    state = {'run_id': 'copy', 'candidate_id': 'candidate-1', 'revision_id': 'revision-1',
             'run_mode': 'production', 'publish_package': {'title': '标题', 'cover_copy': '封面',
             'content': '正文', 'hashtags': ['护肤']}}
    graph.invoke(state, config)
    from src.review.terminal import prepare_review
    preview = prepare_review(graph.get_state(config).values, 'v4_copy_review')['preview_uri']
    from urllib.parse import unquote, urlparse
    Path(unquote(urlparse(preview).path)).write_text('tampered', encoding='utf-8')
    output = []
    assert main.stream_graph_until_stop(graph, None, config, interactive=True,
        input_fn=lambda _: pytest.fail('stale preview must not prompt'), output_fn=output.append) is None
    assert graph.get_state(config).next == ('copy_review',)
    assert not graph.get_state(config).values.get('copy_review_approval_v4')
    assert any('验证失败' in line for line in output)


def test_copy_no_preflight_needs_only_content_and_review_keys(monkeypatch):
    main = _load_main(monkeypatch, validate_credentials=True)
    monkeypatch.setenv('ZHIPUAI_API_KEY', 'test')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'test')
    monkeypatch.delenv('GEMINI_API_KEY', raising=False)
    main.validate_terminal_review_credentials('v4_copy_review', 'NO', ('glm', 'deepseek'))
    with pytest.raises(ValueError, match='GEMINI_API_KEY'):
        main.validate_terminal_review_credentials('v4_human_review', 'NO', ('glm', 'deepseek'))


@pytest.mark.parametrize('legacy_schema', [True, False], ids=['legacy-schema-reproducer', 'production-v4-schema'])
def test_production_factory_copy_no_reenters_real_content_chain(monkeypatch, tmp_path, legacy_schema):
    """The factory's registered input schema must preserve manual-copy state."""
    from langgraph.checkpoint.memory import MemorySaver
    from src import graph_v4
    from src.editorial_carousel.graph_common import add_content_chain
    from src.nodes.v4 import copy_review, copy_reviser
    from src.nodes import node_i_r2_compliance as r2, node_j_decision_engine as decision
    from src.nodes import node_k_hashtag_seo as hashtag, node_o_assembler as assembler
    from tests.nodes.test_publish_metadata import _assembler_state
    from tests.dynamic_visual.golden_fixtures import all_case_ids, load_case, _build_r2_output
    from src.schemas.topic import TopicItem

    monkeypatch.setattr(copy_review, 'COPY_REVIEW_ROOT', tmp_path / 'copy')
    previous = _build_r2_output(load_case(all_case_ids()[0]))
    previous.revision_meta = previous.revision_meta.model_copy(update={'round': 3})
    monkeypatch.setattr(copy_reviser, 'get_model', lambda *_: SimpleNamespace(execute=lambda _: {
        'title': '新标题', 'cover_copy': '新封面', 'content': '新正文', 'hashtags': ['新标签']}))
    captured = []
    monkeypatch.setattr(r2, 'compose_prompt_for_state', lambda *_: 'test')
    monkeypatch.setattr(r2, 'serialize_prompt_value', lambda value: captured.append(value) or str(value))
    edited = previous.model_copy(deep=True)
    edited.content_snapshot = edited.content_snapshot.model_copy(update={
        'revised_title': '新标题', 'revised_md': '新正文', 'best_cover_copy': '新封面'})
    monkeypatch.setattr(r2, 'get_model', lambda *_: SimpleNamespace(execute=lambda _: edited.model_dump()))
    base = _assembler_state(focus_keyword='', focus_keyword_cli_present=False)['final_content']
    monkeypatch.setattr(decision, 'compose_prompt_for_state', lambda *_: 'test')
    monkeypatch.setattr(decision, 'get_model', lambda *_: SimpleNamespace(execute=lambda _: {
        'next_node': 'HASHTAG_SEO', 'normalized_input': {'hashtag_input': base.model_dump()}}))
    monkeypatch.setattr(hashtag, 'compose_prompt_for_state', lambda *_: 'test')
    monkeypatch.setattr(hashtag, 'get_model', lambda *_: SimpleNamespace(execute=lambda _: {'hashtags': ['旧标签']}))
    monkeypatch.setattr(assembler, 'compose_prompt_for_state', lambda *_: 'test')
    monkeypatch.setattr(assembler, 'get_model', lambda *_: SimpleNamespace(execute=lambda _: {'images': [], 'hashtags': ['旧标签'], 'notes': []}))
    if legacy_schema:
        def legacy_chain(builder, *, set_entry_point, input_schema):
            add_content_chain(builder, set_entry_point=set_entry_point)
        monkeypatch.setattr(graph_v4, 'add_content_chain', legacy_chain)
    graph = graph_v4.create_graph_v4(checkpointer=MemorySaver())
    main = _load_main(monkeypatch)
    snap = previous.content_snapshot
    state = {'run_id': 'copy', 'candidate_id': 'candidate-1', 'revision_id': 'revision-1',
             'revision': 1, 'run_mode': 'production', 'copy_review_required_v4': True,
             'r2_output': previous, 'selected_narrative_plan': snap.narrative_plan,
             'decision_output': {'normalized_input': {'r2_input': None}},
             'publish_package': {'title': '原标题', 'cover_copy': '封面', 'content': '正文', 'hashtags': ['护肤']},
             'trends': [TopicItem.model_construct(topic_id=snap.topic_id, topic=snap.topic,
                         domain='beauty', subdomain='skincare', content_intent='how_to', risk_level='low',
                         risk_flags=[], content_contract={'content_job': 'compare_and_choose'})],
             'scores': [{'topic_id': snap.topic_id, 'angle_id': snap.angle_id, 'narrative_plan': snap.narrative_plan}]}
    config = {'configurable': {'thread_id': 'copy'}}
    graph.update_state(config, state, as_node='assembler')
    answers = iter(['NO', '请修改'])
    def input_fn(_):
        return next(answers, '') or (_ for _ in ()).throw(EOFError())
    if legacy_schema:
        from pydantic import ValidationError
        with pytest.raises(ValidationError, match="NarrativePlan"):
            main.stream_graph_until_stop(graph, None, config, input_fn=input_fn, interactive=True)
        # Legacy input filtering loses the manual R2 copy and budget.
        assert not any(getattr(getattr(value, 'content_snapshot', None), 'revised_title', None) == '新标题'
                       for value in captured)
        return
    assert main.stream_graph_until_stop(graph, None, config, input_fn=input_fn, interactive=True) is None
    result = graph.get_state(config)
    assert result.next == ('copy_review',)
    actual_r2 = next(value for value in captured if getattr(value, 'content_snapshot', None))
    assert actual_r2.content_snapshot.revised_title == '新标题'
    assert actual_r2.content_snapshot.revised_md == '新正文'
    assert actual_r2.revision_meta.round == 0
    assert result.values['publish_package']['title'] == '新标题'
    assert result.values['publish_package']['content'] == '新正文'
    assert result.values['publish_package']['hashtags'] == ['新标签']
    assert len(result.values['copy_review_history_v4']) == 1
    from src.review.terminal import prepare_review
    preview = prepare_review(result.values, 'v4_copy_review')
    assert preview['binding']['round'] == 1
    old_decision = result.values['copy_review_history_v4'][0]['decision']
    assert old_decision['answer'] == 'NO'
    assert copy_review.verify_copy_decision(state, old_decision, 'NO')
    assert preview['binding']['candidate_id'] != 'candidate-1'
