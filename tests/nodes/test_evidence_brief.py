import pytest

from src.domain import build_content_policy, get_domain_profile
from src.nodes import evidence_brief_node
from src.schemas.narrative import NarrativePlan
from src.schemas.topic import TopicItem
from src.schemas.virality_score import ScoreBreakdown, ScoreResult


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
        "recommended_frame_count": 6,
    }


def _topic(*, topic_id: str, topic: str, content_intent: str, risk_level: str) -> TopicItem:
    return TopicItem(
        topic_id=topic_id,
        topic=topic,
        target_group="上班族",
        core_pain="状态不好",
        hook="先从习惯开始",
        content_form="listicle",
        risk_note="avoid diagnosis",
        domain="wellness",
        subdomain="sleep",
        content_intent=content_intent,
        risk_level=risk_level,
        risk_flags=["medical-adjacent"],
        content_contract=_content_contract(),
        creative_seed={
            "signal_type": "evergreen_context",
            "signal_name": "测试默认信号",
            "why_now": "测试中使用稳定 evergreen 信号。",
            "domain_translation": "测试中保持原 domain/subdomain。",
            "evergreen_pain": "测试核心痛点。",
            "timely_framing": "测试时机包装。",
        },
    )


def _narrative_plan() -> dict:
    beats = [
        {"beat_id": "hook", "kind": "hook", "purpose": "建立阅读承诺"},
        {"beat_id": "scene", "kind": "scene", "purpose": "呈现具体场景"},
        {"beat_id": "steps", "kind": "steps", "purpose": "给出可执行步骤"},
        {"beat_id": "summary", "kind": "summary", "purpose": "总结可保存结论"},
    ]
    return NarrativePlan(
        narrative_form="step_tutorial",
        beats=beats,
        saveable_beat=beats[2],
        closing_mode="none",
    ).model_dump(mode="json")


def _score(*, topic_id: str, topic: str, angle_id: str) -> ScoreResult:
    return ScoreResult(
        total_score=88,
        breakdown=ScoreBreakdown(
            click_potential=8,
            save_value=8,
            comment_potential=7,
            execution_barrier=3,
            compliance_safety=9,
            memory_fit_score=0.8,
        ),
        strengths=["clear"],
        weaknesses=["none"],
        optimization_suggestions=["keep"],
        absorbed_memory_suggestions=[],
        memory_decision="keep",
        novelty_score=0.9,
        max_similarity=0.2,
        topic_id=topic_id,
        topic=topic,
        angle_id=angle_id,
        angle="角度",
        target_group="上班族",
        core_pain="状态不好",
        opening_hook="hook",
        value_promise="value",
        suggested_structure="list",
        narrative_plan=_narrative_plan(),
    )


def test_evidence_brief_node_is_exported_from_nodes_package():
    import src.nodes as nodes
    from src.nodes.node_c_01_evidence_brief import evidence_brief_node as concrete_node

    assert nodes.evidence_brief_node is concrete_node


def test_evidence_brief_node_skips_non_qualifying_topics_without_provider_creation():
    state = {
        "domain_context": {"domain": "wellness", "profile_version": "wellness-v1"},
        "content_policy": build_content_policy(get_domain_profile("wellness"), risk_level="medium"),
        "scores": [_score(topic_id="tp_001", topic="睡眠改善", angle_id="ag_001")],
        "trends": [_topic(topic_id="tp_001", topic="睡眠改善", content_intent="how_to", risk_level="low")],
    }

    def fail_provider_factory():
        raise AssertionError("provider should not be created")

    assert evidence_brief_node(state, provider_factory=fail_provider_factory) == {}


