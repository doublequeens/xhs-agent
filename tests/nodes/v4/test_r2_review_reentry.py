from types import SimpleNamespace

import pytest

from src.nodes import node_i_r2_compliance as r2


def test_r2_receives_reviewed_copy_and_preserves_narrative(monkeypatch):
    snapshot = SimpleNamespace(revised_title='old title', revised_md='old body',
                               best_cover_copy='old cover', narrative_plan='plan',
                               topic_id='topic', storyboard_visible_text=[])
    original = SimpleNamespace(content_snapshot=snapshot)
    state = {
        'decision_output': SimpleNamespace(normalized_input=SimpleNamespace(r2_input=original)),
        'r2_input_v4': {'title': 'new title', 'content': 'new body', 'cover_copy': 'new cover'},
    }
    captured = []
    class StopAtModel(Exception):
        pass
    monkeypatch.setattr(r2, 'compose_prompt_for_state', lambda *_: 'test')
    monkeypatch.setattr(r2, 'serialize_prompt_value', lambda value: captured.append(value) or str(value))
    monkeypatch.setattr(r2, 'get_model', lambda *_: (_ for _ in ()).throw(StopAtModel()))
    with pytest.raises(StopAtModel):
        r2.r2_compliance_node(state)
    incoming = captured[0].content_snapshot
    assert (incoming.revised_title, incoming.revised_md, incoming.best_cover_copy) == ('new title', 'new body', 'new cover')
    assert (incoming.topic_id, incoming.narrative_plan) == ('topic', 'plan')
    assert snapshot.revised_title == 'old title'


@pytest.mark.parametrize('reviewed_copy', [None, {}, {'title': 'new', 'content': 'body', 'cover_copy': ''}])
def test_r2_rejects_malformed_review_copy_before_calling_model(monkeypatch, reviewed_copy):
    if reviewed_copy is None:
        reviewed_copy = 'not a mapping'
    snapshot = SimpleNamespace(revised_title='old', revised_md='old', best_cover_copy='old',
                               narrative_plan='plan', storyboard_visible_text=[])
    state = {
        'decision_output': SimpleNamespace(normalized_input=SimpleNamespace(
            r2_input=SimpleNamespace(content_snapshot=snapshot))),
        'r2_input_v4': reviewed_copy,
    }
    monkeypatch.setattr(r2, 'get_model', lambda *_: pytest.fail('model must not be called'))
    with pytest.raises(ValueError, match='r2_input_v4'):
        r2.r2_compliance_node(state)


def test_r2_review_reentry_uses_prior_r2_snapshot_when_decision_routes_to_hashtag(monkeypatch):
    snapshot = SimpleNamespace(revised_title='old', revised_md='old', best_cover_copy='old',
                               narrative_plan='plan', topic_id='topic', storyboard_visible_text=[])
    state = {
        'decision_output': SimpleNamespace(normalized_input=SimpleNamespace(r2_input=None)),
        'r2_output': SimpleNamespace(content_snapshot=snapshot, revision_meta=SimpleNamespace()),
        'r2_input_v4': {'title': 'new', 'content': 'body', 'cover_copy': 'cover'},
    }
    captured = []
    class StopAtModel(Exception):
        pass
    monkeypatch.setattr(r2, 'compose_prompt_for_state', lambda *_: 'test')
    monkeypatch.setattr(r2, 'serialize_prompt_value', lambda value: captured.append(value) or str(value))
    monkeypatch.setattr(r2, 'get_model', lambda *_: (_ for _ in ()).throw(StopAtModel()))
    with pytest.raises(StopAtModel):
        r2.r2_compliance_node(state)
    assert captured[0].content_snapshot.revised_title == 'new'
    assert captured[0].content_snapshot.narrative_plan == 'plan'


