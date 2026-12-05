import importlib
import sys
from types import ModuleType, SimpleNamespace

import pytest
from pydantic import ValidationError

from src.domain import get_topic_metadata
from src.schemas.decision import HashTagInput
from src.schemas.narrative import NarrativePlan
from src.schemas.topic import TopicItem


def _creative_seed():
    return {
        "signal_type": "evergreen_context",
        "signal_name": "测试默认信号",
        "why_now": "测试中使用稳定 evergreen 信号。",
        "domain_translation": "测试中保持原 domain/subdomain。",
        "evergreen_pain": "测试核心痛点。",
        "timely_framing": "测试时机包装。",
    }


def _content_contract():
    return {
        "audience": "上班族",
        "trigger_situation": "通勤前",
        "decision_problem": "如何安排日常习惯",
        "first_screen_promise": "通勤前快速掌握基础步骤",
        "screenshot_asset": "步骤清单截图",
        "proof_asset": "执行前后对比",
        "visual_mode": "text_card",
        "content_job": "save_and_check",
        "primary_visual_family": "saveable_reference",
        "primary_visual_subject": "checklist",
        "proof_mode": "diagram",
        "page_count_hint": 6,
    }


def _narrative_plan():
    return NarrativePlan.model_validate(
        {
            "narrative_form": "checklist_collection",
            "beats": [
                {"beat_id": "hook", "kind": "hook", "purpose": "说明承诺"},
                {"beat_id": "context", "kind": "scene", "purpose": "交代场景"},
                {"beat_id": "check", "kind": "checklist", "purpose": "给出清单"},
                {"beat_id": "action", "kind": "action", "purpose": "提示行动"},
            ],
            "saveable_beat": {
                "beat_id": "check",
                "kind": "checklist",
                "purpose": "给出清单",
            },
            "closing_mode": "action_prompt",
        }
    )


def _load_main(monkeypatch):
    from src.models import validate_provider

    models = ModuleType("src.models")
    models.set_default_provider = lambda _provider: None
    models.validate_provider = validate_provider
    composer = ModuleType("src.prompts.composer")
    composer.compose_prompt = lambda *args, **kwargs: ""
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
    monkeypatch.setitem(sys.modules, "src.prompts.composer", composer)
    monkeypatch.setitem(sys.modules, "src.graph", graph)
    monkeypatch.setitem(sys.modules, "memory.memory_manager", memory_memory_manager)
    sys.modules.pop("main", None)
    return importlib.import_module("main")


def test_topic_item_accepts_domain_metadata():
    topic = TopicItem(
        topic_id="tp_1",
        topic="睡眠改善",
        target_group="上班族",
        core_pain="熬夜失眠",
        hook="3个习惯帮你早睡",
        content_form="listicle",
        risk_note="avoid medical claims",
        domain="wellness",
        subdomain="sleep",
        content_intent="how_to",
        risk_level="medium",
        risk_flags=["medical-adjacent", "sleep-disorder"],
        content_contract=_content_contract(),
        creative_seed=_creative_seed(),
    )

    assert topic.domain == "wellness"
    assert topic.subdomain == "sleep"
    assert topic.content_intent == "how_to"
    assert topic.risk_level == "medium"
    assert topic.risk_flags == ["medical-adjacent", "sleep-disorder"]


def test_get_topic_metadata_returns_expected_metadata_and_copies_risk_flags():
    topic = TopicItem(
        topic_id="tp_1",
        topic="睡眠改善",
        target_group="上班族",
        core_pain="熬夜失眠",
        hook="3个习惯帮你早睡",
        content_form="listicle",
        risk_note="avoid medical claims",
        domain="wellness",
        subdomain="sleep",
        content_intent="how_to",
        risk_level="medium",
        risk_flags=["medical-adjacent", "sleep-disorder"],
        content_contract=_content_contract(),
        creative_seed=_creative_seed(),
    )

    metadata = get_topic_metadata([topic], "tp_1")

    assert metadata == {
        "domain": "wellness",
        "subdomain": "sleep",
        "content_intent": "how_to",
        "risk_level": "medium",
        "risk_flags": ["medical-adjacent", "sleep-disorder"],
    }
    assert metadata["risk_flags"] is not topic.risk_flags
    metadata["risk_flags"].append("mutated")
    assert topic.risk_flags == ["medical-adjacent", "sleep-disorder"]


