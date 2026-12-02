from langchain_core.prompts import PromptTemplate
from langchain_core.messages import HumanMessage, SystemMessage
from src.models import get_model
from src.schemas import AgentState
from src.nodes.publish_patch import (
    enforce_publish_package_title_length,
    enforce_title_length,
    merge_publish_package,
    publish_patch_for_assembler,
)
from src.prompts.composer import compose_prompt_for_state, serialize_prompt_value
from src.utils import _get_value


def _selected_content_contract(state: AgentState, topic_id: str) -> dict:
    matches = [
        topic
        for topic in state.get("trends") or []
        if _get_value(topic, "topic_id") == topic_id
    ]
    if not matches:
        raise ValueError(f"Unknown topic_id: {topic_id}")
    if len(matches) > 1:
        raise ValueError(f"Duplicate topic_id: {topic_id}")

    content_contract = _get_value(matches[0], "content_contract")
    if content_contract is None:
        raise ValueError(f"Selected topic {topic_id} requires content_contract")
    contract_dict = (
        content_contract.model_dump(mode="json")
        if hasattr(content_contract, "model_dump")
        else dict(content_contract)
    )
    return contract_dict

def assembler_node(state: AgentState) -> AgentState:
    """
    A node that assembles final copy and metadata before editorial planning.

    Args:
        state (AgentState): The current state containing final copy and metadata.
    Returns:
        AgentState: Updated agent state with the final assembled content.
    """
    final_content = state.get("final_content", [])
    hashtag_output = state.get("hashtags", [])
    domain_context = state.get("domain_context", {})
    content_policy = state.get("content_policy", {})
    evidence_briefs = state.get("evidence_briefs", [])
    topic_id = _get_value(final_content, "topic_id")
    content_contract = _selected_content_contract(state, topic_id)
    focus_keyword = str(state.get("focus_keyword") or "")
    focus_keyword_cli_present = state.get("focus_keyword_cli_present", False)
    if type(focus_keyword_cli_present) is not bool:
        raise ValueError("focus_keyword_cli_present must be a bool")
    if focus_keyword_cli_present and not focus_keyword.strip():
        raise ValueError("explicit CLI focus_keyword cannot be empty")
    if not focus_keyword.strip():
        # No CLI focus keyword was given: fall back to the generated topic so
        # the locked publish field is always populated for topic-driven runs.
        # The Final Guard requires a non-empty focus_keyword; an empty value
        # would otherwise fail the gate and bounce the run back to Human Review
        # in a loop.
        focus_keyword = str(_get_value(final_content, "topic") or "")

    system_prompt = compose_prompt_for_state("assembler", state)
    template = PromptTemplate(
        input_variables=[
            "final_content",
            "hashtag_output",
            "domain_context",
            "content_policy",
            "evidence_briefs",
        ],
        template=(
            "输入参数如下：\n"
            "- final_content:\n{final_content}\n"
            "- hashtag_output:\n{hashtag_output}\n"
            "- domain_context:\n{domain_context}\n"
            "- content_policy:\n{content_policy}\n"
            "- evidence_briefs:\n{evidence_briefs}\n"
            "请按 system 规则进行处理。"
        ),
    )
    human_prompt = template.format(
        final_content=serialize_prompt_value(final_content),
        hashtag_output=serialize_prompt_value(hashtag_output),
        domain_context=serialize_prompt_value(domain_context),
        content_policy=serialize_prompt_value(content_policy),
        evidence_briefs=serialize_prompt_value(evidence_briefs),
    )

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=human_prompt)
    ]

    llm = get_model()
    publish_package_json = llm.execute(messages)
    narrative_plan = final_content.narrative_plan.model_dump(mode="json")
    publish_package_json.update(
        {
            "focus_keyword": focus_keyword,
            "focus_keyword_cli_present": focus_keyword_cli_present,
            "title": enforce_title_length(_get_value(final_content, "final_title")),
            "content": _get_value(final_content, "final_md"),
            "topic_id": topic_id,
            "topic": _get_value(final_content, "topic"),
            "angle_id": _get_value(final_content, "angle_id"),
            "angle": _get_value(final_content, "angle"),
            "target_group": _get_value(final_content, "target_group"),
            "core_pain": _get_value(final_content, "core_pain"),
            "cover_copy": _get_value(final_content, "best_cover_copy"),
            "domain": _get_value(final_content, "domain"),
            "profile_version": _get_value(domain_context, "profile_version"),
            "subdomain": _get_value(final_content, "subdomain"),
            "content_intent": _get_value(final_content, "content_intent"),
            "risk_level": _get_value(final_content, "risk_level"),
            "risk_flags": list(_get_value(final_content, "risk_flags") or []),
            "content_contract": content_contract,
            "narrative_plan": narrative_plan,
            "narrative_form": narrative_plan["narrative_form"],
            "closing_mode": narrative_plan["closing_mode"],
        }
    )
    publish_package_json.pop("storyboard_strategy", None)
    pending_patch = state.get("pending_human_publish_patch")
    if pending_patch:
        publish_package_json = merge_publish_package(
            publish_package_json,
            publish_patch_for_assembler(pending_patch),
        )
    revised_hashtags = state.get("copy_revised_hashtags_v4")
    if revised_hashtags is not None:
        if not isinstance(revised_hashtags, list) or any(not isinstance(tag, str) or not tag.strip() for tag in revised_hashtags):
            raise ValueError("copy revised hashtags must be a list of nonblank strings")
        publish_package_json["hashtags"] = list(revised_hashtags)
    publish_package_json = enforce_publish_package_title_length(publish_package_json)
    return {
        "publish_package": publish_package_json,
        "copy_revised_hashtags_v4": None,
    }