def test_evidence_brief_node_retrieves_medium_and_basic_science_topics():
    captured = {"queries": []}

    class FakeProvider:
        def search(self, query, domains):
            captured["queries"].append((query, tuple(domains)))
            return [
                {
                    "title": "WHO sleep guidance",
                    "url": "https://www.who.int/sleep",
                    "content": "保持规律作息有助于建立更稳定的睡眠习惯。",
                },
                {
                    "title": "attacker",
                    "url": "https://who.int.evil.com/fake",
                    "content": "bad",
                },
            ]

    state = {
        "domain_context": {"domain": "wellness", "profile_version": "wellness-v1"},
        "content_policy": build_content_policy(get_domain_profile("wellness"), risk_level="medium"),
        "scores": [
            _score(topic_id="tp_001", topic="睡眠改善", angle_id="ag_001"),
            _score(topic_id="tp_002", topic="褪黑素基础知识", angle_id="ag_002"),
        ],
        "trends": [
            _topic(topic_id="tp_001", topic="睡眠改善", content_intent="how_to", risk_level="medium"),
            _topic(topic_id="tp_002", topic="褪黑素基础知识", content_intent="basic_science", risk_level="low"),
        ],
    }

    result = evidence_brief_node(state, provider_factory=lambda: FakeProvider())

    assert list(result["evidence_briefs"]) == ["tp_001", "tp_002"]
    assert captured["queries"] == [
        ("睡眠改善 基础健康科普", ("who.int", "nih.gov", "cdc.gov", "nhs.uk", "nhc.gov.cn", "chinacdc.cn")),
        ("褪黑素基础知识 基础健康科普", ("who.int", "nih.gov", "cdc.gov", "nhs.uk", "nhc.gov.cn", "chinacdc.cn")),
    ]
    first_item = result["evidence_briefs"]["tp_001"].items[0]
    second_item = result["evidence_briefs"]["tp_002"].items[0]
    assert first_item.claim == "保持规律作息有助于建立更稳定的睡眠习惯。"
    assert first_item.summary == "保持规律作息有助于建立更稳定的睡眠习惯。"
    assert first_item.source_title == "WHO sleep guidance"
    assert first_item.source_type == "public_health"
    assert first_item.provenance_type == "search_snippet"
    assert first_item.verified is False
    assert second_item.claim == "保持规律作息有助于建立更稳定的睡眠习惯。"
    assert result["evidence_briefs"]["tp_001"].unsupported_claims == ["主题“睡眠改善”的完整结论仍需逐条核验"]
    assert result["evidence_briefs"]["tp_002"].unsupported_claims == ["主题“褪黑素基础知识”的完整结论仍需逐条核验"]


def test_evidence_brief_node_deduplicates_topic_ids_before_search():
    calls = []

    class FakeProvider:
        def search(self, query, domains):
            calls.append((query, tuple(domains)))
            return [
                {
                    "title": "WHO sleep guidance",
                    "url": "https://www.who.int/sleep",
                    "content": "保持规律作息有助于建立更稳定的睡眠习惯。",
                }
            ]

    state = {
        "domain_context": {"domain": "wellness", "profile_version": "wellness-v1"},
        "content_policy": build_content_policy(get_domain_profile("wellness"), risk_level="medium"),
        "scores": [
            _score(topic_id="tp_001", topic="睡眠改善", angle_id="ag_001"),
            _score(topic_id="tp_001", topic="睡眠改善", angle_id="ag_002"),
        ],
        "trends": [_topic(topic_id="tp_001", topic="睡眠改善", content_intent="how_to", risk_level="medium")],
    }

    result = evidence_brief_node(state, provider_factory=lambda: FakeProvider())

    assert list(result["evidence_briefs"]) == ["tp_001"]
    assert calls == [
        ("睡眠改善 基础健康科普", ("who.int", "nih.gov", "cdc.gov", "nhs.uk", "nhc.gov.cn", "chinacdc.cn"))
    ]


