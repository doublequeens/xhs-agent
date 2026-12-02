"""Bounded structured revision of the copy rejected by the reader."""
import json

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, StrictStr, field_validator

from src.models import get_model
from src.models._guard import invoke_with_hard_timeout
from src.models.gemini_model import GeminiModel
from src.nodes.v4.content import invalidate_visible_copy_artifacts
from src.nodes.v4.copy_review import verify_copy_decision


class RevisedCopy(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: StrictStr
    cover_copy: StrictStr
    content: StrictStr
    hashtags: list[StrictStr]

    @field_validator("hashtags")
    @classmethod
    def valid_hashtags(cls, value):
        if len(value) > 30 or any(not tag.strip() for tag in value):
            raise ValueError("hashtags must contain at most 30 nonblank tags")
        return value

    @field_validator('title', 'cover_copy', 'content')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('revised copy must not be blank')
        return value


def _execute_revision(model, messages):
    # The shared Gemini wrapper invokes synchronously without the hard guard;
    # the other supported content wrappers already use it in execute().
    if not isinstance(model, GeminiModel):
        return model.execute(messages)
    response = invoke_with_hard_timeout(model.get_chat_model(), messages, hard_timeout=480)
    content = response.content
    if isinstance(content, list):
        content = content[0].get('text', '') if isinstance(content[0], dict) else content[0]
    content = str(content).strip()
    if content.startswith('```json'):
        content = content[7:]
    elif content.startswith('```'):
        content = content[3:]
    if content.endswith('```'):
        content = content[:-3]
    return json.loads(content.strip())


def copy_reviser_node(state):
    decision = state.get('copy_review_decision_v4')
    verify_copy_decision(state, decision, 'NO')
    feedback = decision['feedback']
    messages = [SystemMessage(content='根据用户反馈修改标题、封面文案和正文。保留主题与叙事，不添加未经证实的事实。仅返回 JSON，字段为 title、cover_copy、content、hashtags，hashtags 为字符串数组。'),
                HumanMessage(content=json.dumps({'copy': state['publish_package'], 'feedback': feedback}, ensure_ascii=False, default=str))]
    model = get_model(state.get('content_provider') or None)
    result = None
    for _ in range(3):
        try:
            raw = _execute_revision(model, messages)
            result = RevisedCopy.model_validate(raw)
            break
        except (ValueError, TypeError) as error:
            messages.append(HumanMessage(content=f'格式错误，请返回有效 JSON: {error}'))
    if result is None:
        raise ValueError('copy reviser failed structured validation after three attempts')
    package = {**state['publish_package'], **result.model_dump()}
    prior = state.get('r2_output')
    prior_meta = getattr(prior, 'revision_meta', None)
    if isinstance(prior, dict):
        prior_meta = prior.get('revision_meta')
    archive = tuple(state.get('copy_review_history_v4') or ()) + ({
        'decision': decision,
        'candidate_id': state.get('candidate_id'),
        'revision_id': state.get('revision_id'),
        'revision_meta': prior_meta,
        'revision_history': tuple(state.get('revision_history_v4') or ()),
    },)
    return {**invalidate_visible_copy_artifacts(), 'publish_package': package, 'r2_input_v4': package,
            'copy_review_approval_v4': None, 'copy_review_feedback_v4': None,
            'copy_revised_hashtags_v4': result.hashtags, 'copy_manual_content_budget_v4': True,
            'copy_review_history_v4': archive,
            'candidate_id': 'candidate-' + decision['decision_sha256'][:32],
            'revision_id': 'revision-1', 'revision': 1, 'parent_revision_id': None,
            'prior_revision_id': None, 'revision_history_v4': (),
            'revision_asset_source_v4': None, 'revision_grammar_source_v4': None,
            'current_node': 'V4_COPY_REVISER'}