def test_manual_copy_revision_resets_exhausted_content_budget(monkeypatch):
    from src.schemas.decision import R2Input, RevisionMeta, DecisionTrace
    from tests.dynamic_visual.golden_fixtures import all_case_ids, load_case, _build_r2_output
    previous = _build_r2_output(load_case(all_case_ids()[0]))
    exhausted = previous.revision_meta.model_copy(update={'round': 3})
    prior_input = R2Input(content_snapshot=previous.content_snapshot, revision_meta=exhausted,
                          decision_trace=DecisionTrace(source_node='R2_COMPLIANCE', why_this_route=[]))
    state = {'decision_output': SimpleNamespace(normalized_input=SimpleNamespace(r2_input=prior_input)),
             'r2_output': previous.model_copy(update={'revision_meta': exhausted}),
             'r2_input_v4': {'title': '新标题', 'content': '新正文', 'cover_copy': '新封面'},
             'copy_manual_content_budget_v4': True}
    seen = []
    class StopAtModel(Exception):
        pass
    monkeypatch.setattr(r2, 'compose_prompt_for_state', lambda *_: 'test')
    monkeypatch.setattr(r2, 'serialize_prompt_value', lambda value: seen.append(value) or str(value))
    monkeypatch.setattr(r2, 'get_model', lambda *_: (_ for _ in ()).throw(StopAtModel()))
    with pytest.raises(StopAtModel):
        r2.r2_compliance_node(state)
    assert seen[0].revision_meta.round == 0
    assert exhausted.round == 3


def test_manual_copy_budget_allows_r2_compliance_repair_after_old_exhaustion():
    from src.nodes.node_j_decision_engine import _enforce_blocked_r2_decision
    from tests.dynamic_visual.golden_fixtures import all_case_ids, load_case, _build_r2_output
    prior = _build_r2_output(load_case(all_case_ids()[0]))
    blocked = prior.model_copy(update={
        'revision_meta': prior.revision_meta.model_copy(update={'round': 0}),
        'compliance_audit': prior.compliance_audit.model_copy(update={'block_publish': True}),
    })
    result = _enforce_blocked_r2_decision({'next_node': 'HASHTAG_SEO', 'normalized_input': {}}, blocked)
    assert result['next_node'] == 'R1_REFLECTOR'
    assert result['normalized_input']['r1_input']['revision_meta']['round'] == 0


def test_r2_manual_budget_remains_fresh_even_if_model_returns_old_round(monkeypatch):
    from src.schemas.decision import R2Input, DecisionTrace
    from src.nodes.node_j_decision_engine import _enforce_blocked_r2_decision
    from tests.dynamic_visual.golden_fixtures import all_case_ids, load_case, _build_r2_output
    previous = _build_r2_output(load_case(all_case_ids()[0]))
    exhausted = previous.revision_meta.model_copy(update={'round': 3})
    previous.revision_meta = exhausted
    previous.compliance_audit = previous.compliance_audit.model_copy(update={'block_publish': True})
    source = R2Input(content_snapshot=previous.content_snapshot, revision_meta=exhausted,
                     decision_trace=DecisionTrace(source_node='R2_COMPLIANCE', why_this_route=[]))
    state = {'decision_output': SimpleNamespace(normalized_input=SimpleNamespace(r2_input=source)),
             'r2_output': previous, 'copy_manual_content_budget_v4': True,
             'r2_input_v4': {'title': '新标题', 'content': '新正文', 'cover_copy': '新封面'}}
    monkeypatch.setattr(r2, 'compose_prompt_for_state', lambda *_: 'test')
    monkeypatch.setattr(r2, 'get_model', lambda *_: SimpleNamespace(execute=lambda _: previous.model_dump()))
    output = r2.r2_compliance_node(state)
    assert output['r2_output'].revision_meta.round == 0
    assert output['copy_manual_content_budget_v4'] is None
    decision = _enforce_blocked_r2_decision({'next_node': 'HASHTAG_SEO', 'normalized_input': {}}, output['r2_output'])
    assert decision['next_node'] == 'R1_REFLECTOR'


def test_review_reentry_revalidates_checkpoint_dict_snapshots(monkeypatch):
    from tests.dynamic_visual.golden_fixtures import all_case_ids, load_case, _build_r2_output
    prior = _build_r2_output(load_case(all_case_ids()[0])).model_dump(mode='json')
    state = {'decision_output': SimpleNamespace(normalized_input=SimpleNamespace(r2_input=None)),
             'r2_output': prior,
             'r2_input_v4': {'title': '新标题', 'content': '新正文', 'cover_copy': '新封面'}}
    seen = []
    class StopAtModel(Exception):
        pass
    monkeypatch.setattr(r2, 'compose_prompt_for_state', lambda *_: 'test')
    monkeypatch.setattr(r2, 'serialize_prompt_value', lambda value: seen.append(value) or str(value))
    monkeypatch.setattr(r2, 'get_model', lambda *_: (_ for _ in ()).throw(StopAtModel()))
    with pytest.raises(StopAtModel):
        r2.r2_compliance_node(state)
    assert seen[0].content_snapshot.revised_title == '新标题'
    assert seen[0].content_snapshot.narrative_plan.narrative_form