def test_evidence_brief_node_rejects_duplicate_trend_topic_ids_before_provider_creation():
    state = {
        "domain_context": {"domain": "wellness", "profile_version": "wellness-v1"},
        "content_policy": build_content_policy(get_domain_profile("wellness"), risk_level="medium"),
        "scores": [_score(topic_id="tp_001", topic="睡眠改善", angle_id="ag_001")],
        "trends": [
            _topic(topic_id="tp_001", topic="睡眠改善", content_intent="how_to", risk_level="medium"),
            _topic(topic_id="tp_001", topic="另一条重复趋势", content_intent="basic_science", risk_level="low"),
        ],
    }
    provider_factory_calls = 0

    def provider_factory():
        nonlocal provider_factory_calls
        provider_factory_calls += 1
        raise AssertionError("provider should not be created")

    with pytest.raises(ValueError, match="^Duplicate topic_id: tp_001$"):
        evidence_brief_node(state, provider_factory=provider_factory)

    assert provider_factory_calls == 0


def test_evidence_brief_node_rejects_scores_referencing_missing_trend_before_provider_creation():
    state = {
        "domain_context": {"domain": "wellness", "profile_version": "wellness-v1"},
        "content_policy": build_content_policy(get_domain_profile("wellness"), risk_level="medium"),
        "scores": [_score(topic_id="tp_missing", topic="睡眠改善", angle_id="ag_001")],
        "trends": [_topic(topic_id="tp_001", topic="睡眠改善", content_intent="how_to", risk_level="medium")],
    }
    provider_factory_calls = 0

    def provider_factory():
        nonlocal provider_factory_calls
        provider_factory_calls += 1
        raise AssertionError("provider should not be created")

    with pytest.raises(ValueError, match="^Unknown topic_id: tp_missing$"):
        evidence_brief_node(state, provider_factory=provider_factory)

    assert provider_factory_calls == 0


@pytest.mark.parametrize(
    ("domain_context", "content_policy", "expected_error"),
    [
        (
            None,
            build_content_policy(get_domain_profile("wellness"), risk_level="medium"),
            r"^evidence_brief_node requires state\.domain_context with domain and profile_version$",
        ),
        (
            {"domain": "wellness"},
            build_content_policy(get_domain_profile("wellness"), risk_level="medium"),
            r"^evidence_brief_node requires state\.domain_context with domain and profile_version$",
        ),
        (
            {"domain": "wellness", "profile_version": "beauty-v1"},
            build_content_policy(get_domain_profile("wellness"), risk_level="medium"),
            r"^Unsupported profile version: beauty-v1 for domain wellness; expected wellness-v1$",
        ),
        (
            {"domain": "wellness", "profile_version": "wellness-v1"},
            None,
            r"^evidence_brief_node requires state\.content_policy for qualifying topics$",
        ),
    ],
)
def test_evidence_brief_node_rejects_invalid_domain_context_before_provider_creation(
    domain_context,
    content_policy,
    expected_error,
):
    state = {
        "domain_context": domain_context,
        "content_policy": content_policy,
        "scores": [_score(topic_id="tp_001", topic="睡眠改善", angle_id="ag_001")],
        "trends": [_topic(topic_id="tp_001", topic="睡眠改善", content_intent="how_to", risk_level="medium")],
    }
    provider_factory_calls = 0

    def provider_factory():
        nonlocal provider_factory_calls
        provider_factory_calls += 1
        raise AssertionError("provider should not be created")

    with pytest.raises(ValueError, match=expected_error):
        evidence_brief_node(state, provider_factory=provider_factory)

    assert provider_factory_calls == 0


@pytest.mark.parametrize("content_intent", ["how_to", "basic_science"])
def test_evidence_brief_node_skips_when_policy_disables_evidence_even_for_qualifying_topics(content_intent):
    state = {
        "domain_context": {"domain": "beauty", "profile_version": "beauty-v1"},
        "content_policy": build_content_policy(get_domain_profile("beauty"), risk_level="low"),
        "scores": [_score(topic_id="tp_001", topic="防晒基础", angle_id="ag_001")],
        "trends": [_topic(topic_id="tp_001", topic="防晒基础", content_intent=content_intent, risk_level="medium")],
    }
    provider_factory_calls = 0

    def provider_factory():
        nonlocal provider_factory_calls
        provider_factory_calls += 1
        raise AssertionError("provider should not be created")

    assert evidence_brief_node(state, provider_factory=provider_factory) == {"evidence_briefs": {}}
    assert provider_factory_calls == 0