def test_get_topic_metadata_rejects_unknown_topic_id():
    topic = TopicItem(
        topic_id="tp_1",
        topic="睡眠改善",
        target_group="上班族",
        core_pain="熬夜失眠",
        hook="3个习惯帮你早睡",
        content_form="listicle",
        risk_note="avoid medical claims",
        domain="wellness",
        subdomain="sleep",
        content_intent="how_to",
        risk_level="medium",
        risk_flags=["medical-adjacent"],
        content_contract=_content_contract(),
        creative_seed=_creative_seed(),
    )

    with pytest.raises(ValueError, match="Unknown topic_id: tp_missing"):
        get_topic_metadata([topic], "tp_missing")


def test_get_topic_metadata_rejects_duplicate_topic_id():
    topics = [
        TopicItem(
            topic_id="tp_1",
            topic="睡眠改善",
            target_group="上班族",
            core_pain="熬夜失眠",
            hook="3个习惯帮你早睡",
            content_form="listicle",
            risk_note="avoid medical claims",
            domain="wellness",
            subdomain="sleep",
            content_intent="how_to",
            risk_level="medium",
            risk_flags=["medical-adjacent"],
            content_contract=_content_contract(),
            creative_seed=_creative_seed(),
        ),
        TopicItem(
            topic_id="tp_1",
            topic="睡眠习惯",
            target_group="上班族",
            core_pain="睡不好",
            hook="1分钟自测睡眠问题",
            content_form="checklist",
            risk_note="avoid diagnosis claims",
            domain="wellness",
            subdomain="sleep",
            content_intent="checklist",
            risk_level="medium",
            risk_flags=["medical-adjacent"],
            content_contract=_content_contract(),
            creative_seed=_creative_seed(),
        ),
    ]

    with pytest.raises(ValueError, match="Duplicate topic_id: tp_1"):
        get_topic_metadata(topics, "tp_1")


def test_hashtag_input_requires_complete_domain_metadata():
    hashtag_input = HashTagInput(
        final_title="睡眠改善指南",
        final_md="content",
        topic_id="tp_1",
        angle_id="angle_1",
        topic="睡眠改善",
        angle="睡眠策略",
        domain="wellness",
        subdomain="sleep",
        content_intent="how_to",
        risk_level="medium",
        risk_flags=["medical-adjacent"],
        target_group="上班族",
        core_pain="熬夜失眠",
        best_cover_copy="今晚就能试",
        narrative_plan=_narrative_plan(),
    )

    assert hashtag_input.domain == "wellness"
    assert hashtag_input.risk_flags == ["medical-adjacent"]


def test_hashtag_input_rejects_missing_domain_metadata():
    with pytest.raises(ValidationError) as exc_info:
        HashTagInput(
            final_title="睡眠改善指南",
            final_md="content",
            topic_id="tp_1",
            angle_id="angle_1",
            topic="睡眠改善",
            angle="睡眠策略",
            subdomain="sleep",
            content_intent="how_to",
            risk_level="medium",
            risk_flags=["medical-adjacent"],
            target_group="上班族",
            core_pain="熬夜失眠",
            best_cover_copy="今晚就能试",
            narrative_plan=_narrative_plan(),
    )

    assert [error["loc"] for error in exc_info.value.errors()] == [("domain",)]


def test_main_initial_state_includes_metadata_briefs(monkeypatch, tmp_path):
    main = _load_main(monkeypatch)
    captured = {}

    def fake_parse_args():
        return SimpleNamespace(
            domain=None,
            subdomain=None,
            new=False,
            resume=None,
            thread_id=None,
            runs=False,
            verbose=False,
            clear=None,
            clear_all=False,
            yes=False,
            focus_keyword=None,
            topic_num=10,
            provider=None,
        )

    def fake_load_versioned_run(_graph, _config, initial_state, *, workflow_version):
        assert workflow_version == "editorial_carousel_v1"
        captured["initial_state"] = initial_state
        return SimpleNamespace(values={}, next=()), initial_state

    monkeypatch.setattr(main.argparse.ArgumentParser, "parse_args", lambda self: fake_parse_args())
    monkeypatch.setattr(main, "load_versioned_run", fake_load_versioned_run)
    monkeypatch.setattr(main, "_create_editorial_graph", lambda: object())
    monkeypatch.setattr(main, "stream_graph_until_stop", lambda *args, **kwargs: None)
    monkeypatch.setattr(main, "RUN_REGISTRY_PATH", tmp_path / "agent_runs.sqlite")

    main.main()

    assert captured["initial_state"]["evidence_briefs"] == {}
    assert captured["initial_state"]["final_policy_issues"] == []
