from collections.abc import Callable, Mapping
import re
from typing import Any

from src.domain import get_domain_profile
from src.evidence import (
    EvidenceBrief,
    EvidenceItem,
    TavilyEvidenceProvider,
    classify_source_type,
    is_allowlisted_source_url,
)
from src.schemas import AgentState
from src.tools.typesafe_client import TypeSafeClient, TypeSafeError, maybe_typesafe_client
from src.utils import _get_value

# Semantic-evidence thresholds (validated in experiments/typesafe, PROPOSAL.md):
# pairwise-Noul rerank put the best result first 3/3 (exp4b); sentence-Choice
# claim selection beat the first-sentence heuristic 5/6, and every wrong pick
# had confidence < 0.7 while every correct pick had confidence >= 0.8.
EVIDENCE_MAX_ITEMS = 5
CLAIM_MIN_CONFIDENCE = 0.7


def _topic_index(trends: list[Any]) -> dict[str, Any]:
    indexed: dict[str, Any] = {}
    for trend in trends:
        topic_id = _get_value(trend, "topic_id")
        if not topic_id:
            continue
        if topic_id in indexed:
            raise ValueError(f"Duplicate topic_id: {topic_id}")
        indexed[topic_id] = trend
    return indexed


def _selected_topic_ids(scores: list[Any]) -> list[str]:
    selected: list[str] = []
    seen: set[str] = set()

    for score in scores:
        topic_id = _get_value(score, "topic_id")
        if not topic_id or topic_id in seen:
            continue
        seen.add(topic_id)
        selected.append(topic_id)

    return selected


def _topic_qualifies(topic: Any) -> bool:
    risk_level = _get_value(topic, "risk_level")
    content_intent = _get_value(topic, "content_intent")
    return risk_level == "medium" or content_intent == "basic_science"


def _truncate_text(text: str, *, max_length: int) -> str:
    cleaned = text.strip()
    if len(cleaned) <= max_length:
        return cleaned
    return cleaned[: max_length - 3].rstrip() + "..."


def _extract_claim(content: str) -> str:
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    for line in lines:
        sentence_match = re.match(r"^(.{1,160}?[。！？.!?])(?:\s|$)", line)
        if sentence_match:
            return _truncate_text(sentence_match.group(1), max_length=160)
        return _truncate_text(line, max_length=160)
    return _truncate_text(content, max_length=160)


def _split_sentences(content: str) -> list[str]:
    parts = re.split(r"(?<=[。！？.!?])\s*", content.strip())
    return [part for part in (piece.strip() for piece in parts) if part]


def _rerank_evidence_items(
    topic_name: str, items: list[EvidenceItem], client: TypeSafeClient
) -> list[EvidenceItem]:
    """Reorder evidence by direct relevance to the topic (pairwise-Noul pattern).

    Falls back to provider order on any API failure or malformed answer.
    """
    if len(items) < 2:
        return items
    state = {
        "topic": topic_name,
        "results": [
            {"id": f"r{index}", "title": item.source_title, "content": item.summary}
            for index, item in enumerate(items)
        ],
    }
    questions = {
        f"rel_{index}": {
            "type": "noul",
            "instructions": (
                f"搜索结果 `results[{index}]`（标题 `results[{index}].title`，"
                f"内容 `results[{index}].content`）是否直接、具体地回答了选题"
                f"「{topic_name}」所关心的核心问题？"
                "只有内容真正回答选题本身才算；只是相邻话题、泛泛而谈或"
                "没有触及选题核心问题的不算。"
            ),
            "criteria": {
                "true": "内容直接回答选题关心的核心问题，可作为主要证据",
                "false": "内容与选题核心问题无关，或只覆盖相邻话题",
            },
        }
        for index in range(len(items))
    }
    try:
        answers = client.evaluate(state, questions)
    except TypeSafeError:
        return items

    def _probability(index: int) -> float:
        answer = answers.get(f"rel_{index}")
        noul = answer.get("noul") if isinstance(answer, dict) else None
        return float(noul) if isinstance(noul, (int, float)) else 0.0

    order = sorted(range(len(items)), key=lambda index: (-_probability(index), index))
    return [items[index] for index in order]


