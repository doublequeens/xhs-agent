from __future__ import annotations

from difflib import SequenceMatcher

from metrics_collector.matcher import normalize_title
from src.schemas.topic import TopicItem
from src.tools.typesafe_client import TypeSafeClient, TypeSafeError

# Semantic-dedup threshold (validated in experiments/typesafe, PROPOSAL.md):
# paraphrase duplicates scored >= 0.8 while distinct pairs stayed <= 0.31,
# so 0.5 separates the two observed clusters with margin.
SEMANTIC_DUPLICATE_PROBABILITY = 0.5


def _similarity(left: str, right: str) -> float:
    return SequenceMatcher(
        None, normalize_title(left), normalize_title(right)
    ).ratio()


def _average_pairwise_similarity(items: list[TopicItem]) -> float:
    if len(items) < 2:
        return 0.0
    scores = []
    for index, left in enumerate(items):
        for right in items[index + 1 :]:
            scores.append(_similarity(left.topic, right.topic))
    return sum(scores) / len(scores)


def _ratio(count: int, total: int) -> float:
    if total <= 0:
        return 0.0
    return round(count / total, 4)


def _semantic_duplicate(
    candidate_topic: str,
    selected_topics: list[str],
    client: TypeSafeClient,
) -> bool:
    """True when the candidate restates an already-selected topic (paraphrase).

    Char-similarity only catches literal rewrites; this catches meaning-level
    duplicates. Any API failure or malformed answer keeps the candidate
    (falls back to the deterministic behavior).
    """
    questions = {
        f"dup_{index}": {
            "type": "noul",
            "instructions": (
                f"判断新选题 `candidate_topic` 与已选选题 `selected_topics[{index}]`"
                "是否实质上是同一个主题与切入角度（只是措辞不同），"
                "会被读者视为重复内容。聚焦点或目标人群不同则不算重复。"
            ),
            "criteria": {
                "true": "同一主题同一角度，仅换说法，读者会跳过第二篇",
                "false": "主题或切入角度有实质差异，值得分别成篇",
            },
        }
        for index in range(len(selected_topics))
    }
    try:
        answers = client.evaluate(
            {"candidate_topic": candidate_topic, "selected_topics": selected_topics},
            questions,
        )
    except TypeSafeError:
        return False
    for index in range(len(selected_topics)):
        answer = answers.get(f"dup_{index}")
        noul = answer.get("noul") if isinstance(answer, dict) else None
        if (
            isinstance(noul, (int, float))
            and float(noul) >= SEMANTIC_DUPLICATE_PROBABILITY
        ):
            return True
    return False


def filter_topic_candidates(
    candidates: list[TopicItem],
    *,
    trends_num: int,
    duplicate_threshold: float = 0.72,
    typesafe_client: TypeSafeClient | None = None,
) -> tuple[list[TopicItem], dict[str, object]]:
    if trends_num <= 0:
        raise ValueError("trends_num must be positive")

    selected: list[TopicItem] = []
    signal_counts: dict[str, int] = {}
    semantic_duplicate_rejects = 0

    for candidate in candidates:
        seed = candidate.creative_seed
        if not seed.why_now or not seed.domain_translation:
            continue
        selected_topics = [item.topic for item in selected]
        if any(
            _similarity(candidate.topic, topic) >= duplicate_threshold
            for topic in selected_topics
        ):
            continue
        if typesafe_client is not None and selected_topics:
            if _semantic_duplicate(
                candidate.topic, selected_topics, typesafe_client
            ):
                semantic_duplicate_rejects += 1
                continue
        if signal_counts.get(seed.signal_name, 0) >= max(1, trends_num // 3):
            continue

        selected.append(candidate)
        signal_counts[seed.signal_name] = signal_counts.get(seed.signal_name, 0) + 1
        if len(selected) == trends_num:
            break

    selected_count = len(selected)
    timely_count = sum(
        1
        for item in selected
        if item.creative_seed.signal_type != "evergreen_context"
    )
    evergreen_pain_count = sum(
        1 for item in selected if item.creative_seed.evergreen_pain.strip()
    )
    metrics = {
        "unique_signal_count": len(
            {item.creative_seed.signal_name for item in selected}
        ),
        "unique_target_group_count": len({item.target_group for item in selected}),
        "unique_core_pain_count": len({item.core_pain for item in selected}),
        "unique_content_intent_count": len({item.content_intent for item in selected}),
        "average_pairwise_title_similarity": round(
            _average_pairwise_similarity(selected), 4
        ),
        "timely_signal_ratio": _ratio(timely_count, selected_count),
        "evergreen_pain_ratio": _ratio(evergreen_pain_count, selected_count),
    }
    if typesafe_client is not None:
        metrics["semantic_duplicate_rejects"] = semantic_duplicate_rejects

    return selected, metrics
