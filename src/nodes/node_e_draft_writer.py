import json

from langchain_core.prompts import PromptTemplate
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from src.models import get_model
from src.schemas import AgentState, DraftItem
from src.prompts.composer import compose_prompt_for_state, serialize_prompt_value
from src.nodes.narrative_plan import (
    NARRATIVE_ENUM_REMINDER,
    find_narrative_plan,
    require_same_narrative_plan,
)
from src.schemas.narrative import NarrativePlan


_DRAFT_WRITER_MAX_RETRIES = 3


def draft_writer_node(state: AgentState) -> AgentState:
    """
    A node that generates content drafts using Gemini models.

    Args:
        state (AgentState): The current state of the agent containing outlines.
    Returns:
        AgentState: Updated agent state with generated drafts.
    """

    outline_results = state.get("outlines", [])
    domain_context = state.get("domain_context", {})
    content_policy = state.get("content_policy", {})
    evidence_briefs = state.get("evidence_briefs", {})
    system_prompt = compose_prompt_for_state("draft_writer", state)
    template = PromptTemplate(
        input_variables=["outline_results", "domain_context", "content_policy", "evidence_briefs"],
        template=(
            "输入参数如下：\n"
            "- outline_results:\n{outline_results}\n"
            "- domain_context:\n{domain_context}\n"
            "- content_policy:\n{content_policy}\n"
            "- evidence_briefs:\n{evidence_briefs}\n"
            "请根据 system 规则生成正文。"
        ),
        )
    human_prompt = template.format(
        outline_results=serialize_prompt_value(outline_results),
        domain_context=serialize_prompt_value(domain_context),
        content_policy=serialize_prompt_value(content_policy),
        evidence_briefs=serialize_prompt_value(evidence_briefs),
    )
    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=human_prompt)
    ]
    llm = get_model()
    draft_results: list[DraftItem] | None = None
    last_error: Exception | None = None
    for attempt in range(_DRAFT_WRITER_MAX_RETRIES):
        draft_json = llm.execute(messages)
        try:
            draft_results = [DraftItem(**draft) for draft in draft_json]
            # The narrative-plan equality check belongs inside the repair
            # loop: a provider that restates the selected plan with drift
            # gets bounded self-correction instead of aborting the run
            # (run 35 interruption).
            for draft in draft_results:
                expected_plan = find_narrative_plan(
                    outline_results,
                    topic_id=draft.topic_id,
                    angle_id=draft.angle_id,
                    stage="draft_writer",
                )
                try:
                    require_same_narrative_plan(
                        draft.narrative_plan,
                        expected_plan,
                        stage="draft_writer",
                    )
                except ValueError:
                    raise ValueError(
                        "每个 draft 的 narrative_plan 必须与选中的计划逐字相等。"
                        "选中的 narrative_plan JSON 如下，请原样嵌入：\n"
                        + NarrativePlan.model_validate(expected_plan).model_dump_json()
                    ) from None
            break
        except Exception as error:
            last_error = error
            print(
                f"[Attempt {attempt + 1}/{_DRAFT_WRITER_MAX_RETRIES}] "
                f"格式校验失败，触发大模型自修复机制: {error}"
            )
            if attempt == _DRAFT_WRITER_MAX_RETRIES - 1:
                raise RuntimeError(
                    f"Process terminated due to draft writer error "
                    f"after {_DRAFT_WRITER_MAX_RETRIES} attempts: {error}"
                ) from error
            messages.append(
                AIMessage(content=json.dumps(draft_json, ensure_ascii=False, default=str))
            )
            messages.append(
                HumanMessage(
                    content=(
                        "你的上一次输出触发了以下数据校验错误:\n"
                        f"{error}\n"
                        "请务必严格按照要求的 JSON 数组结构重新输出，"
                        "不要漏掉必填字段，也不要改变字段层级。注意：" +
                        NARRATIVE_ENUM_REMINDER + "。"
                    )
                )
            )

    if draft_results is None:
        raise RuntimeError(
            f"draft writer produced no drafts: {last_error}"
        )

    return {"drafts": draft_results}
