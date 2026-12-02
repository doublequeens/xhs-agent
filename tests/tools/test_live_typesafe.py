"""Live smoke tests against the TypeSafe System One API (jev).

Opt in explicitly (mirrors RUN_LIVE_VISUAL_AI_TESTS):

    RUN_LIVE_TYPESAFE_TESTS=1 python -m pytest tests/tools/test_live_typesafe.py

Requires an API key (TYPE_SAFE_API_KEY / TYPESAFE_API_KEY in the environment
or the repo `.env`). These tests call the real production seam functions, so
they verify the exact question shapes shipped in src/, not just the client.
Offline runs skip them entirely (see tests/conftest.py).
"""
from __future__ import annotations

import os

import pytest

from src.evidence import EvidenceItem
from src.nodes.node_c_01_evidence_brief import _rerank_evidence_items
from src.topic_signals.diversity import _semantic_duplicate
from src.domain.router import resolve_domain
from src.tools.typesafe_client import TypeSafeClient, get_typesafe_api_key

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LIVE_TYPESAFE_TESTS") != "1" or get_typesafe_api_key() is None,
    reason="set RUN_LIVE_TYPESAFE_TESTS=1 and TYPE_SAFE_API_KEY to call TypeSafe",
)


def test_live_semantic_domain_routing() -> None:
    client = TypeSafeClient(get_typesafe_api_key())

    context = resolve_domain(
        None, "黑眼圈和眼周细纹怎么淡化", typesafe_client=client
    )

    assert context is not None
    assert (context.domain, context.subdomain) == ("beauty", "skincare")
    assert context.classification_source == "semantic"
    assert context.classification_confidence >= 0.7


def test_live_pairwise_evidence_rerank() -> None:
    client = TypeSafeClient(get_typesafe_api_key())
    items = [
        EvidenceItem(
            claim="相邻话题。",
            summary="夏季护肤要注意清洁、保湿、防晒三大环节，其中防晒最为关键。",
            source_title="夏季护肤全攻略",
            source_url="https://www.who.int/a",
            source_type="public_health",
        ),
        EvidenceItem(
            claim="补涂建议。",
            summary="世卫组织建议每两小时补涂一次防晒霜，游泳或大量出汗后应立即补涂。",
            source_title="紫外线防护指南",
            source_url="https://www.who.int/b",
            source_type="public_health",
        ),
    ]

    ranked = _rerank_evidence_items("防晒霜补涂频率", items, client)

    assert ranked[0].source_title == "紫外线防护指南"


def test_live_semantic_topic_dedup() -> None:
    client = TypeSafeClient(get_typesafe_api_key())

    assert _semantic_duplicate(
        "油皮夏天怎么控油",
        ["夏季油性肌肤出油对策", "敏感肌染发前注意事项"],
        client,
    )
    assert not _semantic_duplicate(
        "定期去角质的正确频率",
        ["去角质产品温和度排行"],
        client,
    )