def test_evidence_brief_node_fails_when_no_allowlisted_results_remain():
    class FakeProvider:
        def search(self, _query, _domains):
            return [
                {
                    "title": "attacker",
                    "url": "https://who.int.evil.com/fake",
                    "content": "bad",
                }
            ]

    state = {
        "domain_context": {"domain": "wellness", "profile_version": "wellness-v1"},
        "content_policy": build_content_policy(get_domain_profile("wellness"), risk_level="medium"),
        "scores": [_score(topic_id="tp_001", topic="睡眠改善", angle_id="ag_001")],
        "trends": [_topic(topic_id="tp_001", topic="睡眠改善", content_intent="how_to", risk_level="medium")],
    }

    with pytest.raises(RuntimeError, match="No allowlisted evidence results found for topic_id tp_001"):
        evidence_brief_node(state, provider_factory=lambda: FakeProvider())


def test_evidence_brief_node_propagates_provider_failures():
    class FakeProvider:
        def search(self, _query, _domains):
            raise RuntimeError("provider boom")

    state = {
        "domain_context": {"domain": "wellness", "profile_version": "wellness-v1"},
        "content_policy": build_content_policy(get_domain_profile("wellness"), risk_level="medium"),
        "scores": [_score(topic_id="tp_001", topic="睡眠改善", angle_id="ag_001")],
        "trends": [_topic(topic_id="tp_001", topic="睡眠改善", content_intent="how_to", risk_level="medium")],
    }

    with pytest.raises(
        RuntimeError,
        match=r"^Evidence search failed for topic_id tp_001: Tavily search failed for query '睡眠改善 基础健康科普': provider boom$",
    ):
        evidence_brief_node(state, provider_factory=lambda: FakeProvider())


def test_evidence_brief_node_skips_malformed_results_and_keeps_valid_items():
    class FakeProvider:
        def search(self, _query, _domains):
            return [
                [],
                {"title": "", "url": "https://www.who.int/sleep", "content": "bad title"},
                {"title": "Missing url", "content": "bad url"},
                {"title": "Missing content", "url": "https://www.who.int/sleep", "content": None},
                {
                    "title": "WHO sleep guidance",
                    "url": "https://www.who.int/sleep",
                    "content": "第一句支持规律作息。\n第二句说明这是摘要片段。",
                },
            ]

    state = {
        "domain_context": {"domain": "wellness", "profile_version": "wellness-v1"},
        "content_policy": build_content_policy(get_domain_profile("wellness"), risk_level="medium"),
        "scores": [_score(topic_id="tp_001", topic="睡眠改善", angle_id="ag_001")],
        "trends": [_topic(topic_id="tp_001", topic="睡眠改善", content_intent="how_to", risk_level="medium")],
    }

    result = evidence_brief_node(state, provider_factory=lambda: FakeProvider())

    brief = result["evidence_briefs"]["tp_001"]
    assert len(brief.items) == 1
    assert brief.items[0].claim == "第一句支持规律作息。"
    assert brief.items[0].summary == "第一句支持规律作息。\n第二句说明这是摘要片段。"


class _StubTypesafe:
    """Offline stand-in for the TypeSafe client used by evidence tests."""

    def __init__(self, answers_by_call=None, exc_on_call=None):
        self.answers_by_call = list(answers_by_call or [])
        self.exc_on_call = exc_on_call
        self.calls = []

    def evaluate(self, state, questions):
        self.calls.append({"state": state, "questions": questions})
        if self.exc_on_call is not None and self.exc_on_call == len(self.calls):
            from src.tools.typesafe_client import TypeSafeError

            raise TypeSafeError("stub failure")
        if not self.answers_by_call:
            raise AssertionError("stub client got an unexpected extra call")
        answers = self.answers_by_call.pop(0)
        return answers(state, questions) if callable(answers) else answers