def _select_claim_sentences(
    topic_name: str, items: list[EvidenceItem], client: TypeSafeClient
) -> list[EvidenceItem]:
    """Pick the most defensible claim sentence per item (Choice over sentences).

    Keeps the first-sentence heuristic when the client is unsure (`none`,
    confidence below CLAIM_MIN_CONFIDENCE, malformed answers) or unavailable.
    """
    prepared: list[tuple[int, list[str]]] = []
    for index, item in enumerate(items):
        sentences = _split_sentences(item.summary)
        if len(sentences) >= 2:
            prepared.append((index, sentences))
    if not prepared:
        return items

    state = {
        "topic": topic_name,
        "items": [
            {
                "id": f"i{k}",
                "title": items[index].source_title,
                "sentences": sentences,
            }
            for k, (index, sentences) in enumerate(prepared)
        ],
    }
    questions: dict[str, dict] = {}
    for k, (index, sentences) in enumerate(prepared):
        options: dict[str, str | None] = {f"s{j}": None for j in range(len(sentences))}
        options["none"] = "没有任何一句是可核验的实质性事实陈述"
        questions[f"claim_{k}"] = {
            "type": "choice",
            "instructions": (
                f"从搜索结果 `items[{k}]`（标题 `items[{k}].title`）的句子"
                f" `items[{k}].sentences` 中选出唯一一句最适合作为该选题的"
                "事实依据（claim）：它应当是具体的、可核验的事实陈述，"
                "并与选题直接相关。导航、版权、订阅、广告、日期、免责声明等"
                "样板文字不算。"
            ),
            "criteria": options,
        }
    try:
        answers = client.evaluate(state, questions)
    except TypeSafeError:
        return items

    for k, (index, sentences) in enumerate(prepared):
        answer = answers.get(f"claim_{k}")
        if not isinstance(answer, dict):
            continue
        choice = answer.get("choice")
        confidence = answer.get("confidence")
        if not isinstance(choice, str) or choice == "none":
            continue
        if not isinstance(confidence, (int, float)) or confidence < CLAIM_MIN_CONFIDENCE:
            continue
        if not re.fullmatch(r"s\d+", choice):
            continue
        sentence_index = int(choice[1:])
        if sentence_index >= len(sentences):
            continue
        picked = _truncate_text(sentences[sentence_index], max_length=160)
        if picked:
            items[index] = items[index].model_copy(update={"claim": picked})
    return items


def _build_evidence_items(
    topic_name: str,
    results: list[Any],
    allowed_domains: tuple[str, ...],
    *,
    typesafe_client: TypeSafeClient | None = None,
) -> list[EvidenceItem]:
    items: list[EvidenceItem] = []

    for result in results:
        if not isinstance(result, Mapping):
            continue
        title = _get_value(result, "title")
        url = _get_value(result, "url")
        content = _get_value(result, "content")
        if not isinstance(title, str) or not title.strip():
            continue
        if not isinstance(url, str) or not url.strip():
            continue
        if not isinstance(content, str) or not content.strip():
            continue
        if not is_allowlisted_source_url(url, allowed_domains):
            continue

        items.append(
            EvidenceItem(
                claim=_extract_claim(content),
                summary=_truncate_text(content, max_length=500),
                source_title=title.strip(),
                source_url=url.strip(),
                source_type=classify_source_type(url),
            )
        )

    # Rerank by direct relevance BEFORE capping so the best evidence survives
    # the cap even when the provider returns it late (exp4b: best rank 1.67 -> 0).
    if typesafe_client is not None:
        items = _rerank_evidence_items(topic_name, items, typesafe_client)
    if len(items) > EVIDENCE_MAX_ITEMS:
        items = items[:EVIDENCE_MAX_ITEMS]
    if typesafe_client is not None:
        items = _select_claim_sentences(topic_name, items, typesafe_client)
    return items


def evidence_brief_node(
    state: AgentState,
    *,
    provider_factory: Callable[[], TavilyEvidenceProvider] = TavilyEvidenceProvider,
    typesafe_client_factory: Callable[[], TypeSafeClient | None] = maybe_typesafe_client,
) -> dict[str, dict[str, EvidenceBrief]]:
    trends = state.get("trends", [])
    scores = state.get("scores", [])
    selected_ids = _selected_topic_ids(scores)
    indexed_topics = _topic_index(trends)
    qualifying_topics = []

    for topic_id in selected_ids:
        try:
            topic = indexed_topics[topic_id]
        except KeyError as exc:
            raise ValueError(f"Unknown topic_id: {topic_id}") from exc
        if _topic_qualifies(topic):
            qualifying_topics.append(topic)

    if not qualifying_topics:
        return {}

    content_policy = state.get("content_policy")
    if content_policy is None:
        raise ValueError("evidence_brief_node requires state.content_policy for qualifying topics")

    require_evidence_brief = _get_value(content_policy, "require_evidence_brief")
    if require_evidence_brief is False:
        return {"evidence_briefs": {}}

    domain_context = state.get("domain_context") or {}
    domain = _get_value(domain_context, "domain")
    profile_version = _get_value(domain_context, "profile_version")
    if not domain or not profile_version:
        raise ValueError("evidence_brief_node requires state.domain_context with domain and profile_version")

    profile = get_domain_profile(domain, version=profile_version)
    provider = provider_factory()
    typesafe_client = typesafe_client_factory()
    briefs: dict[str, EvidenceBrief] = {}

    for topic in qualifying_topics:
        topic_id = _get_value(topic, "topic_id")
        topic_name = _get_value(topic, "topic")
        query = f"{topic_name} 基础健康科普"
        try:
            results = provider.search(query, profile.evidence_domains)
        except RuntimeError as exc:
            message = str(exc)
            if "Tavily search failed for query" not in message:
                message = f"Tavily search failed for query '{query}': {message}"
            raise RuntimeError(f"Evidence search failed for topic_id {topic_id}: {message}") from exc
        items = _build_evidence_items(
            topic_name, results, profile.evidence_domains, typesafe_client=typesafe_client
        )
        if not items:
            raise RuntimeError(f"No allowlisted evidence results found for topic_id {topic_id}")

        briefs[topic_id] = EvidenceBrief(
            topic_id=topic_id,
            items=items,
            unsupported_claims=[f"主题“{topic_name}”的完整结论仍需逐条核验"],
        )

    return {"evidence_briefs": briefs}