def _results(count: int):
    return [
        {
            "title": f"generic result {i}",
            "url": f"https://www.who.int/sleep/{i}",
            "content": f"第 {i} 条相邻话题的一般性描述，没有直接回答选题。",
        }
        for i in range(count)
    ]


def _medium_risk_state(topic="睡眠改善"):
    return {
        "domain_context": {"domain": "wellness", "profile_version": "wellness-v1"},
        "content_policy": build_content_policy(
            get_domain_profile("wellness"), risk_level="medium"
        ),
        "scores": [_score(topic_id="tp_001", topic=topic, angle_id="ag_001")],
        "trends": [
            _topic(topic_id="tp_001", topic=topic, content_intent="how_to", risk_level="medium")
        ],
    }


def test_evidence_node_reranks_best_result_from_beyond_the_cap():
    results = _results(5) + [
        {
            "title": "直接回答选题的最佳证据",
            "url": "https://www.who.int/sleep/best",
            "content": "世卫组织建议成年人保持规律作息并每晚睡 7 至 9 小时。",
        }
    ]

    class FakeProvider:
        def search(self, query, domains):
            return results

    stub = _StubTypesafe(
        answers_by_call=[
            {f"rel_{i}": {"type": "noul", "noul": 0.05} for i in range(5)}
            | {"rel_5": {"type": "noul", "noul": 0.97}},
            lambda state, questions: (
                {"claim_0": {"type": "choice", "choice": "none", "confidence": 0.9}}
            ),
        ]
    )

    result = evidence_brief_node(
        _medium_risk_state(),
        provider_factory=lambda: FakeProvider(),
        typesafe_client_factory=lambda: stub,
    )

    items = result["evidence_briefs"]["tp_001"].items
    assert len(items) == 5
    assert items[0].source_title == "直接回答选题的最佳证据"
    rerank_state = stub.calls[0]["state"]
    assert rerank_state["results"][5]["title"] == "直接回答选题的最佳证据"
    assert "results[5]" in stub.calls[0]["questions"]["rel_5"]["instructions"]


def test_evidence_node_rerank_failure_keeps_provider_order():
    class FakeProvider:
        def search(self, query, domains):
            return _results(6)

    stub = _StubTypesafe(
        answers_by_call=[lambda state, questions: (_ for _ in ()).throw(
            __import__("src.tools.typesafe_client", fromlist=["TypeSafeError"]).TypeSafeError("down")
        )]
    )

    result = evidence_brief_node(
        _medium_risk_state(),
        provider_factory=lambda: FakeProvider(),
        typesafe_client_factory=lambda: stub,
    )

    items = result["evidence_briefs"]["tp_001"].items
    assert [item.source_title for item in items] == [
        f"generic result {i}" for i in range(5)
    ]


def test_evidence_node_rerank_keeps_provider_order_on_ties():
    class FakeProvider:
        def search(self, query, domains):
            return _results(6)

    stub = _StubTypesafe(
        answers_by_call=[
            {f"rel_{i}": {"type": "noul", "noul": 0.5} for i in range(6)},
            lambda state, questions: (
                {"claim_0": {"type": "choice", "choice": "none", "confidence": 0.9}}
            ),
        ]
    )

    result = evidence_brief_node(
        _medium_risk_state(),
        provider_factory=lambda: FakeProvider(),
        typesafe_client_factory=lambda: stub,
    )

    items = result["evidence_briefs"]["tp_001"].items
    assert [item.source_title for item in items] == [
        f"generic result {i}" for i in range(5)
    ]


def test_evidence_node_selects_claim_sentence_over_first_sentence():
    content = "本页面最后更新于2024年3月。长期睡眠不足与皮肤屏障功能下降、经皮水分流失增加相关。"

    class FakeProvider:
        def search(self, query, domains):
            return [
                {
                    "title": "WHO sleep guidance",
                    "url": "https://www.who.int/sleep",
                    "content": content,
                }
            ]

    stub = _StubTypesafe(
        answers_by_call=[
            lambda state, questions: {
                "claim_0": {
                    "type": "choice",
                    "choice": "s1",
                    "probabilities": {"s1": 0.85},
                    "confidence": 0.85,
                }
            }
        ]
    )

    result = evidence_brief_node(
        _medium_risk_state(),
        provider_factory=lambda: FakeProvider(),
        typesafe_client_factory=lambda: stub,
    )

    item = result["evidence_briefs"]["tp_001"].items[0]
    assert item.claim == "长期睡眠不足与皮肤屏障功能下降、经皮水分流失增加相关。"
    claim_state = stub.calls[0]["state"]
    assert claim_state["items"][0]["sentences"][1].startswith("长期睡眠不足")


def test_evidence_node_claim_none_choice_keeps_heuristic():
    content = "订阅我们的每周简报。保持规律作息有助于建立更稳定的睡眠习惯。"

    class FakeProvider:
        def search(self, query, domains):
            return [
                {
                    "title": "WHO sleep guidance",
                    "url": "https://www.who.int/sleep",
                    "content": content,
                }
            ]

    stub = _StubTypesafe(
        answers_by_call=[
            lambda state, questions: {
                "claim_0": {"type": "choice", "choice": "none", "confidence": 0.99}
            }
        ]
    )

    result = evidence_brief_node(
        _medium_risk_state(),
        provider_factory=lambda: FakeProvider(),
        typesafe_client_factory=lambda: stub,
    )

    item = result["evidence_briefs"]["tp_001"].items[0]
    assert item.claim == "订阅我们的每周简报。保持规律作息有助于建立更稳定的睡眠习惯。"


def test_evidence_node_claim_low_confidence_keeps_heuristic():
    content = "订阅我们的每周简报。保持规律作息有助于建立更稳定的睡眠习惯。"

    class FakeProvider:
        def search(self, query, domains):
            return [
                {
                    "title": "WHO sleep guidance",
                    "url": "https://www.who.int/sleep",
                    "content": content,
                }
            ]

    stub = _StubTypesafe(
        answers_by_call=[
            lambda state, questions: {
                "claim_0": {
                    "type": "choice",
                    "choice": "s1",
                    "probabilities": {"s1": 0.55},
                    "confidence": 0.55,
                }
            }
        ]
    )

    result = evidence_brief_node(
        _medium_risk_state(),
        provider_factory=lambda: FakeProvider(),
        typesafe_client_factory=lambda: stub,
    )

    item = result["evidence_briefs"]["tp_001"].items[0]
    assert item.claim == "订阅我们的每周简报。保持规律作息有助于建立更稳定的睡眠习惯。"


def test_evidence_node_claim_failure_keeps_heuristic():
    class FakeProvider:
        def search(self, query, domains):
            return [
                {
                    "title": "WHO sleep guidance",
                    "url": "https://www.who.int/sleep",
                    "content": "订阅我们的每周简报。保持规律作息有助于建立更稳定的睡眠习惯。",
                }
            ]

    from src.tools.typesafe_client import TypeSafeError

    class FailingClient:
        def evaluate(self, state, questions):
            raise TypeSafeError("down")

    result = evidence_brief_node(
        _medium_risk_state(),
        provider_factory=lambda: FakeProvider(),
        typesafe_client_factory=lambda: FailingClient(),
    )

    item = result["evidence_briefs"]["tp_001"].items[0]
    assert item.claim == "订阅我们的每周简报。保持规律作息有助于建立更稳定的睡眠习惯。"
